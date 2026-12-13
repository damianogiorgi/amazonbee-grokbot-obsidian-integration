"""Write approved markdown into a local directory (an Obsidian vault, or any folder)."""
import hashlib
import logging
import os
from pathlib import Path
from typing import Any

from ..models import Category, Item
from .paths import ExportError, ExportResult, vault_relative_path

log = logging.getLogger(__name__)


class LocalFolderExporter:
    """Create `<root>/<vault folder>/<date>/<type>-<id>.md`.

    An existing file with the same bytes is left in place. An existing file with
    different bytes is an error. `--dry-run` records the path and writes nothing.
    """

    def __init__(self, *, root: Path | None, vault_folder: str, dry_run: bool = False):
        if root is None and not dry_run:
            raise ExportError("LOCAL_EXPORT_DIR is required when SINK=local")
        self.root = Path(root) if root is not None else None
        self.vault_folder = vault_folder
        self.dry_run = dry_run
        self.calls: list[dict[str, Any]] = []

    def export(self, *, item: Item, category: Category, short_summary: str, markdown: bytes,
               date: str) -> ExportResult:
        relative = vault_relative_path(self.vault_folder, item, date)
        self.calls.append({
            "item": item.key,
            "category": category.value,
            "bytes": len(markdown),
            "target_path": relative,
            "dry_run": self.dry_run,
        })
        if self.dry_run:
            log.info("[dry-run] would write %s as %s (%d bytes) -> %s",
                     item.key, category.value, len(markdown), relative)
            return ExportResult(s3_key=None, target_path=relative, payload={})
        assert self.root is not None
        target = resolve_under(self.root, relative)
        write_bytes_no_clobber(target, markdown)
        log.info("wrote %s as %s -> %s", item.key, category.value, relative)
        digest = hashlib.sha256(markdown).hexdigest()
        return ExportResult(
            s3_key=None,
            target_path=relative,
            payload={"target_path": relative, "content_sha256": digest, "bytes": len(markdown)},
        )


def resolve_under(root: Path, relative: str) -> Path:
    """Resolve `relative` and refuse to leave `root`, including through symlinks."""
    parts = relative.split("/")
    if not parts or any(part in {"", ".", ".."} for part in parts):
        raise ExportError("unsafe relative path")
    root_resolved = Path(root).resolve()
    candidate = root_resolved.joinpath(*parts)
    parent_resolved = candidate.parent.resolve()
    if parent_resolved != root_resolved and root_resolved not in parent_resolved.parents:
        raise ExportError("target path escapes the export directory")
    target = parent_resolved / candidate.name
    if target.is_symlink():
        raise ExportError("refusing to follow a symlink")
    if target.exists():
        leaf = target.resolve()
        if leaf != root_resolved and root_resolved not in leaf.parents:
            raise ExportError("target path escapes the export directory")
    return target


def write_bytes_no_clobber(path: Path, data: bytes) -> None:
    """Publish `data` at `path` without replacing a different existing file.

    The bytes are written to a temporary file in the same directory and then
    hard-linked into place, so a crash does not leave a partial note at `path`.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise ExportError("refusing to follow a symlink")
    if path.exists():
        _require_same_file(path, data)
        return
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(tmp, path)
        except FileExistsError:
            _require_same_file(path, data)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
    _fsync_dir(path.parent)


def _require_same_file(path: Path, data: bytes) -> None:
    if path.is_symlink() or not path.is_file():
        raise ExportError("refusing to replace a non-regular file")
    if path.read_bytes() != data:
        raise ExportError("refusing to overwrite a different existing file")


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)
