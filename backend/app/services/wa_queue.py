import asyncio
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import logging

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import Attendance
from app.providers.whatsapp import WhatsAppProvider

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class AttendanceWaJob:
    """Queued outbound WhatsApp notification bound to an attendance row."""

    attendance_id: str
    phone_wa: str
    message_text: str


class WhatsAppNotificationQueue:
    """Bounded FIFO background queue for non-blocking, rate-limited WA delivery.

    Keeps kiosk scan responses fast (< 50 ms after face matching) during morning gate
    bursts (1,000–1,500 students) while dripping messages through the configured
    rate-limited WhatsApp provider and persisting final `wa_status` in the database.
    """

    def __init__(self, maxsize: int = 5000) -> None:
        self._queue: asyncio.Queue[AttendanceWaJob] = asyncio.Queue(maxsize=max(1, int(maxsize)))
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._whatsapp_provider: WhatsAppProvider | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._enqueued_count: int = 0
        self._sent_count: int = 0
        self._failed_count: int = 0

    @property
    def is_running(self) -> bool:
        return self._worker_task is not None and not self._worker_task.done()

    @property
    def pending_count(self) -> int:
        return self._queue.qsize()

    @property
    def stats(self) -> dict[str, int]:
        return {
            "enqueued": self._enqueued_count,
            "sent": self._sent_count,
            "failed": self._failed_count,
            "pending": self._queue.qsize(),
        }

    def start(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        whatsapp_provider: WhatsAppProvider,
    ) -> None:
        """Start the single background dispatch worker if not already running."""
        if self.is_running:
            return
        self._session_factory = session_factory
        self._whatsapp_provider = whatsapp_provider
        self._worker_task = asyncio.create_task(self._run(), name="wa-notification-queue-worker")

    async def stop(self, drain_timeout_seconds: float = 5.0) -> None:
        """Attempt brief queue drain then stop the background worker cleanly."""
        worker = self._worker_task
        if worker is None:
            return

        if not self._queue.empty() and drain_timeout_seconds > 0.0:
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._queue.join(), timeout=drain_timeout_seconds)

        if not worker.done():
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
        self._worker_task = None

    def enqueue(self, job: AttendanceWaJob) -> bool:
        """Enqueue a job without blocking; returns False if the bounded queue is full."""
        if not self.is_running:
            return False
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            logger.warning(
                "Antrean notifikasi WhatsApp penuh (%d item); attendance %s beralih ke kirim langsung.",
                self._queue.maxsize,
                job.attendance_id,
            )
            return False
        self._enqueued_count += 1
        return True

    async def _process_job(self, job: AttendanceWaJob) -> None:
        assert self._whatsapp_provider is not None
        assert self._session_factory is not None

        sent = False
        try:
            sent = bool(
                await self._whatsapp_provider.send_message(job.phone_wa, job.message_text)
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Exception saat worker antrean WA mengirim attendance %s: %s",
                job.attendance_id,
                exc,
            )
            sent = False

        if sent:
            self._sent_count += 1
        else:
            self._failed_count += 1

        try:
            async with self._session_factory() as db:
                attendance = await db.get(Attendance, job.attendance_id)
                if attendance is None:
                    return
                attendance.wa_status = "sent" if sent else "failed"
                if sent:
                    attendance.wa_notified_at = datetime.now(timezone.utc)
                await db.commit()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "Gagal memperbarui wa_status DB dari worker antrean WA untuk attendance %s: %s",
                job.attendance_id,
                exc,
            )

    async def _run(self) -> None:
        while True:
            job = await self._queue.get()
            try:
                await self._process_job(job)
            finally:
                self._queue.task_done()


def get_wa_queue(request: Request) -> WhatsAppNotificationQueue | None:
    """FastAPI dependency returning the app-level WhatsAppNotificationQueue if attached."""
    return getattr(request.app.state, "wa_queue", None)
