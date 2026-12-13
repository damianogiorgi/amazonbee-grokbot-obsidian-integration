"""Load and validate the gitignored classification profile."""
from dataclasses import dataclass
from pathlib import Path

import yaml

from .prompts import render_system_prompt

_MAX_FILE_BYTES = 256 * 1024
_DEFAULT_OWNER = "the owner"
_DEFAULT_LANGUAGE = "the language of the recording"


class ProfileError(ValueError):
    """The classification profile is missing or invalid. The run must stop."""


@dataclass(frozen=True)
class Profile:
    owner_name: str
    owner_role: str
    employer: str
    work_description: str
    extra_rules: tuple[str, ...]
    personal_examples: tuple[str, ...]
    community_enabled: bool
    community_description: str
    output_language: str

    @property
    def system_prompt(self) -> str:
        return render_system_prompt(self)


def load_profile(path: Path | str) -> Profile:
    """Read `path` and return a profile. Raise ProfileError instead of guessing."""
    path = Path(path)
    if not path.is_file():
        raise ProfileError(
            f"classification profile not found at {path}. "
            "Copy config/profile.example.yaml to this path and edit it. "
            "Refusing to run without a profile."
        )
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ProfileError(
            f"cannot read classification profile at {path}: {exc.strerror or type(exc).__name__}"
        ) from exc
    if size > _MAX_FILE_BYTES:
        raise ProfileError(f"classification profile at {path} is too large")
    try:
        raw = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ProfileError(f"classification profile at {path} must be UTF-8 text") from exc
    except OSError as exc:
        raise ProfileError(
            f"cannot read classification profile at {path}: {exc.strerror or type(exc).__name__}"
        ) from exc
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ProfileError(
            f"classification profile at {path} is not valid YAML ({type(exc).__name__})"
        ) from exc
    if not isinstance(data, dict):
        raise ProfileError(f"classification profile at {path} must be a YAML mapping")
    try:
        return _parse(data)
    except ProfileError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ProfileError(f"classification profile at {path} is invalid") from exc


def _parse(data: dict) -> Profile:
    owner = _mapping(data, "owner")
    work = _mapping(data, "work")
    personal = _mapping(data, "personal")
    community = _mapping(data, "community")

    name = _text(owner.get("name", ""), key="owner.name", required=False, max_len=80)
    role = _text(owner.get("role"), key="owner.role", required=True, max_len=400)
    employer = _text(work.get("employer"), key="work.employer", required=True, max_len=120)
    description = _text(work.get("description"), key="work.description", required=True, max_len=800)
    extra = _str_list(
        work.get("extra_rules", []), key="work.extra_rules", required=False, max_items=20, item_max=400,
    )
    examples = _str_list(
        personal.get("examples"), key="personal.examples", required=True, max_items=30, item_max=80,
    )
    if "enabled" not in community:
        raise ProfileError("profile missing required value: community.enabled")
    enabled = community.get("enabled")
    if not isinstance(enabled, bool):
        raise ProfileError("profile key community.enabled must be true or false")
    community_description = _text(
        community.get("description", ""),
        key="community.description",
        required=enabled,
        max_len=800,
    )
    language = _text(
        data.get("output_language", _DEFAULT_LANGUAGE),
        key="output_language",
        required=False,
        max_len=120,
    )
    return Profile(
        owner_name=name or _DEFAULT_OWNER,
        owner_role=role,
        employer=employer,
        work_description=description,
        extra_rules=extra,
        personal_examples=examples,
        community_enabled=enabled,
        community_description=community_description,
        output_language=language or _DEFAULT_LANGUAGE,
    )


def _mapping(data: dict, key: str) -> dict:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ProfileError(f"profile key {key} must be a mapping")
    return value


def _text(value: object, *, key: str, required: bool, max_len: int) -> str:
    if value is None or value == "":
        if required:
            raise ProfileError(f"profile missing required value: {key}")
        return ""
    if not isinstance(value, str):
        raise ProfileError(f"profile key {key} must be a string")
    collapsed = " ".join(value.split())
    if required and not collapsed:
        raise ProfileError(f"profile missing required value: {key}")
    if len(collapsed) > max_len:
        raise ProfileError(f"profile key {key} exceeds {max_len} characters")
    return collapsed


def _str_list(value: object, *, key: str, required: bool, max_items: int, item_max: int) -> tuple[str, ...]:
    if value is None:
        if required:
            raise ProfileError(f"profile missing required value: {key}")
        return ()
    if not isinstance(value, list):
        raise ProfileError(f"profile key {key} must be a list of strings")
    if len(value) > max_items:
        raise ProfileError(f"profile key {key} exceeds {max_items} items")
    items = tuple(
        _text(item, key=f"{key}[{index}]", required=True, max_len=item_max)
        for index, item in enumerate(value)
    )
    if required and not items:
        raise ProfileError(f"profile key {key} must not be empty")
    return items
