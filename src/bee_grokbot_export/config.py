"""Settings loaded from environment variables (systemd EnvironmentFile or .env)."""
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

from .exporters.paths import VAULT_FOLDER_RE


class ConfigError(ValueError):
    """Invalid or missing configuration."""


_SINKS = frozenset({"s3_webhook", "local"})
_PROJECT_ID_RE = re.compile(r"^proj_[A-Za-z0-9]+$")


def _bool(value: str | None, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _csv(value: str | None, default: frozenset[str]) -> frozenset[str]:
    if not value:
        return default
    return frozenset(v.strip() for v in value.split(",") if v.strip())


def _opt(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


@dataclass(frozen=True)
class Settings:
    state_dir: Path
    bee_bin: str = "bee"
    bee_sync_dir: Path = Path("bee-sync")
    bee_sync_enabled: bool = True
    bee_timeout: int = 300
    aws_region: str = "eu-north-1"
    # Amazon Ergo 1.0 has no in-Region inference. From eu-north-1 only the global
    # cross-Region profile works, and data may be processed in any commercial Region.
    bedrock_model_id: str = "global.amazon.ergo-1.0"
    # Optional Amazon Bedrock project (bedrock-runtime projects are in preview).
    bedrock_project_id: str | None = None
    bedrock_max_tokens: int = 8192
    sink: str = "s3_webhook"
    s3_bucket: str = ""
    s3_prefix: str = "personal-export/"
    presign_expires: int = 1800
    webhook_url: str = ""
    webhook_secret: str = ""
    local_export_dir: Path | None = None
    profile_path: Path = Path("./config/profile.yaml")
    healthchecks_ping_url: str | None = None
    denylist_path: Path | None = None
    denylist_scope: str = "all"  # "all" also checks unaltered personal/community files; "mixed" checks snippets only
    timezone: str = "Europe/Rome"
    vault_folder: str = "Bee"
    conversation_done_states: frozenset[str] = field(
        default_factory=lambda: frozenset({"COMPLETED", "processed"}))
    journal_done_states: frozenset[str] = field(default_factory=lambda: frozenset({"READY"}))
    pending_max_age_days: int = 7
    agent_max_turns: int = 10
    mixed_max_chars: int = 3000

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        e = dict(os.environ if env is None else env)
        state_dir = Path(e.get("STATE_DIR", "./state")).expanduser()
        denylist = _opt(e.get("DENYLIST_PATH"))
        local_dir = _opt(e.get("LOCAL_EXPORT_DIR"))
        sink = (e.get("SINK") or "s3_webhook").strip().lower() or "s3_webhook"
        return cls(
            state_dir=state_dir,
            bee_bin=e.get("BEE_BIN", "bee"),
            bee_sync_dir=Path(e.get("BEE_SYNC_DIR", str(state_dir / "bee-sync"))).expanduser(),
            bee_sync_enabled=_bool(e.get("BEE_SYNC_ENABLED"), True),
            bee_timeout=int(e.get("BEE_TIMEOUT", "300")),
            aws_region=e.get("AWS_REGION", "eu-north-1"),
            bedrock_model_id=e.get("BEDROCK_MODEL_ID", "global.amazon.ergo-1.0"),
            bedrock_project_id=_opt(e.get("BEDROCK_PROJECT_ID")),
            bedrock_max_tokens=int(e.get("BEDROCK_MAX_TOKENS", "8192")),
            sink=sink,
            s3_bucket=e.get("S3_BUCKET", ""),
            s3_prefix=e.get("S3_PREFIX", "personal-export/"),
            presign_expires=int(e.get("PRESIGN_EXPIRES", "1800")),
            webhook_url=e.get("WEBHOOK_URL", ""),
            webhook_secret=e.get("WEBHOOK_SECRET", ""),
            local_export_dir=Path(local_dir).expanduser() if local_dir else None,
            profile_path=Path(e.get("PROFILE_PATH", "./config/profile.yaml")).expanduser(),
            healthchecks_ping_url=_opt(e.get("HEALTHCHECKS_PING_URL")),
            denylist_path=Path(denylist).expanduser() if denylist else None,
            denylist_scope=e.get("DENYLIST_SCOPE", "all").strip().lower(),
            timezone=e.get("TIMEZONE", "Europe/Rome"),
            vault_folder=e.get("VAULT_FOLDER", "Bee").strip("/"),
            conversation_done_states=_csv(
                e.get("CONVERSATION_DONE_STATES"), frozenset({"COMPLETED", "processed"})),
            journal_done_states=_csv(e.get("JOURNAL_DONE_STATES"), frozenset({"READY"})),
            pending_max_age_days=int(e.get("PENDING_MAX_AGE_DAYS", "7")),
            agent_max_turns=int(e.get("AGENT_MAX_TURNS", "10")),
            mixed_max_chars=int(e.get("MIXED_MAX_CHARS", "3000")),
        )

    def validate(self, dry_run: bool = False) -> None:
        if self.sink not in _SINKS:
            raise ConfigError("SINK must be 's3_webhook' or 'local'")
        if not self.s3_prefix or self.s3_prefix.startswith("/") or not self.s3_prefix.endswith("/"):
            raise ConfigError("S3_PREFIX must be non-empty, relative and end with '/'")
        if not 60 <= self.presign_expires <= 3600:
            raise ConfigError("PRESIGN_EXPIRES must be between 60 and 3600 seconds")
        if self.denylist_scope not in {"all", "mixed"}:
            raise ConfigError("DENYLIST_SCOPE must be 'all' or 'mixed'")
        if not VAULT_FOLDER_RE.fullmatch(self.vault_folder or ""):
            raise ConfigError(
                "VAULT_FOLDER must be a single folder name using letters, digits, '.', '_' or '-'"
            )
        if self.bedrock_project_id:
            if not _PROJECT_ID_RE.match(self.bedrock_project_id):
                raise ConfigError("BEDROCK_PROJECT_ID must look like proj_xxxxxxxx")
            if "application-inference-profile" in self.bedrock_model_id:
                # AWS: a request can use a project or an application inference profile, not both.
                raise ConfigError(
                    "BEDROCK_PROJECT_ID cannot be combined with an application inference profile ARN"
                )
        self._require_profile()
        if dry_run:
            return
        if self.sink == "local":
            if self.local_export_dir is None:
                raise ConfigError("missing required settings: LOCAL_EXPORT_DIR")
            return
        missing = [name for name, value in (
            ("S3_BUCKET", self.s3_bucket),
            ("WEBHOOK_URL", self.webhook_url),
            ("WEBHOOK_SECRET", self.webhook_secret),
        ) if not value]
        if missing:
            raise ConfigError("missing required settings: " + ", ".join(missing))
        if not self.webhook_url.startswith("https://") and not self.webhook_url.startswith("http://127.0.0.1"):
            raise ConfigError("WEBHOOK_URL must be https:// (or http://127.0.0.1 for local testing)")
        if len(self.webhook_secret) < 32:
            raise ConfigError("WEBHOOK_SECRET must be at least 32 characters")

    def _require_profile(self) -> None:
        from .profile import ProfileError, load_profile

        try:
            load_profile(self.profile_path)
        except ProfileError as exc:
            raise ConfigError(str(exc)) from exc
