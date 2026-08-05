from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from tg_parser_bot.models import (
    JobStatus,
    ParseFilters,
    ParseOptions,
    UserObservation,
    VpnComplaint,
    utc_now,
)


class Database:
    """Small synchronous repository protected by a process-local re-entrant lock."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA journal_mode = WAL")
        self._connection.execute("PRAGMA synchronous = NORMAL")

    def initialize(self) -> None:
        with self._lock, self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS schema_version (
                    version INTEGER NOT NULL
                );

                INSERT INTO schema_version(version)
                SELECT 1 WHERE NOT EXISTS (SELECT 1 FROM schema_version);

                CREATE TABLE IF NOT EXISTS telegram_sessions (
                    owner_id INTEGER PRIMARY KEY,
                    encrypted_session TEXT NOT NULL,
                    phone TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS user_preferences (
                    owner_id INTEGER PRIMARY KEY,
                    filters_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    owner_id INTEGER NOT NULL,
                    target_input TEXT NOT NULL,
                    target_title TEXT,
                    target_id TEXT,
                    status TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    progress_stage TEXT NOT NULL DEFAULT 'queued',
                    discovered INTEGER NOT NULL DEFAULT 0,
                    processed INTEGER NOT NULL DEFAULT 0,
                    matched INTEGER NOT NULL DEFAULT 0,
                    error TEXT,
                    created_at TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_jobs_owner_created
                    ON jobs(owner_id, created_at DESC);

                CREATE TABLE IF NOT EXISTS profiles (
                    telegram_user_id INTEGER PRIMARY KEY,
                    username TEXT,
                    first_name TEXT NOT NULL DEFAULT '',
                    last_name TEXT NOT NULL DEFAULT '',
                    phone TEXT,
                    premium INTEGER NOT NULL DEFAULT 0,
                    photos_count INTEGER NOT NULL DEFAULT 0,
                    bio TEXT,
                    gender TEXT NOT NULL DEFAULT 'unknown',
                    gender_confidence REAL NOT NULL DEFAULT 0,
                    gender_source TEXT NOT NULL DEFAULT 'not_inferred',
                    is_bot INTEGER NOT NULL DEFAULT 0,
                    is_deleted INTEGER NOT NULL DEFAULT 0,
                    is_verified INTEGER NOT NULL DEFAULT 0,
                    is_scam INTEGER NOT NULL DEFAULT 0,
                    is_fake INTEGER NOT NULL DEFAULT 0,
                    lang_code TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS job_users (
                    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                    telegram_user_id INTEGER NOT NULL REFERENCES profiles(telegram_user_id),
                    sources_json TEXT NOT NULL,
                    message_count INTEGER NOT NULL DEFAULT 0,
                    first_message_at TEXT,
                    last_message_at TEXT,
                    contacts_json TEXT NOT NULL DEFAULT '[]',
                    PRIMARY KEY (job_id, telegram_user_id)
                );

                CREATE INDEX IF NOT EXISTS idx_job_users_job ON job_users(job_id);

                CREATE TABLE IF NOT EXISTS vpn_monitor_sources (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id INTEGER NOT NULL,
                    peer_id INTEGER NOT NULL,
                    target TEXT NOT NULL,
                    title TEXT NOT NULL,
                    username TEXT,
                    source_kind TEXT NOT NULL DEFAULT 'vpn',
                    discovered_by TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    last_message_id INTEGER NOT NULL DEFAULT 0,
                    backfill_before_id INTEGER,
                    backfill_cutoff_at TEXT,
                    backfill_complete INTEGER NOT NULL DEFAULT 0,
                    messages_scanned INTEGER NOT NULL DEFAULT 0,
                    complaints_found INTEGER NOT NULL DEFAULT 0,
                    last_scanned_at TEXT,
                    last_success_at TEXT,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(owner_id, peer_id)
                );

                CREATE INDEX IF NOT EXISTS idx_vpn_sources_owner_active
                    ON vpn_monitor_sources(owner_id, active, title);

                CREATE TABLE IF NOT EXISTS vpn_complaints (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id INTEGER NOT NULL,
                    source_id INTEGER NOT NULL
                        REFERENCES vpn_monitor_sources(id) ON DELETE CASCADE,
                    telegram_message_id INTEGER NOT NULL,
                    sent_at TEXT NOT NULL,
                    text TEXT NOT NULL,
                    category TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    confidence REAL NOT NULL,
                    reasons_json TEXT NOT NULL,
                    author_id INTEGER NOT NULL,
                    author_username TEXT,
                    author_name TEXT NOT NULL,
                    author_premium INTEGER NOT NULL DEFAULT 0,
                    message_url TEXT,
                    reply_to_message_id INTEGER,
                    collected_at TEXT NOT NULL,
                    UNIQUE(source_id, telegram_message_id)
                );

                CREATE INDEX IF NOT EXISTS idx_vpn_complaints_owner_sent
                    ON vpn_complaints(owner_id, sent_at DESC);

                CREATE INDEX IF NOT EXISTS idx_vpn_complaints_source_sent
                    ON vpn_complaints(source_id, sent_at DESC);

                UPDATE schema_version SET version = 2 WHERE version < 2;
                """
            )

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def healthcheck(self) -> None:
        with self._lock:
            row = self._connection.execute("PRAGMA quick_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                raise RuntimeError(f"SQLite quick_check failed: {row[0] if row else 'no result'}")
            self._connection.execute("SELECT 1").fetchone()

    def save_session(self, owner_id: int, encrypted_session: str, phone: str | None) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO telegram_sessions(owner_id, encrypted_session, phone, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET
                    encrypted_session = excluded.encrypted_session,
                    phone = excluded.phone,
                    updated_at = excluded.updated_at
                """,
                (owner_id, encrypted_session, phone, utc_now()),
            )

    def load_session(self, owner_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT encrypted_session, phone, updated_at
                FROM telegram_sessions WHERE owner_id = ?
                """,
                (owner_id,),
            ).fetchone()
        return dict(row) if row else None

    def delete_session(self, owner_id: int) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "DELETE FROM telegram_sessions WHERE owner_id = ?", (owner_id,)
            )

    def get_filters(self, owner_id: int) -> ParseFilters:
        with self._lock:
            row = self._connection.execute(
                "SELECT filters_json FROM user_preferences WHERE owner_id = ?", (owner_id,)
            ).fetchone()
        if not row:
            return ParseFilters()
        return ParseFilters.from_dict(json.loads(str(row["filters_json"])))

    def set_filters(self, owner_id: int, filters: ParseFilters) -> None:
        payload = json.dumps(filters.to_dict(), ensure_ascii=False, sort_keys=True)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO user_preferences(owner_id, filters_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(owner_id) DO UPDATE SET
                    filters_json = excluded.filters_json,
                    updated_at = excluded.updated_at
                """,
                (owner_id, payload, utc_now()),
            )

    def create_job(self, owner_id: int, options: ParseOptions) -> str:
        job_id = uuid.uuid4().hex[:12]
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO jobs(
                    id, owner_id, target_input, status, mode, options_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    owner_id,
                    options.target,
                    JobStatus.QUEUED.value,
                    options.mode.value,
                    json.dumps(options.to_dict(), ensure_ascii=False, sort_keys=True),
                    utc_now(),
                ),
            )
        return job_id

    def get_job(self, job_id: str, owner_id: int | None = None) -> dict[str, Any] | None:
        query = "SELECT * FROM jobs WHERE id = ?"
        params: tuple[Any, ...] = (job_id,)
        if owner_id is not None:
            query += " AND owner_id = ?"
            params = (job_id, owner_id)
        with self._lock:
            row = self._connection.execute(query, params).fetchone()
        if not row:
            return None
        result = dict(row)
        result["options"] = json.loads(str(result.pop("options_json")))
        return result

    def get_job_options(self, job_id: str) -> ParseOptions:
        job = self.get_job(job_id)
        if not job:
            raise KeyError(f"Job {job_id} does not exist")
        return ParseOptions.from_dict(job["options"])

    def list_jobs(self, owner_id: int, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT id, target_input, target_title, status, mode, progress_stage,
                       discovered, processed, matched, error, created_at, finished_at
                FROM jobs WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?
                """,
                (owner_id, limit),
            ).fetchall()
        return [dict(row) for row in rows]

    def latest_exportable_job(self, owner_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM jobs
                WHERE owner_id = ? AND status IN (?, ?, ?, ?)
                ORDER BY created_at DESC LIMIT 1
                """,
                (
                    owner_id,
                    JobStatus.COMPLETED.value,
                    JobStatus.CANCELLED.value,
                    JobStatus.INTERRUPTED.value,
                    JobStatus.FAILED.value,
                ),
            ).fetchone()
        if not row:
            return None
        result = dict(row)
        result["options"] = json.loads(str(result.pop("options_json")))
        return result

    def has_unfinished_jobs(self, owner_id: int) -> bool:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT 1 FROM jobs
                WHERE owner_id = ? AND status IN (?, ?)
                LIMIT 1
                """,
                (owner_id, JobStatus.QUEUED.value, JobStatus.RUNNING.value),
            ).fetchone()
        return row is not None

    def start_job(self, job_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE jobs SET status = ?, progress_stage = 'resolving', started_at = ?,
                                finished_at = NULL, error = NULL
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, utc_now(), job_id),
            )

    def reset_job_for_resume(self, job_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE jobs SET status = ?, progress_stage = 'queued', error = NULL,
                                finished_at = NULL
                WHERE id = ?
                """,
                (JobStatus.QUEUED.value, job_id),
            )

    def set_resolved_target(self, job_id: str, title: str, target_id: str) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE jobs SET target_title = ?, target_id = ? WHERE id = ?",
                (title, target_id, job_id),
            )

    def update_progress(
        self,
        job_id: str,
        *,
        stage: str,
        discovered: int,
        processed: int,
        matched: int,
    ) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE jobs SET progress_stage = ?, discovered = ?, processed = ?, matched = ?
                WHERE id = ?
                """,
                (stage, discovered, processed, matched, job_id),
            )

    def finish_job(self, job_id: str, status: JobStatus, error: str | None = None) -> None:
        stage = {
            JobStatus.COMPLETED: "completed",
            JobStatus.CANCELLED: "cancelled",
            JobStatus.FAILED: "failed",
            JobStatus.INTERRUPTED: "interrupted",
        }.get(status, status.value)
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE jobs SET status = ?, progress_stage = ?, error = ?, finished_at = ?
                WHERE id = ?
                """,
                (status.value, stage, error, utc_now(), job_id),
            )

    def mark_running_interrupted(self) -> int:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE jobs SET status = ?, progress_stage = 'interrupted',
                                error = 'Application restarted during the job', finished_at = ?
                WHERE status IN (?, ?)
                """,
                (
                    JobStatus.INTERRUPTED.value,
                    utc_now(),
                    JobStatus.RUNNING.value,
                    JobStatus.QUEUED.value,
                ),
            )
        return int(cursor.rowcount)

    def upsert_observation(self, job_id: str, observation: UserObservation) -> None:
        profile = observation.profile
        contacts_json = json.dumps(
            [contact.to_dict() for contact in observation.contacts],
            ensure_ascii=False,
            sort_keys=True,
        )
        sources_json = json.dumps(sorted(observation.sources), ensure_ascii=False)
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO profiles(
                    telegram_user_id, username, first_name, last_name, phone, premium,
                    photos_count, bio, gender, gender_confidence, gender_source, is_bot,
                    is_deleted, is_verified, is_scam, is_fake, lang_code, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(telegram_user_id) DO UPDATE SET
                    username = excluded.username,
                    first_name = excluded.first_name,
                    last_name = excluded.last_name,
                    phone = excluded.phone,
                    premium = excluded.premium,
                    photos_count = excluded.photos_count,
                    bio = excluded.bio,
                    gender = excluded.gender,
                    gender_confidence = excluded.gender_confidence,
                    gender_source = excluded.gender_source,
                    is_bot = excluded.is_bot,
                    is_deleted = excluded.is_deleted,
                    is_verified = excluded.is_verified,
                    is_scam = excluded.is_scam,
                    is_fake = excluded.is_fake,
                    lang_code = excluded.lang_code,
                    updated_at = excluded.updated_at
                """,
                (
                    profile.telegram_user_id,
                    profile.username,
                    profile.first_name,
                    profile.last_name,
                    profile.phone,
                    int(profile.premium),
                    profile.photos_count,
                    profile.bio,
                    profile.gender.value,
                    profile.gender_confidence,
                    profile.gender_source,
                    int(profile.is_bot),
                    int(profile.is_deleted),
                    int(profile.is_verified),
                    int(profile.is_scam),
                    int(profile.is_fake),
                    profile.lang_code,
                    utc_now(),
                ),
            )
            self._connection.execute(
                """
                INSERT INTO job_users(
                    job_id, telegram_user_id, sources_json, message_count,
                    first_message_at, last_message_at, contacts_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id, telegram_user_id) DO UPDATE SET
                    sources_json = excluded.sources_json,
                    message_count = excluded.message_count,
                    first_message_at = excluded.first_message_at,
                    last_message_at = excluded.last_message_at,
                    contacts_json = excluded.contacts_json
                """,
                (
                    job_id,
                    profile.telegram_user_id,
                    sources_json,
                    observation.message_count,
                    observation.first_message_at,
                    observation.last_message_at,
                    contacts_json,
                ),
            )

    def list_job_results(self, job_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT p.*, ju.sources_json, ju.message_count, ju.first_message_at,
                       ju.last_message_at, ju.contacts_json
                FROM job_users ju
                JOIN profiles p ON p.telegram_user_id = ju.telegram_user_id
                WHERE ju.job_id = ?
                ORDER BY ju.message_count DESC, p.telegram_user_id
                """,
                (job_id,),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["premium"] = bool(item["premium"])
            for key in ("is_bot", "is_deleted", "is_verified", "is_scam", "is_fake"):
                item[key] = bool(item[key])
            item["sources"] = json.loads(str(item.pop("sources_json")))
            item["contacts"] = json.loads(str(item.pop("contacts_json")))
            item["full_name"] = " ".join(
                part for part in (item["first_name"], item["last_name"]) if part
            ).strip()
            item["profile_url"] = (
                f"https://t.me/{item['username']}"
                if item["username"]
                else f"tg://user?id={item['telegram_user_id']}"
            )
            results.append(item)
        return results

    def upsert_vpn_source(
        self,
        *,
        owner_id: int,
        peer_id: int,
        target: str,
        title: str,
        username: str | None,
        source_kind: str,
        discovered_by: str,
        backfill_cutoff_at: str | None,
        reactivate: bool = True,
    ) -> tuple[dict[str, Any], bool]:
        now = utc_now()
        with self._lock, self._connection:
            existing = self._connection.execute(
                "SELECT id FROM vpn_monitor_sources WHERE owner_id = ? AND peer_id = ?",
                (owner_id, peer_id),
            ).fetchone()
            self._connection.execute(
                """
                INSERT INTO vpn_monitor_sources(
                    owner_id, peer_id, target, title, username, source_kind,
                    discovered_by, backfill_cutoff_at, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, peer_id) DO UPDATE SET
                    target = excluded.target,
                    title = excluded.title,
                    username = excluded.username,
                    source_kind = CASE
                        WHEN vpn_monitor_sources.discovered_by = 'manual'
                        THEN vpn_monitor_sources.source_kind
                        WHEN vpn_monitor_sources.source_kind = 'vpn'
                        THEN vpn_monitor_sources.source_kind
                        ELSE excluded.source_kind
                    END,
                    discovered_by = CASE
                        WHEN vpn_monitor_sources.discovered_by = 'manual'
                        THEN vpn_monitor_sources.discovered_by
                        ELSE excluded.discovered_by
                    END,
                    active = CASE
                        WHEN ? = 1 THEN 1
                        ELSE vpn_monitor_sources.active
                    END,
                    updated_at = excluded.updated_at
                """,
                (
                    owner_id,
                    peer_id,
                    target,
                    title,
                    username,
                    source_kind,
                    discovered_by,
                    backfill_cutoff_at,
                    now,
                    now,
                    int(reactivate),
                ),
            )
            row = self._connection.execute(
                "SELECT * FROM vpn_monitor_sources WHERE owner_id = ? AND peer_id = ?",
                (owner_id, peer_id),
            ).fetchone()
        if row is None:
            raise RuntimeError("Failed to save VPN monitor source")
        return self._vpn_source_row(row), existing is None

    def get_vpn_source(self, source_id: int, owner_id: int | None = None) -> dict[str, Any] | None:
        query = "SELECT * FROM vpn_monitor_sources WHERE id = ?"
        params: tuple[Any, ...] = (source_id,)
        if owner_id is not None:
            query += " AND owner_id = ?"
            params = (source_id, owner_id)
        with self._lock:
            row = self._connection.execute(query, params).fetchone()
        return self._vpn_source_row(row) if row else None

    def list_vpn_sources(
        self,
        owner_id: int,
        *,
        active_only: bool = False,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        query = "SELECT * FROM vpn_monitor_sources WHERE owner_id = ?"
        params: list[Any] = [owner_id]
        if active_only:
            query += " AND active = 1"
        query += " ORDER BY active DESC, title COLLATE NOCASE, id"
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend((limit, max(0, offset)))
        with self._lock:
            rows = self._connection.execute(query, tuple(params)).fetchall()
        return [self._vpn_source_row(row) for row in rows]

    def set_vpn_source_active(self, source_id: int, owner_id: int, active: bool) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE vpn_monitor_sources SET active = ?, updated_at = ?
                WHERE id = ? AND owner_id = ?
                """,
                (int(active), utc_now(), source_id, owner_id),
            )
        return cursor.rowcount == 1

    def record_vpn_source_scan(
        self,
        source_id: int,
        *,
        last_message_id: int,
        backfill_before_id: int | None,
        backfill_complete: bool,
        messages_scanned: int,
    ) -> None:
        now = utc_now()
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE vpn_monitor_sources SET
                    last_message_id = MAX(last_message_id, ?),
                    backfill_before_id = ?,
                    backfill_complete = ?,
                    messages_scanned = messages_scanned + ?,
                    last_scanned_at = ?,
                    last_success_at = ?,
                    last_error = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    last_message_id,
                    backfill_before_id,
                    int(backfill_complete),
                    messages_scanned,
                    now,
                    now,
                    now,
                    source_id,
                ),
            )

    def record_vpn_source_failure(self, source_id: int, error: str) -> None:
        now = utc_now()
        with self._lock, self._connection:
            self._connection.execute(
                """
                UPDATE vpn_monitor_sources SET last_scanned_at = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (now, error[:1000], now, source_id),
            )

    def insert_vpn_complaint(self, complaint: VpnComplaint) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                INSERT OR IGNORE INTO vpn_complaints(
                    owner_id, source_id, telegram_message_id, sent_at, text,
                    category, severity, score, confidence, reasons_json,
                    author_id, author_username, author_name, author_premium,
                    message_url, reply_to_message_id, collected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    complaint.owner_id,
                    complaint.source_id,
                    complaint.telegram_message_id,
                    complaint.sent_at,
                    complaint.text,
                    complaint.category.value,
                    complaint.severity.value,
                    complaint.score,
                    complaint.confidence,
                    json.dumps(complaint.reasons, ensure_ascii=False),
                    complaint.author_id,
                    complaint.author_username,
                    complaint.author_name,
                    int(complaint.author_premium),
                    complaint.message_url,
                    complaint.reply_to_message_id,
                    utc_now(),
                ),
            )
            inserted = cursor.rowcount == 1
            if inserted:
                self._connection.execute(
                    """
                    UPDATE vpn_monitor_sources
                    SET complaints_found = complaints_found + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (utc_now(), complaint.source_id),
                )
        return inserted

    def is_vpn_complaint(self, source_id: int, telegram_message_id: int) -> bool:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT 1 FROM vpn_complaints
                WHERE source_id = ? AND telegram_message_id = ?
                """,
                (source_id, telegram_message_id),
            ).fetchone()
        return row is not None

    def list_vpn_complaints(
        self,
        owner_id: int,
        *,
        start_at: str | None = None,
        end_at: str | None = None,
    ) -> list[dict[str, Any]]:
        query = """
            SELECT c.*, s.title AS source_title, s.username AS source_username,
                   s.peer_id AS source_peer_id
            FROM vpn_complaints c
            JOIN vpn_monitor_sources s ON s.id = c.source_id
            WHERE c.owner_id = ?
        """
        params: list[Any] = [owner_id]
        if start_at is not None:
            query += " AND c.sent_at >= ?"
            params.append(start_at)
        if end_at is not None:
            query += " AND c.sent_at < ?"
            params.append(end_at)
        query += " ORDER BY c.sent_at, c.source_id, c.telegram_message_id"
        with self._lock:
            rows = self._connection.execute(query, tuple(params)).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["author_premium"] = bool(item["author_premium"])
            item["reasons"] = tuple(json.loads(str(item.pop("reasons_json"))))
            results.append(item)
        return results

    def vpn_monitor_summary(self, owner_id: int) -> dict[str, Any]:
        now = datetime.now(UTC)
        thresholds = [
            (now - timedelta(hours=24)).isoformat(),
            (now - timedelta(days=7)).isoformat(),
            (now - timedelta(days=30)).isoformat(),
        ]
        with self._lock:
            source_row = self._connection.execute(
                """
                SELECT COUNT(*) AS total_sources,
                       COALESCE(SUM(active), 0) AS active_sources,
                       COALESCE(SUM(CASE WHEN active = 1 AND backfill_complete = 1
                                         THEN 1 ELSE 0 END), 0) AS backfill_complete_sources,
                       COALESCE(SUM(CASE WHEN active = 1 AND last_error IS NOT NULL
                                         THEN 1 ELSE 0 END), 0) AS error_sources,
                       MAX(last_success_at) AS last_success_at,
                       COALESCE(SUM(messages_scanned), 0) AS messages_scanned
                FROM vpn_monitor_sources WHERE owner_id = ?
                """,
                (owner_id,),
            ).fetchone()
            complaint_row = self._connection.execute(
                """
                SELECT COUNT(*) AS total_complaints,
                       COALESCE(SUM(CASE WHEN sent_at >= ? THEN 1 ELSE 0 END), 0)
                           AS complaints_24h,
                       COALESCE(SUM(CASE WHEN sent_at >= ? THEN 1 ELSE 0 END), 0)
                           AS complaints_7d,
                       COALESCE(SUM(CASE WHEN sent_at >= ? THEN 1 ELSE 0 END), 0)
                           AS complaints_30d,
                       MIN(sent_at) AS oldest_complaint_at,
                       MAX(sent_at) AS newest_complaint_at
                FROM vpn_complaints WHERE owner_id = ?
                """,
                (*thresholds, owner_id),
            ).fetchone()
        return {**dict(source_row or {}), **dict(complaint_row or {})}

    @staticmethod
    def _vpn_source_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["active"] = bool(item["active"])
        item["backfill_complete"] = bool(item["backfill_complete"])
        return item
