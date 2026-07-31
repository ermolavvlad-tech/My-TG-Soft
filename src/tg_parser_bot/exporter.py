from __future__ import annotations

import contextlib
import csv
import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from tg_parser_bot.database import Database
from tg_parser_bot.models import Gender, ParseFilters

ExportFormat = Literal["csv", "xlsx"]


@dataclass(frozen=True, slots=True)
class ExportResult:
    path: Path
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
    def __init__(self, database: Database, export_dir: str | Path) -> None:
        self.database = database
        self.export_dir = Path(export_dir)
        self.export_dir.mkdir(parents=True, exist_ok=True)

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
