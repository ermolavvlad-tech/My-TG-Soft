from __future__ import annotations

from tg_parser_bot.models import (
    Gender,
    ParseFilters,
    ParseMode,
    ParseOptions,
    UserProfile,
    profile_matches,
)


def test_parse_options_round_trip() -> None:
    options = ParseOptions(
        target="@group",
        mode=ParseMode.MESSAGES,
        message_limit=12_345,
        days=30,
        filters=ParseFilters(premium=True, gender=Gender.FEMALE, min_photos=2),
    )

    assert ParseOptions.from_dict(options.to_dict()) == options


def test_profile_filters() -> None:
    profile = UserProfile(
        telegram_user_id=1,
        premium=True,
        photos_count=3,
        bio="bio",
        gender=Gender.FEMALE,
    )

    assert profile_matches(
        profile,
        ParseFilters(premium=True, has_bio=True, gender=Gender.FEMALE, min_photos=2),
    )
    assert not profile_matches(profile, ParseFilters(premium=False))
    assert not profile_matches(profile, ParseFilters(min_photos=4))
