import json

import pytest

from bee_grokbot_export.config import Settings
from bee_grokbot_export.exporters import DryRunExporter, ExportError, LocalFolderExporter
from bee_grokbot_export.models import Category, Item, ItemType
from bee_grokbot_export.runner import Pipeline, build_exporter
from conftest import change_batch, scripted_factory, sync_markdown, write_profile


def _item(item_id: str = "101") -> Item:
    return Item(ItemType.CONVERSATION, item_id)


def test_local_exporter_writes_nested_path(tmp_path):
    root = tmp_path / "vault"
    exporter = LocalFolderExporter(root=root, vault_folder="Bee")
    result = exporter.export(
        item=_item(), category=Category.PERSONAL, short_summary="Dinner",
        markdown=b"hello\n", date="2026-12-11",
    )
    target = root / "Bee" / "2026-12-11" / "conversation-101.md"
    assert target.read_bytes() == b"hello\n"
    assert result.s3_key is None
    assert result.target_path == "Bee/2026-12-11/conversation-101.md"
    assert result.payload["content_sha256"]
    again = exporter.export(
        item=_item(), category=Category.PERSONAL, short_summary="Dinner",
        markdown=b"hello\n", date="2026-12-11",
    )
    assert again.target_path == result.target_path
    assert target.read_bytes() == b"hello\n"


def test_local_exporter_refuses_a_different_file(tmp_path):
    root = tmp_path / "vault"
    target = root / "Bee" / "2026-12-11" / "conversation-101.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"keep me")
    exporter = LocalFolderExporter(root=root, vault_folder="Bee")
    with pytest.raises(ExportError, match="different existing file"):
        exporter.export(
            item=_item(), category=Category.PERSONAL, short_summary="Dinner",
            markdown=b"new bytes", date="2026-12-11",
        )
    assert target.read_bytes() == b"keep me"


def test_local_exporter_refuses_symlink_and_parent_segments(tmp_path):
    root = tmp_path / "vault"
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"secret")
    leaf_dir = root / "Bee" / "2026-12-11"
    leaf_dir.mkdir(parents=True)
    (leaf_dir / "conversation-101.md").symlink_to(outside)
    exporter = LocalFolderExporter(root=root, vault_folder="Bee")
    with pytest.raises(ExportError, match="symlink"):
        exporter.export(
            item=_item(), category=Category.PERSONAL, short_summary="Dinner",
            markdown=b"hello\n", date="2026-12-11",
        )
    assert outside.read_bytes() == b"secret"
    with pytest.raises(ExportError, match="vault folder"):
        LocalFolderExporter(root=root, vault_folder="../escape").export(
            item=_item(), category=Category.PERSONAL, short_summary="Dinner",
            markdown=b"hello\n", date="2026-12-11",
        )
    assert not (tmp_path / "escape").exists()


def test_local_exporter_dry_run_writes_nothing(tmp_path):
    exporter = LocalFolderExporter(root=None, vault_folder="Bee", dry_run=True)
    result = exporter.export(
        item=_item(), category=Category.PERSONAL, short_summary="Dinner",
        markdown=b"hello\n", date="2026-12-11",
    )
    assert result.target_path == "Bee/2026-12-11/conversation-101.md"
    assert exporter.calls[0]["dry_run"] is True
    assert list(tmp_path.rglob("*.md")) == []
    with pytest.raises(ExportError, match="LOCAL_EXPORT_DIR"):
        LocalFolderExporter(root=None, vault_folder="Bee", dry_run=False)


def test_build_exporter_selects_sink(tmp_path):
    profile = write_profile(tmp_path / "profile.yaml")
    base = {"STATE_DIR": str(tmp_path / "state"), "PROFILE_PATH": str(profile)}
    local_settings = Settings.from_env({
        **base, "SINK": "local", "LOCAL_EXPORT_DIR": str(tmp_path / "out"),
    })
    dry_local = build_exporter(local_settings, dry_run=True)
    assert isinstance(dry_local, LocalFolderExporter) and dry_local.dry_run is True
    dry_local.export(
        item=_item(), category=Category.PERSONAL, short_summary="Dinner",
        markdown=b"hello\n", date="2026-12-11",
    )
    assert not (tmp_path / "out").exists()
    real_local = build_exporter(local_settings, dry_run=False)
    real_local.export(
        item=_item(), category=Category.PERSONAL, short_summary="Dinner",
        markdown=b"hello\n", date="2026-12-11",
    )
    assert (tmp_path / "out" / "Bee" / "2026-12-11" / "conversation-101.md").read_bytes() == b"hello\n"
    webhook_settings = local_settings.__class__.from_env({**base, "SINK": "s3_webhook"})
    assert isinstance(build_exporter(webhook_settings, dry_run=True), DryRunExporter)


def test_pipeline_local_sink_writes_unaltered_markdown(env, tmp_path):
    root = tmp_path / "vault"
    exporter = LocalFolderExporter(root=root, vault_folder="Bee")
    env["bee"].add_conversation(101)
    env["bee"].changes.append(change_batch("c1", conversations=[101]))

    def plan(tools):
        tools["export_item"](category="personal", short_summary="Dinner plans")

    report = Pipeline(
        env["settings"], env["bee"], exporter, agent_factory=scripted_factory({"101": plan}),
    ).run()
    written = root / "Bee" / "2026-12-11" / "conversation-101.md"
    assert report.sent == 1 and not report.errors
    assert written.read_bytes() == sync_markdown(101).encode()
    assert env["s3"].put_calls == [] and env["hook"].posts == []
    stored = json.loads((env["settings"].state_dir / ".processed-ids.json").read_text())
    assert stored["conversation:101"]["s3_key"] is None


def test_pipeline_local_conflict_is_an_error_and_keeps_the_file(env, tmp_path):
    root = tmp_path / "vault"
    target = root / "Bee" / "2026-12-11" / "conversation-101.md"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"already here")
    exporter = LocalFolderExporter(root=root, vault_folder="Bee")
    env["bee"].add_conversation(101)
    env["bee"].changes.append(change_batch("c1", conversations=[101]))

    def plan(tools):
        tools["export_item"](category="personal", short_summary="Dinner plans")

    report = Pipeline(
        env["settings"], env["bee"], exporter, agent_factory=scripted_factory({"101": plan}),
    ).run()
    assert report.sent == 0 and report.errors
    assert "different existing file" in report.errors[0]
    assert target.read_bytes() == b"already here"
    assert not (env["settings"].state_dir / ".processed-ids.json").exists()
