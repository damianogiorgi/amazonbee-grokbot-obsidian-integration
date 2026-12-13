"""Small domain types."""
from dataclasses import dataclass
from enum import Enum


class ItemType(str, Enum):
    CONVERSATION = "conversation"
    JOURNAL = "journal"


class Category(str, Enum):
    PERSONAL = "personal"
    COMMUNITY = "community"
    WORK_ONLY = "work_only"
    MIXED = "mixed"
    AMBIGUOUS = "ambiguous"


EXPORTABLE = frozenset({Category.PERSONAL, Category.COMMUNITY, Category.MIXED})
UNALTERED = frozenset({Category.PERSONAL, Category.COMMUNITY})


@dataclass(frozen=True)
class Item:
    item_type: ItemType
    item_id: str

    @property
    def key(self) -> str:
        return f"{self.item_type.value}:{self.item_id}"


@dataclass
class Decision:
    """Outcome for one item. Never contains Bee content, only codes."""

    outcome: str  # sent | discarded | blocked | no_decision | dry_run
    category: str | None
    reason: str
    s3_key: str | None = None
