from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
from pathlib import Path

from openpyxl import load_workbook

from tg_parser_bot.database import Database
from tg_parser_bot.exporter import Exporter
from tg_parser_bot.models import (
    Gender,
    JobStatus,
    ParseFilters,
    ParseOptions,
    PublicContact,
    UserObservation,
    UserProfile,
    VpnComplaint,
    VpnComplaintCategory,
    VpnComplaintSeverity,
)
from tg_parser_bot.report_periods import ReportPeriod


def _observation(user_id: int, *, premium: bool, photos: int) -> UserObservation:
    return UserObservation(
        profile=UserProfile(
            telegram_user_id=user_id,
            username=f"user{user_id}",
            first_name="\t=Formula" if user_id == 1 else "Bob",
            premium=premium,
            photos_count=photos,
            bio="Пишите owner@example.com" if user_id == 1 else None,
            gender=Gender.UNKNOWN,
        ),
        sources={"participant", "message_author"},
        message_count=3,
        contacts=[PublicContact("email", "owner@example.com", "profile_bio", "visible evidence")],
    )


def test_database_is_idempotent_and_marks_interrupted(database: Database) -> None:
    options = ParseOptions(target="@example")
    job_id = database.create_job(42, options)
    database.start_job(job_id)
    observation = _observation(1, premium=True, photos=2)

    database.upsert_observation(job_id, observation)
    database.upsert_observation(job_id, observation)

    assert len(database.list_job_results(job_id)) == 1
    assert database.mark_running_interrupted() == 1
    assert database.get_job(job_id)["status"] == JobStatus.INTERRUPTED.value  # type: ignore[index]


def test_filters_and_encrypted_session_metadata(database: Database) -> None:
    filters = ParseFilters(premium=True, has_bio=False, min_photos=2)
    database.set_filters(42, filters)
    database.save_session(42, "encrypted", "+79990000000")

    assert database.get_filters(42) == filters
    assert database.load_session(42)["encrypted_session"] == "encrypted"  # type: ignore[index]
    database.healthcheck()


def test_failed_job_with_partial_rows_is_exportable(database: Database) -> None:
    job_id = database.create_job(42, ParseOptions(target="@example"))
    database.upsert_observation(job_id, _observation(1, premium=True, photos=2))
    database.finish_job(job_id, JobStatus.FAILED, "network error")

    latest = database.latest_exportable_job(42)

    assert latest is not None
    assert latest["id"] == job_id


def test_csv_and_xlsx_export_apply_job_filters(database: Database, tmp_path: Path) -> None:
    options = ParseOptions(
        target="@example",
        filters=ParseFilters(premium=True, min_photos=1),
    )
    job_id = database.create_job(42, options)
    database.upsert_observation(job_id, _observation(1, premium=True, photos=2))
    database.upsert_observation(job_id, _observation(2, premium=False, photos=5))
    exporter = Exporter(database, tmp_path / "exports")

    csv_result = exporter.export(job_id, "csv")
    xlsx_result = exporter.export(job_id, "xlsx")

    assert csv_result.rows == 1
    assert xlsx_result.rows == 1
    with csv_result.path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter=";"))
    assert len(rows) == 1
    assert rows[0]["Имя"].startswith("'")
    assert rows[0]["Premium"] == "yes"

    workbook = load_workbook(xlsx_result.path)
    sheet = workbook["Telegram contacts"]
    assert sheet.max_row == 2
    assert sheet.freeze_panes == "A2"


def test_vpn_complaints_are_deduplicated_filtered_and_exported_to_txt(
    database: Database,
    tmp_path: Path,
) -> None:
    now = datetime.now(UTC)
    source, created = database.upsert_vpn_source(
        owner_id=42,
        peer_id=-100123,
        target="@vpn_support",
        title="VPN Support",
        username="vpn_support",
        source_kind="vpn",
        discovered_by="manual",
        backfill_cutoff_at=(now - timedelta(days=365)).isoformat(),
    )
    complaint = VpnComplaint(
        owner_id=42,
        source_id=int(source["id"]),
        telegram_message_id=100,
        sent_at=(now - timedelta(days=2)).isoformat(),
        text="У меня не работает VPN\x00",
        category=VpnComplaintCategory.CONNECTION,
        severity=VpnComplaintSeverity.HIGH,
        score=7,
        confidence=0.92,
        reasons=("not_working", "explicit_vpn_context"),
        author_id=7,
        author_username="complainer",
        author_name="Анна",
        author_premium=True,
        message_url="https://t.me/vpn_support/100",
    )

    assert created
    assert database.insert_vpn_complaint(complaint)
    assert not database.insert_vpn_complaint(complaint)

    exporter = Exporter(database, tmp_path / "exports", timezone_name="Europe/Moscow")
    period = ReportPeriod("7d", "последние 7 дней", now - timedelta(days=7), now)
    result = exporter.export_vpn_complaints(42, period)

    assert result.rows == 1
    assert len(result.paths) == 1
    text = result.paths[0].read_text(encoding="utf-8-sig")
    assert "VPN COMPLAINTS" in text
    assert "Анна (@complainer), Telegram ID 7, Premium" in text
    assert "https://t.me/vpn_support/100" in text
    assert "not_working" in text
    assert "\x00" not in text

    empty_period = ReportPeriod(
        "24h",
        "последние 24 часа",
        now - timedelta(hours=24),
        now,
    )
    assert exporter.export_vpn_complaints(42, empty_period).rows == 0
