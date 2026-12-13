import subprocess
from pathlib import Path

import pytest

from bee_grokbot_export.agent import bedrock_model_kwargs, default_agent_factory
from bee_grokbot_export.bee import BeeClient, BeeError, assert_not_daily_summary, find_sync_conversation_file
from bee_grokbot_export.config import ConfigError, Settings
from bee_grokbot_export.exporters import S3WebhookExporter
from bee_grokbot_export.guardrails import (GuardrailViolation, check_mixed_snippet, compile_denylist,
                                           denylist_hit_count, sanitize_summary)
from bee_grokbot_export.healthchecks import Healthchecks
from bee_grokbot_export.models import Category, Item, ItemType
from bee_grokbot_export.runner import Pipeline, main
from conftest import SECRET, T0, FakeHttp, FakeS3, FakeWebhook, change_batch, scripted_factory, write_profile


def test_webhook_authorization_bearer_not_double_prefixed():
    item = Item(ItemType.CONVERSATION, "101")
    pasted = (SECRET, f"Bearer {SECRET}", f"bearer {SECRET}", f"BEARER {SECRET}", f"  Bearer {SECRET}  ")
    for secret in pasted:
        hook = FakeWebhook()
        exporter = S3WebhookExporter(
            bucket="bee-export-test", prefix="personal-export/", vault_folder="Bee",
            webhook_url="https://webhook.example/hook", webhook_secret=secret,
            s3_client=FakeS3(), http_post=hook, clock=lambda: T0,
        )
        exporter.export(item=item, category=Category.PERSONAL, short_summary="Dinner plans",
                        markdown=b"hello", date="2026-12-11")
        headers = hook.posts[0]["headers"]
        assert headers["Content-Type"] == "application/json"
        assert headers["Authorization"] == f"Bearer {SECRET}"
        assert headers["X-Webhook-Id"] == "conversation-101"
        assert "X-Hub-Signature-256" not in headers


def test_denylist_is_case_insensitive_whole_word():
    pattern = compile_denylist(["ExampleCorp", "Acme Corp"])
    assert denylist_hit_count(pattern, "I work at EXAMPLECORP") == 1
    assert denylist_hit_count(pattern, "acme\ncorp") == 1
    assert denylist_hit_count(pattern, "examplecorporate") == 0
    assert compile_denylist([]) is None and denylist_hit_count(None, "ExampleCorp") == 0


def test_summary_sanitized():
    assert sanitize_summary("  a\n\tb  ") == "a b"
    assert len(sanitize_summary("x" * 1000)) == 280
    with pytest.raises(GuardrailViolation):
        sanitize_summary("   ")


def test_mixed_snippet_rules():
    source = ["Speaker 1: " + " ".join(f"word{i}" for i in range(40))]
    with pytest.raises(GuardrailViolation) as empty:
        check_mixed_snippet("", source)
    assert empty.value.code == "empty_snippet"
    with pytest.raises(GuardrailViolation) as formatted:
        check_mixed_snippet("Speaker 1: hello", ["Speaker 1: " + "x " * 500])
    assert formatted.value.code == "transcript_format"
    with pytest.raises(GuardrailViolation) as overlap:
        check_mixed_snippet(" ".join(f"word{i}" for i in range(5, 25)) + " done.", source)
    assert overlap.value.code in {"transcript_overlap", "snippet_too_large_vs_source"}
    with pytest.raises(GuardrailViolation) as too_long:
        check_mixed_snippet("y" * 3001, ["Speaker 1: " + "x " * 5000])
    assert too_long.value.code == "snippet_too_long"
    assert check_mixed_snippet("A quiet evening with friends.", source)


class Runner:
    def __init__(self, stdout="{}", rc=0):
        self.stdout, self.rc, self.calls = stdout, rc, []

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, self.rc, self.stdout, "boom")


def test_bee_client_argv_and_shapes():
    runner = Runner('{"meta":{"next_cursor":"n"},"conversations":[],"journals":[]}')
    BeeClient("bee", runner=runner).changed("abc")
    assert runner.calls[0][0] == ["bee", "changed", "--cursor", "abc", "--json"]
    assert runner.calls[0][1]["timeout"] == 300 and "shell" not in runner.calls[0][1]
    runner2 = Runner('{"meta":{},"conversations":[],"journals":[]}')
    BeeClient("bee", runner=runner2).changed(None)
    assert runner2.calls[0][0] == ["bee", "changed", "--json"]
    runner3 = Runner('{"conversation":{"id":5,"state":"processed"},"timezone":"Europe/Rome"}')
    conversation = BeeClient("bee", runner=runner3).get_conversation("5")
    assert runner3.calls[0][0] == ["bee", "conversations", "get", "5", "--json"]
    assert conversation["timezone"] == "Europe/Rome"
    runner4 = Runner("")
    BeeClient("bee", runner=runner4).sync_conversations(Path("/x"))
    assert runner4.calls[0][0] == ["bee", "sync", "--output", "/x", "--only", "conversations"]


def test_bee_client_rejects_injection_and_errors():
    with pytest.raises(BeeError):
        BeeClient("bee", runner=Runner()).get_journal("--help")
    with pytest.raises(BeeError):
        BeeClient("bee", runner=Runner()).get_conversation("1; rm -rf /")
    with pytest.raises(BeeError):
        BeeClient("bee", runner=Runner(rc=1)).changed(None)
    with pytest.raises(BeeError):
        BeeClient("bee", runner=Runner("not json")).changed(None)


def test_sync_file_lookup_never_returns_daily_summary(tmp_path):
    (tmp_path / "conversations/2026-12-11").mkdir(parents=True)
    (tmp_path / "conversations/2026-12-11/7.md").write_text("x")
    (tmp_path / "daily/2026-12-11").mkdir(parents=True)
    (tmp_path / "daily/2026-12-11/summary.md").write_text("x")
    assert find_sync_conversation_file(tmp_path, "7").name == "7.md"
    assert find_sync_conversation_file(tmp_path, "8") is None
    with pytest.raises(BeeError):
        assert_not_daily_summary(tmp_path / "daily/2026-12-11/summary.md", tmp_path)


def test_bedrock_project_passed_via_additional_args(tmp_path):
    profile = write_profile(tmp_path / "profile.yaml")
    settings = Settings.from_env({
        "STATE_DIR": str(tmp_path),
        "PROFILE_PATH": str(profile),
        "BEDROCK_PROJECT_ID": "proj_abcdefghijklmnopqrst",
    })
    settings.validate(dry_run=True)
    kwargs = bedrock_model_kwargs(settings)
    assert kwargs["model_id"] == "global.amazon.ergo-1.0" and kwargs["region_name"] == "eu-north-1"
    assert kwargs["additional_args"] == {"projectIdentifier": "proj_abcdefghijklmnopqrst"}
    from strands.models import BedrockModel
    request = BedrockModel(**kwargs).format_request(
        [{"role": "user", "content": [{"text": "hi"}]}], None, [{"text": "sys"}],
    )
    assert request["projectIdentifier"] == "proj_abcdefghijklmnopqrst"
    assert request["modelId"] == "global.amazon.ergo-1.0"
    blank = Settings.from_env({"STATE_DIR": str(tmp_path), "BEDROCK_PROJECT_ID": "  "})
    assert blank.bedrock_project_id is None
    assert "additional_args" not in bedrock_model_kwargs(blank)


def test_conversation_done_states_default_includes_completed_and_processed():
    done = frozenset({"COMPLETED", "processed"})
    assert Settings(state_dir=Path("/tmp/x")).conversation_done_states == done
    assert Settings.from_env({"STATE_DIR": "/tmp/x"}).conversation_done_states == done
    only_processed = Settings.from_env({"STATE_DIR": "/tmp/x", "CONVERSATION_DONE_STATES": "processed"})
    assert only_processed.conversation_done_states == frozenset({"processed"})


def test_default_agent_factory_passes_load_tools_from_directory_false(monkeypatch, tmp_path):
    captured = {}

    class FakeAgent:
        def __init__(self, *args, **kwargs):
            captured["kwargs"] = kwargs

    import strands
    monkeypatch.setattr(strands, "Agent", FakeAgent)
    from bee_grokbot_export import agent as agent_mod
    monkeypatch.setattr(agent_mod, "build_model", lambda settings: "model")
    profile = write_profile(tmp_path / "profile.yaml")
    tools = ["only-explicit"]
    settings = Settings.from_env({"STATE_DIR": str(tmp_path), "PROFILE_PATH": str(profile)})
    default_agent_factory(settings, tools)
    assert captured["kwargs"]["load_tools_from_directory"] is False
    assert captured["kwargs"]["tools"] is tools
    assert captured["kwargs"]["callback_handler"] is None
    assert captured["kwargs"]["model"] == "model"
    assert "ExampleCorp" in captured["kwargs"]["system_prompt"]
    assert "export_item" in captured["kwargs"]["system_prompt"]


def test_default_agent_factory_does_not_stat_cwd_tools(monkeypatch, tmp_path):
    """strands 1.69 stats ./tools even when the flag is False; that must not run."""
    from strands.tools.registry import ToolRegistry

    scanned = []

    def boom(self):
        scanned.append(str(Path.cwd() / "tools"))
        raise PermissionError(13, "Permission denied", "/root/tools")

    monkeypatch.setattr(ToolRegistry, "get_tools_dirs", boom)
    monkeypatch.setattr("bee_grokbot_export.agent.build_model", lambda settings: "model")

    class FakeAgent:
        def __init__(self, *args, **kwargs):
            from strands.tools.registry import ToolRegistry as Registry
            Registry().get_tools_dirs()

    monkeypatch.setattr("strands.Agent", FakeAgent)
    profile = write_profile(tmp_path / "profile.yaml")
    default_agent_factory(Settings.from_env({"STATE_DIR": str(tmp_path), "PROFILE_PATH": str(profile)}), [])
    assert scanned == []


def test_config_validation(tmp_path):
    profile = write_profile(tmp_path / "profile.yaml")
    base = {"STATE_DIR": str(tmp_path / "state"), "PROFILE_PATH": str(profile)}
    with pytest.raises(ConfigError, match="S3_BUCKET"):
        Settings.from_env(base).validate()
    with pytest.raises(ConfigError, match="BEDROCK_PROJECT_ID"):
        Settings.from_env({**base, "BEDROCK_PROJECT_ID": "bad"}).validate(dry_run=True)
    with pytest.raises(ConfigError, match="application inference profile"):
        Settings.from_env({
            **base,
            "BEDROCK_PROJECT_ID": "proj_abc",
            "BEDROCK_MODEL_ID": "arn:aws:bedrock:eu-north-1::application-inference-profile/x",
        }).validate(dry_run=True)
    with pytest.raises(ConfigError, match="WEBHOOK_SECRET"):
        Settings.from_env({
            **base, "S3_BUCKET": "b", "WEBHOOK_URL": "https://webhook.example/hook", "WEBHOOK_SECRET": "short",
        }).validate()
    with pytest.raises(ConfigError, match="SINK"):
        Settings.from_env({**base, "SINK": "files"}).validate(dry_run=True)
    with pytest.raises(ConfigError, match="profile"):
        Settings.from_env({
            "STATE_DIR": str(tmp_path / "state"),
            "PROFILE_PATH": str(tmp_path / "missing.yaml"),
        }).validate(dry_run=True)


def test_sink_requirements_are_conditional(tmp_path):
    profile = write_profile(tmp_path / "profile.yaml")
    base = {"STATE_DIR": str(tmp_path / "state"), "PROFILE_PATH": str(profile)}
    with pytest.raises(ConfigError, match="LOCAL_EXPORT_DIR"):
        Settings.from_env({**base, "SINK": "local"}).validate()
    local = Settings.from_env({**base, "SINK": "local", "LOCAL_EXPORT_DIR": str(tmp_path / "out")})
    local.validate()
    assert local.webhook_url == "" and local.s3_bucket == ""
    webhook = Settings.from_env({
        **base,
        "SINK": "s3_webhook",
        "S3_BUCKET": "b",
        "WEBHOOK_URL": "https://webhook.example/hook",
        "WEBHOOK_SECRET": SECRET,
    })
    webhook.validate()
    assert webhook.local_export_dir is None
    Settings.from_env({**base, "SINK": "s3_webhook"}).validate(dry_run=True)
    Settings.from_env({**base, "SINK": "local"}).validate(dry_run=True)


def test_healthchecks_noop_without_url():
    http = FakeHttp()
    checks = Healthchecks(None, http=http)
    checks.start(); checks.success(); checks.fail("x")
    assert http.calls == []


def test_healthchecks_swallow_errors():
    class Boom:
        def post(self, *args, **kwargs):
            raise ConnectionError("down")
    Healthchecks("https://hc-ping.com/u", http=Boom()).fail("x")


def _main_env(monkeypatch, env):
    settings = env["settings"]
    monkeypatch.setenv("STATE_DIR", str(settings.state_dir))
    monkeypatch.setenv("PROFILE_PATH", str(settings.profile_path))
    monkeypatch.setenv("SINK", "s3_webhook")
    monkeypatch.setenv("S3_BUCKET", "b")
    monkeypatch.setenv("WEBHOOK_URL", "https://webhook.example/hook")
    monkeypatch.setenv("WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("HEALTHCHECKS_PING_URL", "https://hc-ping.com/uuid-test")


def test_main_pings_start_and_success(monkeypatch, env):
    _main_env(monkeypatch, env)
    env["bee"].changes.append(change_batch("c1"))
    http = FakeHttp()
    rc = main([], healthchecks_http=http,
              pipeline_factory=lambda settings, dry_run: Pipeline(
                  env["settings"], env["bee"], env["exporter"], agent_factory=scripted_factory({})))
    assert rc == 0
    assert [url for url, _ in http.calls] == ["https://hc-ping.com/uuid-test/start", "https://hc-ping.com/uuid-test"]
    assert b"sent=0" in http.calls[1][1]


def test_main_pings_fail_on_crash(monkeypatch, env):
    _main_env(monkeypatch, env)
    http = FakeHttp()

    def boom(settings, dry_run):
        raise RuntimeError("bee login expired")

    rc = main([], healthchecks_http=http, pipeline_factory=boom)
    assert rc == 2
    assert http.calls[-1][0] == "https://hc-ping.com/uuid-test/fail" and b"bee login expired" in http.calls[-1][1]


def test_main_pings_fail_on_item_error(monkeypatch, env):
    _main_env(monkeypatch, env)
    env["bee"].add_conversation(9)
    env["bee"].changes.append(change_batch("c1", conversations=[9]))
    env["hook"].fail_on = lambda payload: True
    http = FakeHttp()

    def plan(tools):
        tools["export_item"](category="personal", short_summary="x")

    rc = main([], healthchecks_http=http,
              pipeline_factory=lambda settings, dry_run: Pipeline(
                  env["settings"], env["bee"], env["exporter"],
                  agent_factory=scripted_factory({"9": plan})))
    assert rc == 1 and http.calls[-1][0].endswith("/fail") and b"errors=1" in http.calls[-1][1]


def test_main_missing_profile_fails_closed(monkeypatch, tmp_path, caplog):
    import logging
    monkeypatch.setenv("STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("PROFILE_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("SINK", "local")
    monkeypatch.setenv("LOCAL_EXPORT_DIR", str(tmp_path / "out"))
    with caplog.at_level(logging.ERROR):
        rc = main(["--dry-run"])
    assert rc == 2
    assert "profile" in caplog.text.lower()
    assert not (tmp_path / "out").exists()
