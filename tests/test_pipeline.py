import json
import logging

from bee_grokbot_export.exporters import DryRunExporter
from bee_grokbot_export.runner import Pipeline
from conftest import SECRET, T0, change_batch, scripted_factory, sync_markdown


def send(category, summary="Dinner plans for Saturday", snippet=""):
    def plan(tools):
        tools["export_item"](category=category, short_summary=summary, redacted_snippet=snippet)
    return plan


def discard(category):
    def plan(tools):
        tools["discard_item"](category=category)
    return plan


def make(env, plans, dry_run=False, seen=None):
    exporter = DryRunExporter() if dry_run else env["exporter"]
    return Pipeline(env["settings"], env["bee"], exporter, dry_run=dry_run,
                    agent_factory=scripted_factory(plans, seen))


def processed(env):
    return json.loads((env["settings"].state_dir / ".processed-ids.json").read_text())


def cursor(env):
    path = env["settings"].state_dir / ".bee-cursor"
    return path.read_text().strip() if path.exists() else None


def test_personal_uploads_unaltered_bee_sync_markdown(env):
    bee = env["bee"]
    bee.add_conversation(101)
    bee.changes.append(change_batch("c1", conversations=[101]))
    report = make(env, {"101": send("personal")}).run()

    assert report.sent == 1 and not report.errors and report.cursor_advanced
    key = "personal-export/2026-12-11/conversation-101.md"
    on_disk = (env["settings"].bee_sync_dir / "conversations/2026-12-11/101.md").read_bytes()
    assert env["s3"].objects[key] == on_disk == sync_markdown(101).encode()
    put = env["s3"].put_calls[0]
    assert put["ServerSideEncryption"] == "AES256" and put["Bucket"] == "bee-export-test"
    assert env["s3"].presign_calls[0] == {"op": "get_object", "Params": {"Bucket": "bee-export-test", "Key": key},
                                         "ExpiresIn": 1800}
    post = env["hook"].posts[0]
    payload = post["payload"]
    assert payload["category"] == "personal" and payload["conversation_id"] == "101" and payload["item_type"] == "conversation"
    assert payload["target_path"] == "Bee/2026-12-11/conversation-101.md" and payload["date"] == "2026-12-11"
    assert payload["expires_at"] == T0 + 1800 and "X-Amz-Expires=1800" in payload["presigned_url"]
    assert "Speaker" not in post["data"].decode()
    headers = post["headers"]
    assert headers["Content-Type"] == "application/json"
    assert headers["Authorization"] == f"Bearer {SECRET}"
    assert headers["X-Webhook-Id"] == "conversation-101"
    assert "X-Hub-Signature-256" not in headers
    assert "X-Webhook-Timestamp" not in headers and "X-Webhook-Signature" not in headers
    assert cursor(env) == "c1"
    assert processed(env)["conversation:101"]["outcome"] == "sent"


def test_community_journal_uses_unaltered_cli_markdown(env):
    bee = env["bee"]
    bee.add_journal("j-1", "Idea for a talk at a local user group about multi-AZ storage.")
    bee.changes.append(change_batch("c1", journals=["j-1"]))
    seen = []
    report = make(env, {"j-1": send("community", "Idea for a user-group talk")}, seen=seen).run()
    assert report.sent == 1
    assert seen[0] == ["get_journal_details", "export_item", "discard_item"]
    body = env["s3"].objects["personal-export/2026-12-11/journal-j-1.md"]
    assert body == bee.get_journal_markdown("j-1").encode()
    assert env["hook"].posts[0]["payload"]["conversation_id"] is None
    headers = env["hook"].posts[0]["headers"]
    assert headers["Authorization"] == f"Bearer {SECRET}"
    assert headers["X-Webhook-Id"] == "journal-j-1"


def test_community_stays_exportable_in_code(env):
    env["bee"].add_conversation(112)
    env["bee"].changes.append(change_batch("c1", conversations=[112]))
    report = make(env, {"112": send("community", "User group evening")}).run()
    assert report.sent == 1 and env["hook"].posts[0]["payload"]["category"] == "community"


def test_work_only_discarded_nothing_uploaded(env):
    env["bee"].add_conversation(102, lines=["Speaker 1: The client wants the migration finished by Friday."])
    env["bee"].changes.append(change_batch("c1", conversations=[102]))
    report = make(env, {"102": discard("work_only")}).run()
    assert report.discarded == 1 and env["s3"].put_calls == [] and env["hook"].posts == []
    assert processed(env)["conversation:102"]["outcome"] == "discarded"
    assert processed(env)["conversation:102"]["category"] == "work_only"


def test_work_only_via_export_item_is_refused_in_code(env):
    env["bee"].add_conversation(103)
    env["bee"].changes.append(change_batch("c1", conversations=[103]))
    report = make(env, {"103": send("work_only")}).run()
    assert report.discarded == 1 and env["s3"].put_calls == [] and env["hook"].posts == []
    assert processed(env)["conversation:103"]["reason"] == "refused_by_code_non_exportable"


def test_ambiguous_fail_closed(env):
    env["bee"].add_conversation(104)
    env["bee"].changes.append(change_batch("c1", conversations=[104]))
    report = make(env, {"104": send("AMBIGUOUS")}).run()
    assert report.discarded == 1 and env["s3"].put_calls == []
    assert processed(env)["conversation:104"]["category"] == "ambiguous"


def test_no_decision_is_fail_closed(env):
    env["bee"].add_conversation(105)
    env["bee"].changes.append(change_batch("c1", conversations=[105]))
    report = make(env, {"105": lambda tools: tools["get_conversation_transcript"]()}).run()
    assert report.no_decision == 1 and env["s3"].put_calls == []


def test_second_decision_rejected(env):
    env["bee"].add_conversation(106)
    env["bee"].changes.append(change_batch("c1", conversations=[106]))
    results = []

    def plan(tools):
        results.append(tools["discard_item"](category="work_only"))
        results.append(tools["export_item"](category="personal", short_summary="x"))

    report = make(env, {"106": plan}).run()
    assert report.discarded == 1 and env["s3"].put_calls == []
    assert results[1].startswith("REJECTED")


MIXED_LINES = [
    "Speaker 1: Tomorrow with Acme Corp we cut over the production database at nine exactly.",
    "Speaker 2: Ok, then tonight will you come to the jazz concert with my sister?",
    "Speaker 1: Yes, and on Saturday we try the new camera I bought last week.",
]


def test_mixed_uploads_only_redacted_snippet(env):
    env["bee"].add_conversation(107, lines=MIXED_LINES)
    env["bee"].changes.append(change_batch("c1", conversations=[107]))
    snippet = "There is a jazz concert tonight with a sibling, and a weekend tryout of a newly bought camera."
    report = make(env, {"107": send("mixed", "Jazz concert and a weekend camera tryout", snippet)}).run()
    assert report.sent == 1
    body = env["s3"].objects["personal-export/2026-12-11/conversation-107.md"].decode()
    assert snippet in body and "category: mixed" in body and "redacted: true" in body
    for line in MIXED_LINES:
        assert line.split(": ", 1)[1] not in body
    assert "Acme" not in body and "cutover" not in body
    assert env["hook"].posts[0]["payload"]["category"] == "mixed"


def test_mixed_raw_transcript_is_blocked(env):
    env["bee"].add_conversation(108, lines=MIXED_LINES)
    env["bee"].changes.append(change_batch("c1", conversations=[108]))
    raw = MIXED_LINES[1].split(": ", 1)[1] + " " + MIXED_LINES[2].split(": ", 1)[1]
    report = make(env, {"108": send("mixed", "Concert and camera", raw)}).run()
    assert report.blocked == 1 and env["s3"].put_calls == [] and env["hook"].posts == []
    assert processed(env)["conversation:108"]["reason"] == "verbatim_utterance"


def test_mixed_denylist_leak_blocked(env):
    env["bee"].add_conversation(109, lines=MIXED_LINES)
    env["bee"].changes.append(change_batch("c1", conversations=[109]))
    leak = "After the work for acme   corp, a jazz evening and a weekend with a new camera."
    report = make(env, {"109": send("mixed", "Jazz evening", leak)}).run()
    assert report.blocked == 1 and env["s3"].put_calls == []
    assert processed(env)["conversation:109"]["reason"] == "denylist_hit_snippet"


def test_denylist_on_unaltered_personal_file_blocks(env):
    env["bee"].add_conversation(110, lines=["Speaker 1: Tomorrow at ExampleCorp I will bring pizza for everyone."])
    env["bee"].changes.append(change_batch("c1", conversations=[110]))
    report = make(env, {"110": send("personal", "Pizza")}).run()
    assert report.blocked == 1 and env["s3"].put_calls == []
    assert processed(env)["conversation:110"]["reason"] == "denylist_hit_unaltered"


def test_empty_denylist_is_noop(env, tmp_path):
    (tmp_path / "denylist.txt").write_text("# nothing\n\n", encoding="utf-8")
    env["bee"].add_conversation(111, lines=["Speaker 1: Tomorrow at ExampleCorp I will bring pizza for everyone."])
    env["bee"].changes.append(change_batch("c1", conversations=[111]))
    report = make(env, {"111": send("personal", "Pizza")}).run()
    assert report.sent == 1


def test_partial_failure_dedup_and_cursor(env):
    bee = env["bee"]
    bee.add_conversation(201)
    bee.add_conversation(202)
    bee.changes.append(change_batch("c-next", conversations=[201, 202]))
    env["hook"].fail_on = lambda payload: payload["item_id"] == "202"
    plans = {"201": send("personal"), "202": send("personal")}
    report = make(env, plans).run()
    assert report.sent == 1 and len(report.errors) == 1 and not report.cursor_advanced
    assert cursor(env) is None
    assert "conversation:201" in processed(env) and "conversation:202" not in processed(env)

    bee.changes.append(change_batch("c-next", conversations=[201, 202]))
    env["hook"].fail_on = lambda payload: False
    report2 = make(env, plans).run()
    assert report2.sent == 1 and report2.skipped_duplicate == 1 and report2.cursor_advanced
    sent_ids = [post["payload"]["item_id"] for post in env["hook"].posts]
    assert sent_ids.count("201") == 1
    assert cursor(env) == "c-next"


def test_completed_conversation_state_is_sent(env):
    env["bee"].add_conversation(306, state="COMPLETED")
    env["bee"].changes.append(change_batch("c1", conversations=[306]))
    report = make(env, {"306": send("personal")}).run()
    assert report.sent == 1 and not report.errors and report.pending == 0
    assert processed(env)["conversation:306"]["outcome"] == "sent"


def test_dry_run_logs_pending_reason(env, caplog):
    env["bee"].add_conversation(307, state="processing")
    env["bee"].changes.append(change_batch("c1", conversations=[307]))
    with caplog.at_level(logging.INFO, logger="bee_grokbot_export"):
        report = make(env, {"307": send("personal")}, dry_run=True).run()
    assert report.pending == 1 and report.sent == 0
    assert "conversation:307: pending (state:processing)" in caplog.text
    assert any(record.levelno == logging.INFO and "pending" in record.message for record in caplog.records)
    assert not (env["settings"].state_dir / ".pending-ids.json").exists()
    assert not (env["settings"].state_dir / ".processed-ids.json").exists()


def test_unfinished_conversation_goes_pending_then_is_sent(env):
    bee = env["bee"]
    bee.add_conversation(301, state="processing")
    bee.changes.append(change_batch("c1", conversations=[301]))
    report = make(env, {"301": send("personal")}).run()
    assert report.pending == 1 and report.sent == 0 and report.cursor_advanced
    pending = json.loads((env["settings"].state_dir / ".pending-ids.json").read_text())
    assert pending["conversation:301"]["reason"] == "state:processing"

    bee.add_conversation(301, state="processed")
    report2 = make(env, {"301": send("personal")}).run()
    assert report2.sent == 1
    assert "conversation:301" not in json.loads((env["settings"].state_dir / ".pending-ids.json").read_text())


def test_journal_not_ready_is_pending(env):
    env["bee"].add_journal("j-2", "a voice memo", state="ANALYZING")
    env["bee"].changes.append(change_batch("c1", journals=["j-2"]))
    report = make(env, {"j-2": send("personal")}).run()
    assert report.pending == 1 and env["s3"].put_calls == []


def test_missing_sync_file_is_pending_not_sent(env):
    env["bee"].add_conversation(302, in_sync=False)
    env["bee"].changes.append(change_batch("c1", conversations=[302]))
    report = make(env, {"302": send("personal")}).run()
    assert report.pending == 1 and env["s3"].put_calls == []


def test_stale_sync_file_is_pending(env):
    env["bee"].add_conversation(303, state="processed", sync_state="processing")
    env["bee"].changes.append(change_batch("c1", conversations=[303]))
    report = make(env, {"303": send("personal")}).run()
    assert report.pending == 1 and env["s3"].put_calls == []


def test_daily_summary_never_forwarded(env):
    env["bee"].changes.append(change_batch("c1", dailies=[5]))
    called = []
    report = make(env, {}, seen=called).run()
    assert called == [] and env["s3"].put_calls == [] and report.cursor_advanced
    assert (env["settings"].bee_sync_dir / "daily/2026-12-11/summary.md").exists()


def test_dry_run_has_no_side_effects(env):
    env["bee"].add_conversation(401)
    env["bee"].changes.append(change_batch("c1", conversations=[401]))
    pipe = make(env, {"401": send("personal")}, dry_run=True)
    report = pipe.run()
    assert report.sent == 1 and pipe.exporter.calls[0]["s3_key"] == "personal-export/2026-12-11/conversation-401.md"
    assert env["s3"].put_calls == [] and env["hook"].posts == []
    assert cursor(env) is None
    assert not (env["settings"].state_dir / ".processed-ids.json").exists()
