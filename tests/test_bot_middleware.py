from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from aiogram.enums import ChatType
from aiogram.types import TelegramObject

from tg_parser_bot.bot import OwnerOnlyMiddleware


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
