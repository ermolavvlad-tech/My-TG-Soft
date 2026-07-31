from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.enums import ChatType
from aiogram.types import TelegramObject

from tg_parser_bot.bot import OwnerOnlyMiddleware, normalize_target


@pytest.mark.asyncio
async def test_owner_private_chat_is_allowed() -> None:
    middleware = OwnerOnlyMiddleware(42)
    called = False

    async def handler(_: TelegramObject, __: dict[str, Any]) -> str:
        nonlocal called
        called = True
        return "ok"

    result = await middleware(
        handler,
        TelegramObject(),
        {
            "event_from_user": SimpleNamespace(id=42),
            "event_chat": SimpleNamespace(type=ChatType.PRIVATE),
        },
    )

    assert result == "ok"
    assert called


@pytest.mark.asyncio
async def test_owner_group_chat_is_rejected() -> None:
    middleware = OwnerOnlyMiddleware(42)
    called = False

    async def handler(_: TelegramObject, __: dict[str, Any]) -> str:
        nonlocal called
        called = True
        return "ok"

    result = await middleware(
        handler,
        TelegramObject(),
        {
            "event_from_user": SimpleNamespace(id=42),
            "event_chat": SimpleNamespace(type=ChatType.GROUP),
        },
    )

    assert result is None
    assert not called


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("@example_chat", "@example_chat"),
        ("example_chat", "@example_chat"),
        ("https://t.me/example_chat/123?single", "@example_chat"),
        ("t.me/s/example_chat/123", "@example_chat"),
        ("https://t.me/c/1234567890/42", "-1001234567890"),
        ("-1001234567890", "-1001234567890"),
        ("https://t.me/+inviteHash", "https://t.me/+inviteHash"),
    ],
)
def test_normalize_target(raw: str, expected: str) -> None:
    assert normalize_target(raw) == expected


@pytest.mark.parametrize(
    "raw",
    ["", "https://example.com/chat", "@bad name", "https://t.me/", "t.me/joinchat"],
)
def test_normalize_target_rejects_invalid_values(raw: str) -> None:
    with pytest.raises(ValueError):
        normalize_target(raw)
