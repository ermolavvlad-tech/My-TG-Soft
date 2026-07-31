from __future__ import annotations

import re

from tg_parser_bot.models import PublicContact

EMAIL_RE = re.compile(r"(?<![\w.+-])([\w.+-]{1,64}@[\w-]+(?:\.[\w-]+)+)(?![\w.-])", re.I)
PHONE_RE = re.compile(r"(?<!\w)(\+?\d[\d\s().-]{8,}\d)(?!\w)")
BUSINESS_INTENT_RE = re.compile(
    r"(?:связ|контакт|пишит|почт|реклам|сотруднич|заказ|business|contact|collab|work|email|e-mail|dm)",
    re.I,
)


def _snippet(text: str, start: int, end: int, radius: int = 70) -> str:
    compact = " ".join(text.split())
    if len(compact) <= radius * 2:
        return compact
    original_prefix = len(" ".join(text[:start].split()))
    left = max(0, original_prefix - radius)
    right = min(len(compact), original_prefix + (end - start) + radius)
    return compact[left:right]


def _normalize_phone(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw)
    if not 10 <= len(digits) <= 15:
        return None
    return f"+{digits}" if raw.lstrip().startswith("+") else digits


def _has_business_intent_near(text: str, start: int, end: int, radius: int = 140) -> bool:
    window = text[max(0, start - radius) : min(len(text), end + radius)]
    return BUSINESS_INTENT_RE.search(window) is not None


def extract_public_contacts(
    text: str | None,
    *,
    source: str,
    require_business_intent: bool = False,
) -> list[PublicContact]:
    if not text or (require_business_intent and not BUSINESS_INTENT_RE.search(text)):
        return []

    contacts: list[PublicContact] = []
    seen: set[tuple[str, str]] = set()
    for match in EMAIL_RE.finditer(text):
        if require_business_intent and not _has_business_intent_near(text, *match.span()):
            continue
        value = match.group(1).casefold().rstrip(".")
        key = ("email", value)
        if key not in seen:
            contacts.append(PublicContact("email", value, source, _snippet(text, *match.span())))
            seen.add(key)

    for match in PHONE_RE.finditer(text):
        if require_business_intent and not _has_business_intent_near(text, *match.span()):
            continue
        value = _normalize_phone(match.group(1))
        if value is None:
            continue
        key = ("phone", value)
        if key not in seen:
            contacts.append(PublicContact("phone", value, source, _snippet(text, *match.span())))
            seen.add(key)
    return contacts
