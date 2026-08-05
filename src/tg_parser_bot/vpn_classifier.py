from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from tg_parser_bot.models import (
    VpnComplaintCategory,
    VpnComplaintMatch,
    VpnComplaintSeverity,
)


def _compile(*patterns: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(pattern, re.IGNORECASE) for pattern in patterns)


VPN_CONTEXT = _compile(
    r"(?<![a-zа-яё])vpn(?![a-zа-яё])",
    r"(?<![a-zа-яё])впн(?![a-zа-яё])",
    r"\b(?:wireguard|openvpn|outline|amnezia|shadowsocks|vless|vmess|xray|trojan)\b",
    r"\b(?:вайргард|амнезия|прокси|туннел\w*)\b",
)

RECOVERY = _compile(
    r"\b(?:все|всё|уже|теперь|наконец(?:-то)?)\s+"
    r"(?:нормально\s+)?(?:заработа|работа)\w*",
    r"\bпроблем\w*\s+нет\b",
    r"\b(?:уже|все|всё)\s+починил\w*\b",
    r"\b(?:works|working|fixed)\s+(?:now|fine|again)\b",
    r"\b(?:issue|problem)\s+(?:is\s+)?resolved\b",
)

CURRENT_PROBLEM_AFTER_RECOVERY = _compile(
    r"\bно\b.{0,100}\b(?:не\s+работ|медл|тормоз|отвал|ошибк|ужас|"
    r"скорост\w*.{0,30}низк)",
    r"\bbut\b.{0,100}\b(?:not\s+work|slow|disconnect|error|terrible)",
    r"\b(?:опять|снова)\s+не\s+работ",
)

FIRST_PERSON = _compile(
    r"\bу\s+меня\b",
    r"\bмне\b",
    r"\bя\s+(?:не\s+могу|оплатил|купил|пишу|жду)\b",
    r"\bмо[йяи]\b",
    r"\bi\s+(?:can['’]?t|cannot|paid|bought|have)\b",
    r"\bmy\s+(?:vpn|subscription|connection|payment|key)\b",
)

SUPPORT_ADVICE = _compile(
    r"\bесли\b.{0,100}\bне\s+(?:работа|подключа|открыва)",
    r"\bдля\s+тех,?\s+у\s+кого\b",
    r"\bif\b.{0,100}\b(?:not\s+working|can['’]?t\s+connect|won['’]?t\s+open)",
)

ADVICE_VERBS = _compile(
    r"\b(?:попробуй(?:те)?|обнови(?:те)?|перезапусти(?:те)?|установи(?:те)?|"
    r"выбери(?:те)?|скачай(?:те)?|смени(?:те)?)\b",
    r"\b(?:try|update|restart|install|choose)\b",
)

AGREEMENT = _compile(
    r"^\s*\+\s*(?:1)?\s*[.!?]*\s*$",
    r"\bу\s+меня\s+тоже\b",
    r"\bи\s+у\s+меня\b",
    r"^\s*тоже\s*[.!?]*\s*$",
    r"\bтоже\s+самое\b",
    r"\b(?:та|такая)\s+же\s+проблема\b",
    r"\bаналогично\b",
    r"\bподтверждаю\b",
    r"\bsame\s+(?:here|problem)\b",
)

SIGNALS: dict[
    VpnComplaintCategory,
    tuple[tuple[str, int, tuple[re.Pattern[str], ...]], ...],
] = {
    VpnComplaintCategory.CONNECTION: (
        (
            "not_working",
            4,
            _compile(
                r"\bне\s+(?:работа\w*|подключа\w*|соединя\w*|коннект\w*)",
                r"\bне\s+могу\s+(?:подключи|соедини|законнекти)\w*",
                r"\bне\s+(?:запуска|заработа)\w*",
                r"\b(?:перестал\w*|прекратил\w*)\s+"
                r"(?:работа|подключа|соединя|коннект)\w*",
                r"\bнет\s+(?:соединения|подключения|доступа|интернета)",
                r"\b(?:все|всё)\s+(?:сломал|сломалось|упало)\w*\b",
                r"\b(?:сломал|сдох)\w*\b",
                r"\b(?:вечн|бесконечн)\w*\s+(?:подключение|соединение)\b",
                r"\b(?:can['’]?t|cannot|cant|won['’]?t)\s+connect\b",
                r"\bnot\s+working\b",
                r"\b(?:stuck|hangs?)\s+(?:on|while)\s+connect\w*\b",
            ),
        ),
        (
            "outage",
            4,
            _compile(
                r"\b(?:лежит|умер|упал)\b",
                r"\b(?:service\s+)?down\b",
                r"\bчто\s+с\s+(?:vpn|впн|сервисом)\b",
                r"\bу\s+всех\s+так\b",
                r"\bу\s+кого(?:-нибудь)?\s+(?:сейчас\s+)?работает\b",
                r"\bсервер\w*\s+не\s+отвеча\w*",
                r"\bопять\s+проблем\w*\b",
            ),
        ),
    ),
    VpnComplaintCategory.SPEED: (
        (
            "slow",
            3,
            _compile(
                r"\bмедл\w*\b",
                r"\bтормоз\w*\b",
                r"\bлага\w*\b",
                r"\bеле\s+(?:грузи|работа|полз)\w*\b",
                r"\bполз[её]т\b",
                r"\bскорост\w*.{0,40}\b(?:упал\w*|низк\w*|нет)\b",
                r"\bскорост\w*.{0,30}\b(?:0(?:[.,]0+)?|[1-5](?:[.,]\d+)?)\s*"
                r"(?:кбит|мбит|kbps|mbps)\b",
                r"\bпинг\w*.{0,30}\b(?:высок\w*|больш\w*)\b",
                r"\b(?:slow|laggy|high\s+latency)\b",
            ),
        ),
    ),
    VpnComplaintCategory.STABILITY: (
        (
            "unstable",
            3,
            _compile(
                r"\bотвалива\w*\b",
                r"\b(?:обрыв|разрыв|вылета|падает)\w*\b",
                r"\bпостоянно.{0,40}\b(?:переподключ|отключ|рвет)\w*",
                r"\b(?:рвет|рв[её]т)\w*.{0,30}\b(?:соединение|подключение)\b",
                r"\bкажд\w*.{0,30}\b(?:отключа|вылета|обрыв)\w*",
                r"\bто\s+работа\w*,?\s+то\s+нет\b",
                r"\bработа\w*\s+через\s+раз\b",
                r"\b(?:disconnects?|disconnecting|unstable|keeps\s+dropping)\b",
            ),
        ),
    ),
    VpnComplaintCategory.ACCESS: (
        (
            "access_failure",
            3,
            _compile(
                r"\bне\s+(?:открыва\w*|грузи\w*|заходи\w*|пуска\w*)",
                r"\bне\s+могу\s+(?:зайти|открыть|загрузить|посмотреть|достучаться)\b",
                r"\bнедоступ\w*\b",
                r"\bзаблокир\w*\b",
                r"\bблокиру\w*\b",
                r"\b(?:тайм-?аут|timeout)\w*\b",
                r"\b(?:blocked|unavailable|won['’]?t\s+open|doesn['’]?t\s+load)\b",
                r"\b(?:can['’]?t|cannot)\s+(?:access|open|load|watch)\b",
            ),
        ),
    ),
    VpnComplaintCategory.PAYMENT: (
        (
            "payment_failure",
            4,
            _compile(
                r"\b(?:списал\w*|снял\w*).{0,40}\b(?:деньг|оплат)\w*",
                r"\bденьг\w*.{0,40}\b(?:списал|снял)\w*",
                r"\b(?:оплат|плат[её]ж)\w*.{0,40}\bне\s+"
                r"(?:проход|принима|получа)\w*",
                r"\bне\s+могу\s+оплатить\b",
                r"\bоплатил\w*.{0,60}\bне\s+(?:работа|активир|пришл)\w*",
                r"\bподписк\w*.{0,50}\bне\s+активир\w*",
                r"\bподписк\w*.{0,50}\b(?:нет|не\s+появил)\w*",
                r"\b(?:ключ|код)\w*.{0,40}\bне\s+приш[её]л\b",
                r"\b(?:charged|paid).{0,50}\b(?:not\s+working|not\s+activated)\b",
                r"\bpayment.{0,30}\b(?:failed|declined|not\s+going\s+through)\b",
                r"\b(?:деньги\s+на\s+ветер|за\s+что\s+я\s+плачу)\b",
            ),
        ),
        (
            "refund_or_fraud",
            5,
            _compile(
                r"\bверните\s+деньги\b",
                r"\b(?:возврат|обман|мошенник)\w*\b",
                r"\b(?:refund|scam|fraud)\b",
            ),
        ),
    ),
    VpnComplaintCategory.SUPPORT: (
        (
            "support_silence",
            4,
            _compile(
                r"\bподдержк\w*.{0,60}\b(?:молчит|не\s+отвечает|игнор)\w*",
                r"\b(?:техподдержк|техпод)\w*.{0,60}\b(?:молчит|игнор|не\s+отвечает)\w*",
                r"\bникто\s+не\s+отвечает\b",
                r"\bсаппорт\w*.{0,60}\b(?:молчит|игнор|не\s+отвечает)\w*",
                r"\bsupport.{0,50}\b(?:silent|ignores?|not\s+responding)\b",
            ),
        ),
    ),
    VpnComplaintCategory.SETUP: (
        (
            "technical_error",
            3,
            _compile(
                r"\bошибк\w*\b",
                r"\b(?:error|failed|failure)\b",
                r"\b(?:ключ|конфиг|код)\w*.{0,50}\bне\s+(?:работа|приходи|принима)\w*",
                r"\bключ\w*.{0,40}\b(?:протух|невалид|ист[её]к|заблокир)\w*",
                r"\bконфиг\w*.{0,40}\bне\s+(?:импортир|загружа)\w*",
                r"\b(?:приложение|клиент)\w*.{0,40}\bне\s+устанавлива\w*",
            ),
        ),
    ),
    VpnComplaintCategory.OTHER: (
        (
            "negative_sentiment",
            2,
            _compile(
                r"\b(?:ужас|кошмар|говн|отстой|разочар|бесит|бесполезн|худш)\w*\b",
                r"\bочень\s+плох\w*\b",
                r"\bплох\w*\s+работа\w*\b",
                r"\bстал\w*\s+(?:намного\s+)?хуже\b",
                r"\b(?:сколько\s+можно|надоело|исправьте|разберитесь|зря\s+(?:купил|оплатил))\b",
                r"\b(?:terrible|awful|useless|worst)\b",
                r"\bневозможно\s+пользовать\w*\b",
                r"(?:😡|🤬|👎)",
            ),
        ),
        (
            "same_problem",
            3,
            _compile(
                r"\bта\s+же\s+проблема\b",
                r"\bтакая\s+же\s+проблема\b",
                r"\bу\s+меня\s+тоже\s+не\s+работа\w*",
                r"\bsame\s+problem\b",
            ),
        ),
    ),
}


def normalize_vpn_text(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return re.sub(r"\s+", " ", value).strip()


def looks_like_vpn_context(text: str) -> bool:
    normalized = normalize_vpn_text(text)
    return _matches_any(VPN_CONTEXT, normalized)


def is_complaint_agreement(text: str) -> bool:
    normalized = normalize_vpn_text(text)
    return _matches_any(AGREEMENT, normalized)


def classify_vpn_complaint(
    text: str,
    *,
    vpn_context_assumed: bool,
    reply_is_complaint: bool = False,
) -> VpnComplaintMatch | None:
    normalized = normalize_vpn_text(text)
    if not normalized:
        return None

    explicit_context = _matches_any(VPN_CONTEXT, normalized)
    if not vpn_context_assumed and not explicit_context and not reply_is_complaint:
        return None

    if (
        _matches_any(SUPPORT_ADVICE, normalized)
        and _matches_any(ADVICE_VERBS, normalized)
        and not _matches_any(FIRST_PERSON, normalized)
    ):
        return None

    category_scores: dict[VpnComplaintCategory, int] = {}
    reasons: list[str] = []
    score = 0
    for category, groups in SIGNALS.items():
        for reason, weight, patterns in groups:
            if _matches_any(patterns, normalized):
                category_scores[category] = category_scores.get(category, 0) + weight
                score += weight
                reasons.append(reason)

    if reply_is_complaint and _matches_any(AGREEMENT, normalized):
        category_scores[VpnComplaintCategory.OTHER] = max(
            3, category_scores.get(VpnComplaintCategory.OTHER, 0)
        )
        score += 3
        reasons.append("reply_agreement")

    if _matches_any(RECOVERY, normalized) and not _matches_any(
        CURRENT_PROBLEM_AFTER_RECOVERY, normalized
    ):
        return None

    if explicit_context:
        score += 1
        reasons.append("explicit_vpn_context")
    if _matches_any(FIRST_PERSON, normalized):
        score += 1
        reasons.append("first_person")

    threshold = 2 if vpn_context_assumed else 3
    if not category_scores or score < threshold:
        return None

    priority = {
        VpnComplaintCategory.PAYMENT: 8,
        VpnComplaintCategory.CONNECTION: 7,
        VpnComplaintCategory.STABILITY: 6,
        VpnComplaintCategory.SPEED: 5,
        VpnComplaintCategory.ACCESS: 4,
        VpnComplaintCategory.SUPPORT: 3,
        VpnComplaintCategory.SETUP: 2,
        VpnComplaintCategory.OTHER: 1,
    }
    category = max(
        category_scores,
        key=lambda item: (category_scores[item], priority[item]),
    )
    unique_reasons = tuple(dict.fromkeys(reasons))
    score = min(score, 10)
    severity = _severity(category, score, normalized, unique_reasons)
    confidence = round(min(0.98, 0.5 + score * 0.06), 2)
    return VpnComplaintMatch(category, severity, score, confidence, unique_reasons)


def _severity(
    category: VpnComplaintCategory,
    score: int,
    text: str,
    reasons: tuple[str, ...],
) -> VpnComplaintSeverity:
    if "refund_or_fraud" in reasons or re.search(r"\b(?:утечк|украл|data\s+leak)\w*\b", text):
        return VpnComplaintSeverity.CRITICAL
    complete_outage = category is VpnComplaintCategory.CONNECTION and re.search(
        r"\b(?:вообще|совсем|никак)\b", text
    )
    if (
        category in {VpnComplaintCategory.PAYMENT, VpnComplaintCategory.SUPPORT}
        or score >= 7
        or complete_outage
    ):
        return VpnComplaintSeverity.HIGH
    if score >= 3:
        return VpnComplaintSeverity.MEDIUM
    return VpnComplaintSeverity.LOW


def _matches_any(patterns: Iterable[re.Pattern[str]], text: str) -> bool:
    return any(pattern.search(text) for pattern in patterns)
