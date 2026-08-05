from __future__ import annotations

import contextlib
import csv
import json
import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from tg_parser_bot.database import Database
from tg_parser_bot.models import Gender, ParseFilters
from tg_parser_bot.report_periods import ReportPeriod

ExportFormat = Literal["csv", "xlsx"]

CATEGORY_LABELS = {
    "connection": "подключение",
    "speed": "скорость",
    "stability": "стабильность",
    "access": "доступ/блокировка",
    "payment": "оплата/возврат",
    "support": "поддержка",
    "setup": "настройка/ошибка",
    "other": "другое недовольство",
}

SEVERITY_LABELS = {
    "low": "низкая",
    "medium": "средняя",
    "high": "высокая",
    "critical": "критическая",
}


@dataclass(frozen=True, slots=True)
class ExportResult:
    path: Path
    rows: int


@dataclass(frozen=True, slots=True)
class TextExportResult:
    paths: tuple[Path, ...]
    rows: int


HEADERS: tuple[tuple[str, str], ...] = (
    ("telegram_user_id", "Telegram ID"),
    ("username", "Username"),
    ("profile_url", "Ссылка"),
    ("full_name", "Имя"),
    ("phone", "Телефон Telegram"),
    ("premium", "Premium"),
    ("photos_count", "Фото"),
    ("bio", "Описание"),
    ("gender", "Пол"),
    ("gender_confidence", "Уверенность пола"),
    ("gender_source", "Источник пола"),
    ("message_count", "Сообщений"),
    ("first_message_at", "Первое сообщение"),
    ("last_message_at", "Последнее сообщение"),
    ("sources", "Источники"),
    ("emails", "Public emails"),
    ("public_phones", "Public phones"),
    ("contact_evidence", "Доказательства контактов"),
    ("is_bot", "Бот"),
    ("is_deleted", "Удалён"),
    ("is_verified", "Верифицирован"),
    ("is_scam", "Scam"),
    ("is_fake", "Fake"),
    ("lang_code", "Язык"),
)


def _matches(row: dict[str, Any], filters: ParseFilters) -> bool:
    if filters.premium is not None and bool(row["premium"]) is not filters.premium:
        return False
    if (
        filters.has_bio is not None
        and bool(str(row.get("bio") or "").strip()) is not filters.has_bio
    ):
        return False
    if filters.gender is not None and Gender(row["gender"]) is not filters.gender:
        return False
    return int(row["photos_count"]) >= filters.min_photos


def _safe_spreadsheet_value(value: Any) -> Any:
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return f"'{value}"
    return value


def _flatten(row: dict[str, Any]) -> dict[str, Any]:
    contacts = row.get("contacts") or []
    emails = sorted({str(item["value"]) for item in contacts if item.get("kind") == "email"})
    phones = sorted(
        {str(item["value"]) for item in contacts if item.get("kind") in {"phone", "telegram_phone"}}
    )
    result = dict(row)
    result["premium"] = "yes" if row["premium"] else "no"
    result["is_bot"] = "yes" if row["is_bot"] else "no"
    result["is_deleted"] = "yes" if row["is_deleted"] else "no"
    result["is_verified"] = "yes" if row["is_verified"] else "no"
    result["is_scam"] = "yes" if row["is_scam"] else "no"
    result["is_fake"] = "yes" if row["is_fake"] else "no"
    result["sources"] = ", ".join(row.get("sources") or [])
    result["emails"] = ", ".join(emails)
    result["public_phones"] = ", ".join(phones)
    result["contact_evidence"] = json.dumps(contacts, ensure_ascii=False)
    result["gender_confidence"] = round(float(row["gender_confidence"]), 2)
    return {key: _safe_spreadsheet_value(result.get(key, "")) for key, _ in HEADERS}


class Exporter:
    def __init__(
        self,
        database: Database,
        export_dir: str | Path,
        *,
        timezone_name: str = "Europe/Moscow",
        max_txt_bytes: int = 45_000_000,
    ) -> None:
        self.database = database
        self.export_dir = Path(export_dir)
        self.export_dir.mkdir(parents=True, exist_ok=True)
        self.timezone = ZoneInfo(timezone_name)
        self.max_txt_bytes = max(100_000, max_txt_bytes)

    def export(self, job_id: str, file_format: ExportFormat) -> ExportResult:
        job = self.database.get_job(job_id)
        if not job:
            raise KeyError(job_id)
        filters = ParseFilters.from_dict(job["options"].get("filters"))
        rows = [
            _flatten(row)
            for row in self.database.list_job_results(job_id)
            if _matches(row, filters)
        ]
        path = self.export_dir / f"telegram_contacts_{job_id}.{file_format}"
        temporary = path.with_name(f".{path.stem}.{uuid.uuid4().hex}.tmp{path.suffix}")
        try:
            if file_format == "csv":
                self._write_csv(temporary, rows)
            elif file_format == "xlsx":
                self._write_xlsx(temporary, rows)
            else:
                raise ValueError(f"Unsupported export format: {file_format}")
            temporary.replace(path)
        finally:
            with contextlib.suppress(FileNotFoundError):
                temporary.unlink()
        return ExportResult(path, len(rows))

    def export_vpn_complaints(
        self,
        owner_id: int,
        period: ReportPeriod,
    ) -> TextExportResult:
        rows = self.database.list_vpn_complaints(
            owner_id,
            start_at=period.start_at.astimezone(UTC).isoformat() if period.start_at else None,
            end_at=period.end_at.astimezone(UTC).isoformat(),
        )
        coverage = self.database.vpn_monitor_summary(owner_id)
        blocks = [self._vpn_complaint_block(index, row) for index, row in enumerate(rows, 1)]
        chunks: list[list[str]] = [[]]
        chunk_bytes = 0
        payload_limit = self.max_txt_bytes - 8_000
        for block in blocks:
            block_bytes = len(block.encode("utf-8"))
            if chunks[-1] and chunk_bytes + block_bytes > payload_limit:
                chunks.append([])
                chunk_bytes = 0
            chunks[-1].append(block)
            chunk_bytes += block_bytes

        generated_at = datetime.now(UTC)
        stamp = generated_at.strftime("%Y%m%d_%H%M%S")
        nonce = uuid.uuid4().hex[:8]
        safe_key = re.sub(r"[^a-z0-9_-]+", "_", period.key.lower()).strip("_") or "period"
        paths: list[Path] = []
        temporary_paths: list[Path] = []
        try:
            for index, chunk in enumerate(chunks, 1):
                suffix = f"_part_{index:03d}" if len(chunks) > 1 else ""
                path = self.export_dir / f"vpn_complaints_{safe_key}_{stamp}_{nonce}{suffix}.txt"
                temporary = path.with_name(f".{path.stem}.{uuid.uuid4().hex}.tmp.txt")
                temporary_paths.append(temporary)
                header = self._vpn_report_header(
                    period,
                    total_rows=len(rows),
                    generated_at=generated_at,
                    part=index,
                    parts=len(chunks),
                    coverage=coverage,
                )
                with temporary.open("w", encoding="utf-8-sig", newline="\n") as handle:
                    handle.write(header)
                    handle.writelines(chunk)
                temporary.replace(path)
                paths.append(path)
            return TextExportResult(tuple(paths), len(rows))
        except Exception:
            for path in paths:
                with contextlib.suppress(FileNotFoundError):
                    path.unlink()
            raise
        finally:
            for temporary in temporary_paths:
                with contextlib.suppress(FileNotFoundError):
                    temporary.unlink()

    def _vpn_report_header(
        self,
        period: ReportPeriod,
        *,
        total_rows: int,
        generated_at: datetime,
        part: int,
        parts: int,
        coverage: dict[str, Any],
    ) -> str:
        start = (
            period.start_at.astimezone(self.timezone).strftime("%d.%m.%Y %H:%M:%S %Z")
            if period.start_at
            else "начало сбора"
        )
        end = period.end_at.astimezone(self.timezone).strftime("%d.%m.%Y %H:%M:%S %Z")
        part_line = f"Часть: {part}/{parts}\n" if parts > 1 else ""
        return (
            "VPN COMPLAINTS / НЕДОВОЛЬНЫЕ СООБЩЕНИЯ\n"
            f"Период: {period.label}\n"
            f"Границы: {start} — {end}\n"
            f"Сформировано: "
            f"{generated_at.astimezone(self.timezone):%d.%m.%Y %H:%M:%S %Z}\n"
            f"Всего сообщений: {total_rows}\n"
            f"Покрытие: {int(coverage.get('active_sources') or 0)} активных источников; "
            f"история дособрана для "
            f"{int(coverage.get('backfill_complete_sources') or 0)}/"
            f"{int(coverage.get('active_sources') or 0)}.\n"
            f"{part_line}"
            "Включены только жалобы из зарегистрированных доступных источников.\n"
            + "=" * 88
            + "\n\n"
        )

    def _vpn_complaint_block(self, index: int, row: dict[str, Any]) -> str:
        sent_at = datetime.fromisoformat(str(row["sent_at"]))
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=UTC)
        username = row.get("author_username")
        author = _safe_txt(str(row.get("author_name") or row["author_id"]))
        if username:
            author += f" (@{_safe_txt(str(username))})"
        author += f", Telegram ID {row['author_id']}"
        if row.get("author_premium"):
            author += ", Premium"
        source = _safe_txt(str(row.get("source_title") or row["source_peer_id"]))
        source_username = row.get("source_username")
        if source_username:
            source += f" (@{_safe_txt(str(source_username))})"
        url = _safe_txt(str(row.get("message_url") or "нет публичной ссылки"))
        reasons = ", ".join(_safe_txt(str(item)) for item in row.get("reasons") or ())
        text = _safe_txt(str(row.get("text") or ""))
        category = CATEGORY_LABELS.get(str(row["category"]), str(row["category"]))
        severity = SEVERITY_LABELS.get(str(row["severity"]), str(row["severity"]))
        return (
            f"#{index} | {sent_at.astimezone(self.timezone):%d.%m.%Y %H:%M:%S %Z}\n"
            f"Источник: {source}\n"
            f"Автор: {author}\n"
            f"Категория: {category} | важность: {severity} | "
            f"балл: {row['score']} | уверенность: {row['confidence']}\n"
            f"Сигналы: {reasons}\n"
            f"Ссылка: {url}\n"
            "Текст:\n"
            f"{text}\n\n" + "-" * 88 + "\n\n"
        )

    @staticmethod
    def _write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
        with path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=[key for key, _ in HEADERS],
                delimiter=";",
                extrasaction="ignore",
            )
            writer.writerow({key: title for key, title in HEADERS})
            writer.writerows(rows)

    @staticmethod
    def _write_xlsx(path: Path, rows: list[dict[str, Any]]) -> None:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Telegram contacts"
        sheet.append([title for _, title in HEADERS])
        for row in rows:
            sheet.append([row.get(key, "") for key, _ in HEADERS])

        header_fill = PatternFill("solid", fgColor="2AABEE")
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = header_fill
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for index, (key, title) in enumerate(HEADERS, start=1):
            values = [str(row.get(key, "")) for row in rows[:200]]
            width = min(60, max([len(title), *(len(value) for value in values)]) + 2)
            sheet.column_dimensions[get_column_letter(index)].width = width
        workbook.save(path)


def _safe_txt(value: str) -> str:
    return "".join(
        character
        for character in value.replace("\r\n", "\n").replace("\r", "\n")
        if character in {"\n", "\t"} or ord(character) >= 32
    )
