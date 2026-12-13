"""Shared path rules for the S3 object key and the vault-relative note path."""
import re
from dataclasses import dataclass
from typing import Any

from ..models import Item

VAULT_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_TYPES = frozenset({"conversation", "journal"})


class ExportError(RuntimeError):
    pass


@dataclass
class ExportResult:
    s3_key: str | None
    target_path: str
    payload: dict[str, Any]


def note_filename(item: Item) -> str:
    if item.item_type.value not in _TYPES or not _ID_RE.fullmatch(item.item_id):
        raise ExportError("unsafe item identity")
    return f"{item.item_type.value}-{item.item_id}.md"


def vault_relative_path(vault_folder: str, item: Item, date: str) -> str:
    if not VAULT_FOLDER_RE.fullmatch(vault_folder or ""):
        raise ExportError("unsafe vault folder")
    if not _DATE_RE.fullmatch(date or ""):
        raise ExportError("unsafe export date")
    return f"{vault_folder}/{date}/{note_filename(item)}"


def s3_object_key(prefix: str, item: Item, date: str) -> str:
    if not prefix or prefix.startswith("/") or ".." in prefix or not prefix.endswith("/"):
        raise ExportError("unsafe S3 prefix")
    if not _DATE_RE.fullmatch(date or ""):
        raise ExportError("unsafe export date")
    return f"{prefix}{date}/{note_filename(item)}"
