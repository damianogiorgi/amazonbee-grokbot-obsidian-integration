"""Read-only wrapper around the Bee CLI (bee-computer/bee-cli).

Only these subcommands are ever executed (argv list, never a shell):
  bee changed [--cursor C] --json
  bee sync --output DIR --only conversations
  bee conversations get ID --json
  bee journals get ID [--json]
"""
import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable

_JOURNAL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_STATE_LINE_RE = re.compile(r"^- state: (\S+)\s*$", re.MULTILINE)
_DATE_DIR_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BeeError(RuntimeError):
    pass


def conversation_id(value: Any) -> str:
    try:
        n = int(str(value))
    except ValueError as exc:
        raise BeeError(f"invalid conversation id {value!r}") from exc
    if n <= 0:
        raise BeeError(f"invalid conversation id {value!r}")
    return str(n)


def journal_id(value: Any) -> str:
    s = str(value)
    if not _JOURNAL_ID_RE.match(s):
        raise BeeError("invalid journal id")
    return s


class BeeClient:
    def __init__(self, bin_path: str = "bee", timeout: int = 300,
                 runner: Callable[..., subprocess.CompletedProcess] = subprocess.run):
        self.bin_path = bin_path
        self.timeout = timeout
        self._runner = runner

    def _run(self, args: list[str]) -> str:
        proc = self._runner([self.bin_path, *args], capture_output=True, text=True,
                            timeout=self.timeout, check=False)
        if proc.returncode != 0:
            err = (proc.stderr or "").strip().replace("\n", " ")[:300]
            raise BeeError(f"bee {' '.join(args[:2])} failed (exit {proc.returncode}): {err}")
        return proc.stdout

    def _json(self, args: list[str]) -> Any:
        out = self._run(args)
        try:
            return json.loads(out)
        except json.JSONDecodeError as exc:
            raise BeeError(f"bee {' '.join(args[:2])} returned invalid JSON") from exc

    def changed(self, cursor: str | None) -> dict:
        args = ["changed"] + (["--cursor", cursor] if cursor else []) + ["--json"]
        data = self._json(args)
        # Verified shape (bee-cli sources/commands/changed): {meta:{next_cursor,...}, facts, todos,
        # dailies, conversations:[...], journals:[...]}
        if not isinstance(data, dict) or "meta" not in data:
            raise BeeError("unexpected 'bee changed --json' shape (no meta)")
        for k in ("conversations", "journals"):
            if not isinstance(data.get(k), list):
                raise BeeError(f"unexpected 'bee changed --json' shape ({k})")
        return data

    def sync_conversations(self, output_dir: Path) -> None:
        self._run(["sync", "--output", str(output_dir), "--only", "conversations"])

    def get_conversation(self, conv_id: str) -> dict:
        data = self._json(["conversations", "get", conversation_id(conv_id), "--json"])
        conv = data.get("conversation") if isinstance(data, dict) else None
        if not isinstance(conv, dict):
            raise BeeError("unexpected 'bee conversations get --json' shape")
        if data.get("timezone") and "timezone" not in conv:
            conv = {**conv, "timezone": data["timezone"]}
        return conv

    def get_journal(self, j_id: str) -> dict:
        data = self._json(["journals", "get", journal_id(j_id), "--json"])
        if not isinstance(data, dict) or "state" not in data:
            raise BeeError("unexpected 'bee journals get --json' shape")
        return data

    def get_journal_markdown(self, j_id: str) -> str:
        """Unaltered markdown rendering of a journal (bee sync does NOT export journals)."""
        return self._run(["journals", "get", journal_id(j_id)])


# ---- bee sync mirror helpers ------------------------------------------------

def find_sync_conversation_file(sync_dir: Path, conv_id: str) -> Path | None:
    """bee sync layout (verified): <out>/conversations/YYYY-MM-DD/<id>.md"""
    conv_dir = (sync_dir / "conversations").resolve()
    cid = conversation_id(conv_id)
    matches = [p for p in conv_dir.glob(f"*/{cid}.md")
               if p.is_file() and _DATE_DIR_RE.match(p.parent.name)]
    if not matches:
        return None
    best = max(matches, key=lambda p: p.stat().st_mtime)
    assert_not_daily_summary(best, sync_dir)
    return best


def assert_not_daily_summary(path: Path, sync_dir: Path) -> None:
    """Hard guarantee: daily/*/summary.md (mixes work and personal) is never forwarded."""
    resolved = path.resolve()
    conv_dir = (sync_dir / "conversations").resolve()
    if resolved.name == "summary.md" or "daily" in resolved.relative_to(sync_dir.resolve()).parts \
            or conv_dir not in resolved.parents:
        raise BeeError("refusing to export a file outside bee-sync/conversations (daily summary?)")


def sync_file_state(text: str) -> str | None:
    m = _STATE_LINE_RE.search(text[:2000])
    return m.group(1) if m else None


def utterance_lines(conversation: dict) -> list[str]:
    lines: list[str] = []
    for tr in conversation.get("transcriptions") or []:
        for u in (tr or {}).get("utterances") or []:
            text = (u or {}).get("text")
            if text:
                lines.append(f"{(u.get('speaker') or 'unknown')}: {text}")
    return lines
