from __future__ import annotations

import re
from dataclasses import dataclass

from tg_parser_bot.models import Gender


@dataclass(frozen=True, slots=True)
class GenderEstimate:
    value: Gender
    confidence: float
    source: str


MALE_NAMES = {
    "александр",
    "алексей",
    "андрей",
    "антон",
    "артем",
    "артём",
    "вадим",
    "валерий",
    "василий",
    "виктор",
    "владимир",
    "владислав",
    "вячеслав",
    "геннадий",
    "георгий",
    "григорий",
    "даниил",
    "денис",
    "дмитрий",
    "евгений",
    "егор",
    "иван",
    "игорь",
    "илья",
    "кирилл",
    "константин",
    "леонид",
    "максим",
    "михаил",
    "никита",
    "николай",
    "олег",
    "павел",
    "петр",
    "пётр",
    "роман",
    "руслан",
    "сергей",
    "станислав",
    "степан",
    "тимур",
    "федор",
    "фёдор",
    "юрий",
    "ярослав",
}

FEMALE_NAMES = {
    "александра",
    "алина",
    "алла",
    "алёна",
    "анастасия",
    "анна",
    "валентина",
    "валерия",
    "вера",
    "виктория",
    "галина",
    "дарья",
    "диана",
    "евгения",
    "екатерина",
    "елена",
    "елизавета",
    "жанна",
    "инна",
    "ирина",
    "карина",
    "кристина",
    "ксения",
    "лариса",
    "лидия",
    "любовь",
    "людмила",
    "маргарита",
    "марина",
    "мария",
    "надежда",
    "наталья",
    "нина",
    "оксана",
    "ольга",
    "полина",
    "светлана",
    "софия",
    "софья",
    "таисия",
    "тамара",
    "татьяна",
    "юлия",
    "яна",
}


def _tokens(value: str) -> list[str]:
    return re.findall(r"[A-Za-zА-Яа-яЁё]+", value.casefold())


def estimate_gender(
    first_name: str, last_name: str = "", *, enabled: bool = True
) -> GenderEstimate:
    if not enabled:
        return GenderEstimate(Gender.UNKNOWN, 0.0, "disabled")

    tokens = _tokens(f"{first_name} {last_name}")
    if not tokens:
        return GenderEstimate(Gender.UNKNOWN, 0.0, "not_inferred")

    first = tokens[0]
    if first in MALE_NAMES:
        return GenderEstimate(Gender.MALE, 0.98, "name_dictionary")
    if first in FEMALE_NAMES:
        return GenderEstimate(Gender.FEMALE, 0.98, "name_dictionary")

    for token in tokens[1:]:
        if token.endswith(("ович", "евич", "ильич")):
            return GenderEstimate(Gender.MALE, 0.99, "patronymic")
        if token.endswith(("овна", "евна", "ична")):
            return GenderEstimate(Gender.FEMALE, 0.99, "patronymic")

    return GenderEstimate(Gender.UNKNOWN, 0.0, "not_inferred")
