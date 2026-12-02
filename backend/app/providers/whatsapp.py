import asyncio
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
import logging
import random
import time
from typing import Any, Protocol, runtime_checkable

from fastapi import Request
import httpx

from app.config import Settings, get_settings

logger = logging.getLogger(__name__)

ATTENDANCE_STATUS_LABELS_ID: dict[str, str] = {
    "present": "Hadir",
    "late": "Terlambat",
    "permit": "Izin",
    "sick": "Sakit",
    "absent": "Alfa / Tidak Hadir",
}


@dataclass(frozen=True, slots=True)
class WhatsAppMessage:
    """Recorded outbound WhatsApp message payload."""

    phone_wa: str
    text: str


@runtime_checkable
class WhatsAppProvider(Protocol):
    """Protocol for sending outbound WhatsApp text notifications."""

    async def send_message(self, phone_wa: str, text: str) -> bool:
        """Send a text message to a normalized Indonesian WhatsApp number (`628...`)."""
        ...


class WhatsAppRateLimiter:
    """Async pacing limiter with random jitter and sliding per-minute cap (anti-ban)."""

    def __init__(
        self,
        *,
        min_delay_seconds: float = 0.0,
        jitter_seconds: float = 0.0,
        max_per_minute: int = 0,
        sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        rand_fn: Callable[[float, float], float] = random.uniform,
    ) -> None:
        self.min_delay_seconds = max(0.0, float(min_delay_seconds))
        self.jitter_seconds = max(0.0, float(jitter_seconds))
        self.max_per_minute = max(0, int(max_per_minute))
        self._sleep_fn = sleep_fn
        self._clock_fn = clock_fn
        self._rand_fn = rand_fn
        self._lock = asyncio.Lock()
        self._last_sent_at: float | None = None
        self._timestamps: deque[float] = deque()

    async def acquire(self) -> None:
        """Wait until sending the next outbound WhatsApp message is within pacing limits."""
        if (
            self.min_delay_seconds <= 0.0
            and self.jitter_seconds <= 0.0
            and self.max_per_minute <= 0
        ):
            return

        async with self._lock:
            now = self._clock_fn()

            if self.max_per_minute > 0:
                while True:
                    cutoff = now - 60.0
                    while self._timestamps and self._timestamps[0] <= cutoff:
                        self._timestamps.popleft()
                    if len(self._timestamps) < self.max_per_minute:
                        break
                    wait_window = (self._timestamps[0] + 60.0) - now
                    if wait_window > 0.0:
                        await self._sleep_fn(wait_window)
                    now = self._clock_fn()

            if self._last_sent_at is not None and (
                self.min_delay_seconds > 0.0 or self.jitter_seconds > 0.0
            ):
                jitter = (
                    self._rand_fn(0.0, self.jitter_seconds)
                    if self.jitter_seconds > 0.0
                    else 0.0
                )
                target_delay = self.min_delay_seconds + max(0.0, float(jitter))
                elapsed = now - self._last_sent_at
                if elapsed < target_delay:
                    await self._sleep_fn(target_delay - elapsed)
                    now = self._clock_fn()

            self._last_sent_at = now
            if self.max_per_minute > 0:
                cutoff = now - 60.0
                while self._timestamps and self._timestamps[0] <= cutoff:
                    self._timestamps.popleft()
                self._timestamps.append(now)


def _parse_retry_after(header_value: str | None) -> float | None:
    if not header_value:
        return None
    try:
        parsed = float(header_value.strip())
    except ValueError:
        return None
    return max(0.0, parsed)


class WahaWhatsAppProvider:
    """WhatsApp HTTP API (WAHA) provider using `POST /api/sendText`."""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        session: str = "default",
        timeout_seconds: float = 10.0,
        transport: httpx.AsyncBaseTransport | None = None,
        rate_limiter: WhatsAppRateLimiter | None = None,
        max_retries: int = 0,
        retry_base_delay_seconds: float = 2.0,
        sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.session = session
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._rate_limiter = rate_limiter
        self.max_retries = max(0, int(max_retries))
        self.retry_base_delay_seconds = max(0.0, float(retry_base_delay_seconds))
        self._sleep_fn = sleep_fn
        self._client: httpx.AsyncClient | None = None

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                transport=self._transport,
            )
        return self._client

    async def aclose(self) -> None:
        """Close the reusable HTTP client cleanly on shutdown."""
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def send_message(self, phone_wa: str, text: str) -> bool:
        """Send a WhatsApp text message via WAHA with optional pacing and transient retries."""
        clean_phone = phone_wa.strip()
        chat_id = clean_phone if "@" in clean_phone else f"{clean_phone}@c.us"
        headers = {"X-Api-Key": self.api_key} if self.api_key else {}
        payload = {
            "chatId": chat_id,
            "text": text,
            "session": self.session,
        }
        url = f"{self.base_url}/api/sendText"

        # Use an ephemeral client when a custom test transport is injected and caller
        # might not call aclose(), so pytest -W error never hits unclosed client warnings.
        use_persistent = self._transport is None
        client = self._get_client() if use_persistent else None

        try:
            for attempt in range(self.max_retries + 1):
                if self._rate_limiter is not None:
                    await self._rate_limiter.acquire()

                try:
                    if use_persistent:
                        assert client is not None
                        response = await client.post(url, json=payload, headers=headers)
                    else:
                        async with httpx.AsyncClient(
                            timeout=self.timeout_seconds,
                            transport=self._transport,
                        ) as ephemeral_client:
                            response = await ephemeral_client.post(
                                url, json=payload, headers=headers
                            )
                except (httpx.HTTPError, OSError) as exc:
                    if attempt < self.max_retries:
                        backoff = self.retry_base_delay_seconds * (2**attempt)
                        logger.warning(
                            "Error jaringan WAHA ke %s (percobaan %d/%d), coba lagi %.1fs: %s",
                            phone_wa,
                            attempt + 1,
                            self.max_retries + 1,
                            backoff,
                            exc,
                        )
                        await self._sleep_fn(backoff)
                        continue
                    logger.warning("Gagal mengirim pesan WhatsApp via WAHA ke %s: %s", phone_wa, exc)
                    return False

                if response.is_success:
                    return True

                is_retryable = response.status_code == 429 or response.status_code >= 500
                if is_retryable and attempt < self.max_retries:
                    retry_after = (
                        _parse_retry_after(response.headers.get("Retry-After"))
                        if response.status_code == 429
                        else None
                    )
                    backoff = (
                        retry_after
                        if retry_after is not None
                        else self.retry_base_delay_seconds * (2**attempt)
                    )
                    logger.warning(
                        "WAHA mengembalikan HTTP %d untuk %s (percobaan %d/%d), coba lagi %.1fs.",
                        response.status_code,
                        phone_wa,
                        attempt + 1,
                        self.max_retries + 1,
                        backoff,
                    )
                    await self._sleep_fn(backoff)
                    continue

                logger.warning(
                    "WAHA gagal mengirim pesan ke %s dengan HTTP %d.",
                    phone_wa,
                    response.status_code,
                )
                return False
        finally:
            pass

        return False


class MockWhatsAppProvider:
    """In-memory deterministic WhatsApp provider for automated tests and offline dev."""

    def __init__(
        self,
        should_fail: bool = False,
        fail_exception: Exception | None = None,
    ) -> None:
        self.sent: list[WhatsAppMessage] = []
        self.should_fail = should_fail
        self.fail_exception = fail_exception

    async def send_message(self, phone_wa: str, text: str) -> bool:
        """Record outbound message unless configured to simulate gateway failure."""
        if self.fail_exception is not None:
            raise self.fail_exception
        if self.should_fail:
            return False
        self.sent.append(WhatsAppMessage(phone_wa=phone_wa, text=text))
        return True


def create_whatsapp_provider(settings: Settings) -> WhatsAppProvider:
    """Instantiate the configured WhatsAppProvider implementation from settings."""
    mode = settings.whatsapp_provider_mode.strip().lower()
    if mode == "mock":
        return MockWhatsAppProvider()
    if mode == "waha":
        rate_limiter = WhatsAppRateLimiter(
            min_delay_seconds=settings.wa_min_delay_seconds,
            jitter_seconds=settings.wa_jitter_seconds,
            max_per_minute=settings.wa_max_per_minute,
        )
        return WahaWhatsAppProvider(
            base_url=settings.waha_base_url,
            api_key=settings.waha_api_key,
            session=settings.waha_session,
            rate_limiter=rate_limiter,
            max_retries=settings.wa_max_retries,
            retry_base_delay_seconds=settings.wa_retry_base_delay_seconds,
        )
    raise ValueError(f"Mode whatsapp_provider_mode tidak dikenali: {settings.whatsapp_provider_mode}")


def get_whatsapp_provider(request: Request) -> WhatsAppProvider:
    """FastAPI dependency returning the app-level WhatsAppProvider instance."""
    provider = getattr(request.app.state, "whatsapp_provider", None)
    if provider is None:
        provider = create_whatsapp_provider(get_settings())
        request.app.state.whatsapp_provider = provider
    return provider


def build_attendance_wa_message(
    student_name: str,
    class_name: str,
    status: str,
    scanned_at_str: str,
    session_label: str,
) -> str:
    """Build a polite Indonesian WhatsApp notification message for a student's parent."""
    status_label = ATTENDANCE_STATUS_LABELS_ID.get(status, status)
    return (
        "Yth. Bapak/Ibu Orang Tua/Wali Murid,\n\n"
        f"Kami informasikan status presensi ananda *{student_name}* (Kelas {class_name}):\n"
        f"- Sesi: {session_label}\n"
        f"- Status: *{status_label}*\n"
        f"- Waktu: {scanned_at_str}\n\n"
        "Terima kasih atas perhatian Bapak/Ibu."
    )


def build_daily_absent_wa_message(
    student_name: str,
    class_name: str,
    target_date_str: str,
) -> str:
    """Build a polite end-of-day WA alert when a student has no attendance at school."""
    return (
        "Yth. Bapak/Ibu Orang Tua/Wali Murid,\n\n"
        f"Kami informasikan bahwa pada tanggal {target_date_str}, ananda *{student_name}* "
        f"(Kelas {class_name}) *belum melakukan presensi gerbang maupun mengikuti pembelajaran di kelas* "
        "serta belum ada pengajuan izin yang disetujui.\n\n"
        "Apabila ananda berhalangan hadir karena sakit atau izin, mohon informasikan kepada pihak sekolah atau kirim pengajuan izin melalui WhatsApp ini.\n\n"
        "Terima kasih atas perhatian Bapak/Ibu."
    )


def build_missed_gate_wa_message(
    student_name: str,
    class_name: str,
    target_date_str: str,
    first_subject_name: str | None = None,
) -> str:
    """Build a polite WA notice when a student entered first class without gate scan."""
    subject_note = (
        f"mata pelajaran pertama ({first_subject_name})"
        if first_subject_name
        else "pelajaran pertama di kelas"
    )
    return (
        "Yth. Bapak/Ibu Orang Tua/Wali Murid,\n\n"
        f"Kami informasikan bahwa pada tanggal {target_date_str}, ananda *{student_name}* "
        f"(Kelas {class_name}) tercatat *sudah masuk mengikuti {subject_note}*, "
        "namun *tidak melakukan scan presensi di gerbang masuk*.\n\n"
        "Mohon mengingatkan ananda untuk tetap melakukan scan presensi wajah di gerbang saat tiba di sekolah.\n\n"
        "Terima kasih."
    )


def build_alfa_warning_wa_message(
    student_name: str,
    class_name: str,
    total_alfa: int,
    threshold_hit: int,
    warning_index: int,
    mode_label: str,
) -> str:
    """Build a polite SP1/SP2 escalation WA notice for repeated alfa absences."""
    return (
        "Yth. Bapak/Ibu Orang Tua/Wali Murid,\n\n"
        f"*Pemberitahuan Kehadiran (Peringatan ke-{warning_index})*\n"
        f"Kami informasikan bahwa ananda *{student_name}* (Kelas {class_name}) telah mencapai "
        f"*{total_alfa}x Alfa / Tanpa Keterangan* ({mode_label}, batas peringatan {threshold_hit}x).\n\n"
        "Mohon kesediaan Bapak/Ibu untuk berkoordinasi dengan wali kelas atau pihak sekolah terkait pembinaan kehadiran ananda.\n\n"
        "Terima kasih atas kerja sama Bapak/Ibu."
    )
