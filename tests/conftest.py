import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pytest

from bee_grokbot_export.config import Settings
from bee_grokbot_export.exporters import S3WebhookExporter

SECRET = "s" * 40
T0 = 1797012000  # 2026-12-11T18:00Z
ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_PROFILE = (ROOT / "config" / "profile.example.yaml").read_text(encoding="utf-8")


def write_profile(path: Path, text: str | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(EXAMPLE_PROFILE if text is None else text, encoding="utf-8")
    return path


def sync_markdown(conv_id: int, state: str = "processed", lines: list[str] | None = None,
                  short: str = "Chat about the weekend") -> str:
    lines = lines or ["Speaker 1: Want to cook dinner on Saturday?", "Speaker 2: Yes, I will bring dessert."]
    body = "\n".join(f"- {line}" for line in lines)
    return (f"# Conversation {conv_id}\n\n- start_time: 2026-12-11T18:00:00.000Z\n- end_time: 2026-12-11T18:30:00.000Z\n"
            f"- device_type: ios\n- state: {state}\n- created_at: 2026-12-11T18:00:00.000Z\n"
            f"- updated_at: 2026-12-11T19:00:00.000Z\n\n## Short Summary\n\n{short}\n\n## Summary\n\nDetails.\n\n"
            f"## Primary Location\n\n- (none)\n\n## Suggested Links\n\n- (none)\n\n## Transcriptions\n\n"
            f"### Transcription 9{conv_id}\n- realtime: false\n\n{body}\n\n")


def conversation_json(conv_id: int, state: str = "processed", lines: list[str] | None = None) -> dict:
    lines = lines or ["Speaker 1: Want to cook dinner on Saturday?", "Speaker 2: Yes, I will bring dessert."]
    utterances = []
    for index, line in enumerate(lines):
        speaker, _, text = line.partition(": ")
        utterances.append({"id": index, "speaker": speaker, "text": text, "start": index})
    return {"conversation": {"id": conv_id, "state": state, "start_time": 1797012000000, "end_time": None,
                             "short_summary": "Chat", "summary": "Details", "created_at": 1797012000000,
                             "updated_at": 1797012000000, "transcriptions": [{"id": 1, "utterances": utterances}]},
            "timezone": "Europe/Rome"}


class FakeBee:
    """In-memory BeeClient. Records every call."""

    def __init__(self, sync_dir: Path):
        self.sync_dir = sync_dir
        self.changes: list[dict] = []
        self.conversations: dict[str, dict] = {}
        self.sync_files: dict[str, tuple[str, str]] = {}
        self.journals: dict[str, dict] = {}
        self.calls: list[tuple] = []

    def add_conversation(self, conv_id: int, state="processed", lines=None, date="2026-12-11", in_sync=True,
                         sync_state=None):
        self.conversations[str(conv_id)] = conversation_json(conv_id, state, lines)["conversation"]
        if in_sync:
            self.sync_files[str(conv_id)] = (date, sync_markdown(conv_id, sync_state or state, lines))

    def add_journal(self, journal_id: str, text: str, state="READY"):
        self.journals[journal_id] = {"id": journal_id, "text": text, "state": state, "created_at": 1797012000000,
                                     "updated_at": 1797012000000}

    def sync_conversations(self, output_dir: Path) -> None:
        self.calls.append(("sync", str(output_dir)))
        for conv_id, (date, markdown) in self.sync_files.items():
            path = output_dir / "conversations" / date / f"{conv_id}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(markdown, encoding="utf-8")
        daily = output_dir / "daily" / "2026-12-11" / "summary.md"
        daily.parent.mkdir(parents=True, exist_ok=True)
        daily.write_text("# Daily Summary\n\nExampleCorp client meeting and weekend plans\n", encoding="utf-8")

    def changed(self, cursor):
        self.calls.append(("changed", cursor))
        return self.changes.pop(0) if self.changes else {
            "meta": {"next_cursor": cursor}, "conversations": [], "journals": [], "dailies": [], "facts": [], "todos": [],
        }

    def get_conversation(self, conv_id):
        self.calls.append(("get_conversation", conv_id))
        return self.conversations[str(conv_id)]

    def get_journal(self, journal_id):
        self.calls.append(("get_journal", journal_id))
        return self.journals[journal_id]

    def get_journal_markdown(self, journal_id):
        journal = self.journals[journal_id]
        return f"# Journal {journal_id}\n\n- state: {journal['state']}\n- created_at: yesterday\n\n{journal['text']}\n"


def change_batch(next_cursor: str, conversations=(), journals=(), dailies=()) -> dict:
    return {"meta": {"cursor": None, "next_cursor": next_cursor, "since": 0, "until": 1, "updated": True,
                     "timezone": "Europe/Rome"},
            "facts": [], "todos": [], "dailies": [{"id": daily} for daily in dailies],
            "conversations": [{"id": conv, "start_time": 1, "end_time": 2, "created_at": 1, "summary": None}
                              for conv in conversations],
            "journals": [{"id": journal, "text": None, "state": "READY", "created_at": 1, "updated_at": 1}
                         for journal in journals]}


class FakeS3:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.put_calls: list[dict] = []
        self.presign_calls: list[dict] = []

    def put_object(self, **kwargs):
        self.put_calls.append(kwargs)
        self.objects[kwargs["Key"]] = kwargs["Body"]

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.presign_calls.append({"op": op, "Params": Params, "ExpiresIn": ExpiresIn})
        return (f"https://{Params['Bucket']}.s3.eu-north-1.amazonaws.com/{Params['Key']}"
                f"?X-Amz-Expires={ExpiresIn}&X-Amz-Signature=fake")


@dataclass
class FakeResp:
    status_code: int


class FakeWebhook:
    def __init__(self):
        self.posts: list[dict] = []
        self.fail_on: Callable[[dict], bool] = lambda payload: False

    def __call__(self, url, data, headers, timeout):
        payload = json.loads(data)
        self.posts.append({"url": url, "data": data, "headers": headers, "payload": payload})
        return FakeResp(500 if self.fail_on(payload) else 200)


class FakeHttp:
    def __init__(self):
        self.calls: list[tuple[str, bytes]] = []

    def post(self, url, params=None, data=b"", timeout=None):
        self.calls.append((url, data))
        return FakeResp(200)


class ScriptedAgent:
    def __init__(self, tools: list, plan: Callable[[dict], None]):
        self.tools = {tool.tool_name: tool for tool in tools}
        self.plan = plan
        self.prompts: list[str] = []

    def __call__(self, prompt, limits=None):
        self.prompts.append(prompt)
        self.plan(self.tools)


def scripted_factory(plans: dict[str, Callable[[dict], None]], seen: list | None = None):
    """plans keyed by item id; each plan receives {tool_name: tool}."""
    def factory(settings, tools):
        if seen is not None:
            seen.append([tool.tool_name for tool in tools])

        def run(prompt, limits=None):
            item_id = prompt.split(" id ")[1].split(".")[0]
            plans[item_id]({tool.tool_name: tool for tool in tools})

        return _Callable(run)
    return factory


class _Callable:
    def __init__(self, fn):
        self.fn = fn

    def __call__(self, prompt, limits=None):
        return self.fn(prompt, limits)


@pytest.fixture
def env(tmp_path):
    state = tmp_path / "state"
    denylist = tmp_path / "denylist.txt"
    denylist.write_text("# work terms\nExampleCorp\nAcme Corp\n", encoding="utf-8")
    profile = write_profile(tmp_path / "profile.yaml")
    settings = Settings.from_env({
        "STATE_DIR": str(state),
        "BEE_SYNC_DIR": str(tmp_path / "bee-sync"),
        "S3_BUCKET": "bee-export-test",
        "WEBHOOK_URL": "https://webhook.example/hook",
        "WEBHOOK_SECRET": SECRET,
        "DENYLIST_PATH": str(denylist),
        "PROFILE_PATH": str(profile),
        "HEALTHCHECKS_PING_URL": "https://hc-ping.com/uuid-test",
    })
    s3, hook = FakeS3(), FakeWebhook()
    exporter = S3WebhookExporter(
        bucket=settings.s3_bucket, prefix=settings.s3_prefix, vault_folder="Bee",
        webhook_url=settings.webhook_url, webhook_secret=SECRET, s3_client=s3,
        expires=settings.presign_expires, http_post=hook, clock=lambda: T0,
    )
    bee = FakeBee(settings.bee_sync_dir)
    return {"settings": settings, "s3": s3, "hook": hook, "exporter": exporter, "bee": bee, "tmp": tmp_path}
