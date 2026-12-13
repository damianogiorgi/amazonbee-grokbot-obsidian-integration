"""Records what would be exported. No S3, no webhook, no local writes. Logs ids and sizes only."""
import logging
from typing import Any

from ..models import Category, Item
from .paths import ExportResult, s3_object_key, vault_relative_path

log = logging.getLogger(__name__)


class DryRunExporter:
    def __init__(self, prefix: str = "personal-export/", vault_folder: str = "Bee"):
        self.prefix, self.vault_folder = prefix, vault_folder
        self.calls: list[dict[str, Any]] = []

    def export(self, *, item: Item, category: Category, short_summary: str, markdown: bytes,
               date: str) -> ExportResult:
        key = s3_object_key(self.prefix, item, date)
        target = vault_relative_path(self.vault_folder, item, date)
        self.calls.append({"item": item.key, "category": category.value, "bytes": len(markdown),
                           "s3_key": key, "target_path": target})
        log.info("[dry-run] would export %s as %s (%d bytes) -> %s",
                 item.key, category.value, len(markdown), target)
        return ExportResult(s3_key=key, target_path=target, payload={})
