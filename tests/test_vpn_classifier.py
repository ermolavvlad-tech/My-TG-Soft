from __future__ import annotations

import pytest

from tg_parser_bot.models import VpnComplaintCategory, VpnComplaintSeverity
from tg_parser_bot.vpn_classifier import classify_vpn_complaint


@pytest.mark.parametrize(
    ("text", "assumed", "category"),
    [
        ("VPN вообще не работает", False, VpnComplaintCategory.CONNECTION),
        ("Не подключается уже час", True, VpnComplaintCategory.CONNECTION),
        ("Скорость упала, всё тормозит", True, VpnComplaintCategory.SPEED),
        ("Постоянно отваливается", True, VpnComplaintCategory.STABILITY),
        ("Оплатил, но подписка не активировалась", True, VpnComplaintCategory.PAYMENT),
        ("Поддержка не отвечает три дня", True, VpnComplaintCategory.SUPPORT),
        ("WireGuard error 619", False, VpnComplaintCategory.SETUP),
        ("После обновления так и не заработало", True, VpnComplaintCategory.CONNECTION),
        ("Оплата не проходит, не могу продлить", True, VpnComplaintCategory.PAYMENT),
        ("Деньги списали, а подписки нет", True, VpnComplaintCategory.PAYMENT),
        ("Не могу зайти на YouTube", True, VpnComplaintCategory.ACCESS),
        ("То работает, то нет", True, VpnComplaintCategory.STABILITY),
        ("VPN стал намного хуже", False, VpnComplaintCategory.OTHER),
    ],
)
def test_classifier_detects_explainable_complaints(
    text: str,
    assumed: bool,
    category: VpnComplaintCategory,
) -> None:
    result = classify_vpn_complaint(text, vpn_context_assumed=assumed)

    assert result is not None
    assert result.category is category
    assert result.reasons
    assert result.confidence >= 0.6


@pytest.mark.parametrize(
    "text",
    [
        "Всё уже работает, спасибо",
        "Если не работает, попробуйте обновить приложение",
        "Обычное сообщение без жалобы",
    ],
)
def test_classifier_rejects_recovery_advice_and_neutral_text(text: str) -> None:
    assert classify_vpn_complaint(text, vpn_context_assumed=True) is None


def test_general_chat_requires_explicit_vpn_context() -> None:
    assert classify_vpn_complaint("У меня не работает", vpn_context_assumed=False) is None
    assert classify_vpn_complaint("У меня VPN не работает", vpn_context_assumed=False) is not None


def test_reply_agreement_needs_complaint_context() -> None:
    assert classify_vpn_complaint("У меня тоже", vpn_context_assumed=True) is None
    result = classify_vpn_complaint(
        "У меня тоже",
        vpn_context_assumed=True,
        reply_is_complaint=True,
    )
    assert result is not None
    assert result.severity is VpnComplaintSeverity.MEDIUM
    assert "reply_agreement" in result.reasons


@pytest.mark.parametrize("text", ["+", "тоже", "И у меня", "Такая же проблема"])
def test_reply_agreement_in_general_chat_inherits_parent_context(text: str) -> None:
    assert classify_vpn_complaint(text, vpn_context_assumed=False) is None

    result = classify_vpn_complaint(
        text,
        vpn_context_assumed=False,
        reply_is_complaint=True,
    )

    assert result is not None
    assert result.category is VpnComplaintCategory.OTHER
    assert "reply_agreement" in result.reasons
