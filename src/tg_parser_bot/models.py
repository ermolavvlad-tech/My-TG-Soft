from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class ParseMode(StrEnum):
    HYBRID = "hybrid"
    PARTICIPANTS = "participants"
    MESSAGES = "messages"


class Gender(StrEnum):
    MALE = "male"
    FEMALE = "female"
    UNKNOWN = "unknown"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class VpnComplaintCategory(StrEnum):
    CONNECTION = "connection"
    SPEED = "speed"
    STABILITY = "stability"
    ACCESS = "access"
    PAYMENT = "payment"
    SUPPORT = "support"
    SETUP = "setup"
    OTHER = "other"


class VpnComplaintSeverity(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass(frozen=True, slots=True)
class ParseFilters:
    premium: bool | None = None
    has_bio: bool | None = None
    gender: Gender | None = None
    min_photos: int = 0

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["gender"] = self.gender.value if self.gender else None
        return result

    @classmethod
    def from_dict(cls, value: dict[str, Any] | None) -> ParseFilters:
        value = value or {}
        gender_value = value.get("gender")
        return cls(
            premium=value.get("premium"),
            has_bio=value.get("has_bio"),
            gender=Gender(gender_value) if gender_value else None,
            min_photos=max(0, int(value.get("min_photos", 0))),
        )


@dataclass(frozen=True, slots=True)
class ParseOptions:
    target: str
    mode: ParseMode = ParseMode.HYBRID
    message_limit: int = 5_000
    days: int | None = None
    max_users: int = 10_000
    include_linked_discussion: bool = True
    filters: ParseFilters = field(default_factory=ParseFilters)

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "mode": self.mode.value,
            "message_limit": self.message_limit,
            "days": self.days,
            "max_users": self.max_users,
            "include_linked_discussion": self.include_linked_discussion,
            "filters": self.filters.to_dict(),
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> ParseOptions:
        return cls(
            target=str(value["target"]),
            mode=ParseMode(value.get("mode", ParseMode.HYBRID.value)),
            message_limit=int(value.get("message_limit", 5_000)),
            days=int(value["days"]) if value.get("days") is not None else None,
            max_users=int(value.get("max_users", 10_000)),
            include_linked_discussion=bool(value.get("include_linked_discussion", True)),
            filters=ParseFilters.from_dict(value.get("filters")),
        )


@dataclass(frozen=True, slots=True)
class PublicContact:
    kind: str
    value: str
    source: str
    evidence: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(slots=True)
class UserProfile:
    telegram_user_id: int
    username: str | None = None
    first_name: str = ""
    last_name: str = ""
    phone: str | None = None
    premium: bool = False
    photos_count: int = 0
    bio: str | None = None
    gender: Gender = Gender.UNKNOWN
    gender_confidence: float = 0.0
    gender_source: str = "not_inferred"
    is_bot: bool = False
    is_deleted: bool = False
    is_verified: bool = False
    is_scam: bool = False
    is_fake: bool = False
    lang_code: str | None = None

    @property
    def full_name(self) -> str:
        return " ".join(part for part in (self.first_name, self.last_name) if part).strip()

    @property
    def profile_url(self) -> str:
        if self.username:
            return f"https://t.me/{self.username}"
        return f"tg://user?id={self.telegram_user_id}"


@dataclass(slots=True)
class UserObservation:
    profile: UserProfile
    sources: set[str] = field(default_factory=set)
    message_count: int = 0
    first_message_at: str | None = None
    last_message_at: str | None = None
    contacts: list[PublicContact] = field(default_factory=list)

    def merge(self, other: UserObservation) -> None:
        self.sources.update(other.sources)
        self.message_count += other.message_count
        timestamps = [value for value in (self.first_message_at, other.first_message_at) if value]
        self.first_message_at = min(timestamps) if timestamps else None
        timestamps = [value for value in (self.last_message_at, other.last_message_at) if value]
        self.last_message_at = max(timestamps) if timestamps else None
        existing = {(contact.kind, contact.value, contact.source) for contact in self.contacts}
        for contact in other.contacts:
            key = (contact.kind, contact.value, contact.source)
            if key not in existing:
                self.contacts.append(contact)
                existing.add(key)


@dataclass(frozen=True, slots=True)
class VpnComplaintMatch:
    category: VpnComplaintCategory
    severity: VpnComplaintSeverity
    score: int
    confidence: float
    reasons: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VpnComplaint:
    owner_id: int
    source_id: int
    telegram_message_id: int
    sent_at: str
    text: str
    category: VpnComplaintCategory
    severity: VpnComplaintSeverity
    score: int
    confidence: float
    reasons: tuple[str, ...]
    author_id: int
    author_username: str | None
    author_name: str
    author_premium: bool
    message_url: str | None
    reply_to_message_id: int | None = None


def profile_matches(profile: UserProfile, filters: ParseFilters) -> bool:
    if filters.premium is not None and profile.premium is not filters.premium:
        return False
    if (
        filters.has_bio is not None
        and bool(profile.bio and profile.bio.strip()) is not filters.has_bio
    ):
        return False
    if filters.gender is not None and profile.gender is not filters.gender:
        return False
    return profile.photos_count >= filters.min_photos
