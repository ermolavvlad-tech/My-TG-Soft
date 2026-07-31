from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable

from tg_parser_bot.config import Settings
from tg_parser_bot.database import Database
from tg_parser_bot.models import JobStatus, ParseOptions
from tg_parser_bot.parser import ParseCancelled, ParseTargetError, Progress, TelegramParser
from tg_parser_bot.telegram_client import TelegramAuthorizationError, TelegramClientManager

logger = logging.getLogger(__name__)

JobProgressCallback = Callable[[str, Progress], Awaitable[None]]


class JobManager:
    def __init__(
        self,
        settings: Settings,
        database: Database,
        telegram: TelegramClientManager,
    ) -> None:
        self.settings = settings
        self.database = database
        self.telegram = telegram
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._worker_task: asyncio.Task[None] | None = None
        self._active_task: asyncio.Task[None] | None = None
        self._active_job_id: str | None = None
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._callbacks: dict[str, JobProgressCallback] = {}
        self._cancelled_queued: set[str] = set()
        self._stopping = False

    async def start(self) -> None:
        if self._worker_task and not self._worker_task.done():
            return
        interrupted = self.database.mark_running_interrupted()
        if interrupted:
            logger.warning("Marked %s previously running jobs as interrupted", interrupted)
        self._stopping = False
        self._worker_task = asyncio.create_task(self._loop(), name="parser-job-worker")

    async def shutdown(self) -> None:
        self._stopping = True
        while True:
            try:
                queued_job_id = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            try:
                if queued_job_id is not None:
                    queued_job = self.database.get_job(queued_job_id)
                    if queued_job and queued_job["status"] == JobStatus.QUEUED.value:
                        self.database.finish_job(
                            queued_job_id,
                            JobStatus.INTERRUPTED,
                            "Application shut down before the queued job started",
                        )
                    self._cancelled_queued.discard(queued_job_id)
                    self._callbacks.pop(queued_job_id, None)
            finally:
                self._queue.task_done()
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._active_task
        await self._queue.put(None)
        if self._worker_task:
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker_task
        self._worker_task = None

    async def submit(
        self,
        owner_id: int,
        options: ParseOptions,
        callback: JobProgressCallback | None = None,
    ) -> str:
        if self._stopping or not self._worker_task or self._worker_task.done():
            raise RuntimeError("Обработчик заданий сейчас не запущен")
        job_id = self.database.create_job(owner_id, options)
        if callback:
            self._callbacks[job_id] = callback
        await self._queue.put(job_id)
        return job_id

    async def resume(
        self,
        job_id: str,
        owner_id: int,
        callback: JobProgressCallback | None = None,
    ) -> None:
        if self._stopping or not self._worker_task or self._worker_task.done():
            raise RuntimeError("Обработчик заданий сейчас не запущен")
        job = self.database.get_job(job_id, owner_id)
        if not job:
            raise KeyError(job_id)
        if job["status"] in {JobStatus.RUNNING.value, JobStatus.QUEUED.value}:
            raise ValueError("Задание уже в очереди или выполняется")
        self.database.reset_job_for_resume(job_id)
        if callback:
            self._callbacks[job_id] = callback
        await self._queue.put(job_id)

    async def cancel(self, job_id: str, owner_id: int) -> bool:
        job = self.database.get_job(job_id, owner_id)
        if not job or job["status"] not in {
            JobStatus.QUEUED.value,
            JobStatus.RUNNING.value,
        }:
            return False
        if self._active_job_id == job_id:
            event = self._cancel_events.get(job_id)
            if event:
                event.set()
            if self._active_task and not self._active_task.done():
                self._active_task.cancel()
        else:
            self._cancelled_queued.add(job_id)
            self.database.finish_job(job_id, JobStatus.CANCELLED, "Cancelled before start")
        return True

    @property
    def active_job_id(self) -> str | None:
        return self._active_job_id

    async def _loop(self) -> None:
        while True:
            job_id = await self._queue.get()
            try:
                if job_id is None:
                    return
                if self._stopping:
                    self.database.finish_job(
                        job_id,
                        JobStatus.INTERRUPTED,
                        "Application shut down before the queued job started",
                    )
                    continue
                if job_id in self._cancelled_queued:
                    self._cancelled_queued.discard(job_id)
                    continue
                self._active_job_id = job_id
                cancel_event = asyncio.Event()
                self._cancel_events[job_id] = cancel_event
                self._active_task = asyncio.create_task(
                    self._execute(job_id, cancel_event), name=f"parser-job-{job_id}"
                )
                await self._active_task
            finally:
                if job_id is not None:
                    self._cancel_events.pop(job_id, None)
                    self._callbacks.pop(job_id, None)
                self._active_task = None
                self._active_job_id = None
                self._queue.task_done()

    async def _execute(self, job_id: str, cancel_event: asyncio.Event) -> None:
        self.database.start_job(job_id)
        options = self.database.get_job_options(job_id)

        async def report(snapshot: Progress) -> None:
            self.database.update_progress(
                job_id,
                stage=snapshot.stage,
                discovered=snapshot.discovered,
                processed=snapshot.processed,
                matched=snapshot.matched,
            )
            callback = self._callbacks.get(job_id)
            if callback:
                with contextlib.suppress(Exception):
                    await callback(job_id, snapshot)

        def terminal_progress(stage: str, detail: str) -> Progress:
            current = self.database.get_job(job_id) or {}
            return Progress(
                stage,
                int(current.get("discovered", 0)),
                int(current.get("processed", 0)),
                int(current.get("matched", 0)),
                detail,
            )

        try:
            client = await self.telegram.get_client()
            parser = TelegramParser(
                client,
                self.database,
                gender_inference_enabled=self.settings.gender_inference_enabled,
                request_delay_seconds=self.settings.request_delay_seconds,
            )
            result = await parser.parse(
                job_id,
                options,
                cancel_event=cancel_event,
                progress=report,
            )
            self.database.finish_job(job_id, JobStatus.COMPLETED)
            await report(
                Progress(
                    "completed",
                    result.discovered,
                    result.processed,
                    result.matched,
                    "; ".join(result.warnings),
                )
            )
        except ParseCancelled:
            self.database.finish_job(job_id, JobStatus.CANCELLED, "Cancelled by owner")
            await report(terminal_progress("cancelled", "Отменено владельцем"))
        except asyncio.CancelledError:
            status = JobStatus.INTERRUPTED if self._stopping else JobStatus.CANCELLED
            error = "Application is shutting down" if self._stopping else "Cancelled by owner"
            self.database.finish_job(job_id, status, error)
            if not self._stopping:
                await report(terminal_progress("cancelled", "Отменено владельцем"))
        except (ParseTargetError, TelegramAuthorizationError) as exc:
            message = str(exc)
            self.database.finish_job(job_id, JobStatus.FAILED, message[:1000])
            await report(terminal_progress("failed", message[:500]))
        except Exception as exc:
            logger.exception("Parser job %s failed", job_id)
            message = f"{type(exc).__name__}: {exc}"
            self.database.finish_job(job_id, JobStatus.FAILED, message[:1000])
            await report(terminal_progress("failed", message[:500]))
