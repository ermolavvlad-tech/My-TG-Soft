from __future__ import annotations

from tg_parser_bot.contacts import extract_public_contacts
from tg_parser_bot.gender import estimate_gender
from tg_parser_bot.models import Gender


def test_gender_dictionary_is_explicit_and_conservative() -> None:
    assert estimate_gender("Александр").value is Gender.MALE
    assert estimate_gender("Анастасия").value is Gender.FEMALE
    assert estimate_gender("Crypto Boss").value is Gender.UNKNOWN
    assert estimate_gender("Анна", enabled=False).value is Gender.UNKNOWN


def test_gender_patronymic_fallback() -> None:
    male = estimate_gender("Саша Петрович")
    female = estimate_gender("Саша Петровна")

    assert male.value is Gender.MALE
    assert male.confidence == 0.99
    assert female.value is Gender.FEMALE


def test_extract_contacts_from_public_bio() -> None:
    contacts = extract_public_contacts(
        "Реклама: hello@example.com, +7 (999) 123-45-67",
        source="profile_bio",
    )

    assert {(item.kind, item.value) for item in contacts} == {
        ("email", "hello@example.com"),
        ("phone", "+79991234567"),
    }
    assert all(item.evidence for item in contacts)


def test_message_contact_requires_business_context() -> None:
    assert not extract_public_contacts(
        "У кого-то есть test@example.com",
        source="message:1:1",
        require_business_intent=True,
    )
    contacts = extract_public_contacts(
        "По рекламе пишите test@example.com",
        source="message:1:2",
        require_business_intent=True,
    )
    assert [item.value for item in contacts] == ["test@example.com"]


def test_message_business_context_must_be_close_to_contact() -> None:
    text = "По вопросам рекламы пишите в личку. " + ("обычный текст " * 30)
    text += "Случайно упомянут someone@example.com в конце сообщения."

    assert not extract_public_contacts(
        text,
        source="message:1:3",
        require_business_intent=True,
    )
