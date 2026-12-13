"""Orchestrator and CLI entrypoint: bee-grokbot-export [--dry-run]."""
import argparse
import logging
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .agent import AgentFactory, classify_and_export, default_agent_factory
from .bee import BeeClient, conversation_id, find_sync_conversation_file, journal_id, sync_file_state
from .config import ConfigError, Settings
from .exporters import DryRunExporter, LocalFolderExporter, S3WebhookExporter
from .guardrails import compile_denylist, load_denylist
from .healthchecks import Healthchecks
from .models import Item, ItemType
from .state import CursorStore, PendingStore, ProcessedStore, run_lock
from .tools import ItemContext

log = logging.getLogger("bee_grokbot_export")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


@dataclass
class RunReport:
    sent: int = 0
    discarded: int = 0
    blocked: int = 0
    no_decision: int = 0
    skipped_duplicate: int = 0
    pending: int = 0
    errors: list[str] = field(default_factory=list)
    cursor_advanced: bool = False

    def summary(self) -> str:
        return (f"sent={self.sent} discarded={self.discarded} blocked={self.blocked} "
                f"no_decision={self.no_decision} duplicates={self.skipped_duplicate} "
                f"pending={self.pending} errors={len(self.errors)} cursor_advanced={self.cursor_advanced}")


class _Pending(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _local_date(epoch_ms: Any, tz: str) -> str:
    return datetime.fromtimestamp(int(epoch_ms) / 1000, ZoneInfo(tz)).strftime("%Y-%m-%d")


class Pipeline:
    def __init__(self, settings: Settings, bee: BeeClient, exporter: Any, *, dry_run: bool = False,
                 agent_factory: AgentFactory = default_agent_factory,
                 now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self.s, self.bee, self.exporter, self.dry_run = settings, bee, exporter, dry_run
        self.agent_factory, self.now = agent_factory, now
        state_dir = settings.state_dir
        self.cursor = CursorStore(state_dir / ".bee-cursor")
        self.processed = ProcessedStore(state_dir / ".processed-ids.json")
        self.pending = PendingStore(state_dir / ".pending-ids.json")
        self.denylist = compile_denylist(load_denylist(settings.denylist_path))

    def _prepare_conversation(self, item: Item) -> ItemContext:
        detail = self.bee.get_conversation(item.item_id)
        state = str(detail.get("state", ""))
        if state not in self.s.conversation_done_states:
            raise _Pending(f"state:{state or 'unknown'}")
        path = find_sync_conversation_file(self.s.bee_sync_dir, item.item_id)
        if path is None:
            raise _Pending("sync_file_missing")
        text = path.read_text(encoding="utf-8")
        if sync_file_state(text) not in self.s.conversation_done_states:
            raise _Pending("sync_file_stale")
        date = path.parent.name if _DATE_RE.match(path.parent.name) else _local_date(detail["start_time"], self.s.timezone)
        return ItemContext(item=item, detail=detail, export_date=date,
                           load_unaltered=lambda p=path: p.read_bytes(),  # exact bytes, untouched
                           exporter=self.exporter, denylist=self.denylist,
                           denylist_scope=self.s.denylist_scope, mixed_max_chars=self.s.mixed_max_chars)

    def _prepare_journal(self, item: Item) -> ItemContext:
        detail = self.bee.get_journal(item.item_id)
        state = str(detail.get("state", ""))
        if state not in self.s.journal_done_states:
            raise _Pending(f"state:{state or 'unknown'}")
        date = _local_date(detail["created_at"], self.s.timezone)
        return ItemContext(item=item, detail=detail, export_date=date,
                           # bee sync does not export journals: use the CLI markdown, unmodified
                           load_unaltered=lambda i=item.item_id: self.bee.get_journal_markdown(i).encode("utf-8"),
                           exporter=self.exporter, denylist=self.denylist,
                           denylist_scope=self.s.denylist_scope, mixed_max_chars=self.s.mixed_max_chars)

    def _candidates(self, changed: dict) -> list[Item]:
        seen: dict[str, Item] = {}
        for conversation in changed.get("conversations", []):
            item = Item(ItemType.CONVERSATION, conversation_id(conversation.get("id")))
            seen.setdefault(item.key, item)
        for journal in changed.get("journals", []):
            item = Item(ItemType.JOURNAL, journal_id(journal.get("id")))
            seen.setdefault(item.key, item)
        for key in self.pending.keys():
            kind, _, item_id = key.partition(":")
            item = Item(ItemType(kind), item_id)
            seen.setdefault(item.key, item)
        # dailies, facts, and todos are ignored: daily summaries are never forwarded
        return list(seen.values())

    def _expire_pending(self, key: str) -> bool:
        entry = self.pending.get(key) or {}
        first = entry.get("first_seen")
        if not first:
            return False
        age = (self.now() - datetime.fromisoformat(first)).days
        return age > self.s.pending_max_age_days

    def run(self, max_items: int | None = None) -> RunReport:
        report = RunReport()
        if self.s.bee_sync_enabled:
            self.bee.sync_conversations(self.s.bee_sync_dir)
        cursor = self.cursor.read()
        changed = self.bee.changed(cursor)
        next_cursor = (changed.get("meta") or {}).get("next_cursor")
        items = self._candidates(changed)
        if max_items is not None:
            items = items[:max_items]
        now_iso = self.now().isoformat()
        for item in items:
            if item.key in self.processed:
                report.skipped_duplicate += 1
                if not self.dry_run:
                    self.pending.remove(item.key)
                continue
            try:
                ctx = (self._prepare_conversation(item) if item.item_type is ItemType.CONVERSATION
                       else self._prepare_journal(item))
            except _Pending as pending:
                report.pending += 1
                log.info("%s: pending (%s)", item.key, pending.reason)
                if self.dry_run:
                    continue
                if item.key in self.pending and self._expire_pending(item.key):
                    log.warning("%s pending too long (%s): giving up", item.key, pending.reason)
                    self.pending.remove(item.key)
                    self.processed.set(item.key, {"outcome": "expired_pending", "reason": pending.reason, "at": now_iso})
                else:
                    self.pending.add(item.key, pending.reason, now_iso)
                continue
            except Exception as exc:  # noqa: BLE001
                report.errors.append(f"{item.key}: {type(exc).__name__}: {str(exc)[:200]}")
                log.error("%s: preparation failed: %s", item.key, exc)
                continue
            try:
                decision = classify_and_export(ctx, self.s, self.agent_factory)
            except Exception as exc:  # noqa: BLE001
                report.errors.append(f"{item.key}: {type(exc).__name__}: {str(exc)[:200]}")
                log.error("%s: failed: %s", item.key, exc)
                continue
            counter = decision.outcome if decision.outcome in ("sent", "discarded", "blocked") else "no_decision"
            setattr(report, counter, getattr(report, counter) + 1)
            if not self.dry_run:
                self.processed.set(item.key, {"outcome": decision.outcome, "category": decision.category,
                                              "reason": decision.reason, "s3_key": decision.s3_key, "at": now_iso})
                self.pending.remove(item.key)
        if not report.errors and next_cursor and not self.dry_run:
            self.cursor.write(next_cursor)
            report.cursor_advanced = True
        return report


def build_exporter(settings: Settings, dry_run: bool) -> Any:
    if settings.sink == "local":
        return LocalFolderExporter(
            root=settings.local_export_dir,
            vault_folder=settings.vault_folder,
            dry_run=dry_run,
        )
    if dry_run:
        return DryRunExporter(settings.s3_prefix, settings.vault_folder)
    if settings.sink != "s3_webhook":
        raise ConfigError("SINK must be 's3_webhook' or 'local'")
    import boto3
    from botocore.config import Config
    s3 = boto3.client(
        "s3",
        region_name=settings.aws_region,
        config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}),
    )
    return S3WebhookExporter(
        bucket=settings.s3_bucket,
        prefix=settings.s3_prefix,
        vault_folder=settings.vault_folder,
        webhook_url=settings.webhook_url,
        webhook_secret=settings.webhook_secret,
        s3_client=s3,
        expires=settings.presign_expires,
    )


def build_pipeline(settings: Settings, dry_run: bool) -> Pipeline:
    bee = BeeClient(settings.bee_bin, settings.bee_timeout)
    return Pipeline(settings, bee, build_exporter(settings, dry_run), dry_run=dry_run)


def main(argv: list[str] | None = None, *, pipeline_factory: Callable[[Settings, bool], Pipeline] = build_pipeline,
         healthchecks_http: Any = None) -> int:
    parser = argparse.ArgumentParser(
        prog="bee-grokbot-export",
        description="Classify Amazon Bee items and export the approved notes.",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="classify only: no S3, no webhook, no local files, and no state changes")
    parser.add_argument("--max-items", type=int, default=None, help="process at most N items (for a trial run)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for noisy in ("botocore", "urllib3", "strands"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    settings = Settings.from_env()
    checks = Healthchecks(None if args.dry_run else settings.healthchecks_ping_url,
                          **({"http": healthchecks_http} if healthchecks_http is not None else {}))
    checks.start()
    try:
        settings.validate(dry_run=args.dry_run)
        with run_lock(settings.state_dir):
            report = pipeline_factory(settings, args.dry_run).run(max_items=args.max_items)
    except Exception as exc:  # noqa: BLE001
        message = f"bee-grokbot-export crashed: {type(exc).__name__}: {str(exc)[:300]}"
        log.error(message)
        checks.fail(message)
        return 2
    log.info("run finished: %s", report.summary())
    if report.errors:
        checks.fail(report.summary() + "\n" + "\n".join(report.errors[:10]))
        return 1
    checks.success(report.summary())
    return 0


if __name__ == "__main__":
    sys.exit(main())
