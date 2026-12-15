from collections import OrderedDict
import logging
import secrets
import time

from fastapi import APIRouter, Depends, Header, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database import get_db
from app.providers.llm import LLMProvider, get_llm_provider
from app.providers.whatsapp import WhatsAppProvider, get_whatsapp_provider
from app.schemas import WhatsAppWebhookRequest, WhatsAppWebhookResponse
from app.services.chatbot import ChatbotOrchestrator

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["webhook"])

_MAX_SEEN_MESSAGE_IDS = 1000
_SEEN_WAHA_MESSAGE_IDS: OrderedDict[str, float] = OrderedDict()


def _is_duplicate_waha_message(message_id: str | None) -> bool:
    """Return True if WAHA message ID was already processed; otherwise record it."""
    if message_id is None:
        return False
    cleaned = message_id.strip()
    if not cleaned:
        return False
    if cleaned in _SEEN_WAHA_MESSAGE_IDS:
        return True
    _SEEN_WAHA_MESSAGE_IDS[cleaned] = time.time()
    while len(_SEEN_WAHA_MESSAGE_IDS) > _MAX_SEEN_MESSAGE_IDS:
        _SEEN_WAHA_MESSAGE_IDS.popitem(last=False)
    return False


@router.post("/webhook/whatsapp", response_model=WhatsAppWebhookResponse)
async def handle_whatsapp_webhook(
    request_payload: WhatsAppWebhookRequest,
    x_webhook_secret: str | None = Header(default=None, alias="X-Webhook-Secret"),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    llm_provider: LLMProvider = Depends(get_llm_provider),
    whatsapp_provider: WhatsAppProvider = Depends(get_whatsapp_provider),
) -> WhatsAppWebhookResponse:
    """Receive incoming WhatsApp messages (standard or WAHA format) and reply via AI chatbot."""
    expected_secret = settings.waha_webhook_secret.strip()
    if expected_secret and (
        x_webhook_secret is None
        or not secrets.compare_digest(x_webhook_secret, expected_secret)
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Secret webhook WhatsApp tidak valid.",
        )

    phone_wa_raw, message_text, media_url, ignored = request_payload.extract_normalized_fields()
    if ignored:
        return WhatsAppWebhookResponse(
            reply_text="",
            is_in_domain=True,
            is_fallback=False,
            tool_called=None,
            detected_intent="ignored",
            latency_ms=0,
            wa_sent=False,
            ignored=True,
        )

    if request_payload.payload is not None:
        if settings.wa_webhook_max_age_seconds > 0:
            msg_ts = request_payload.payload.resolve_timestamp_seconds()
            if msg_ts is not None:
                age_seconds = time.time() - msg_ts
                if age_seconds > settings.wa_webhook_max_age_seconds:
                    logger.info(
                        "Mengabaikan pesan lama (sync/offline) dari %s (usia %.0f detik > batas %d detik).",
                        phone_wa_raw,
                        age_seconds,
                        settings.wa_webhook_max_age_seconds,
                    )
                    return WhatsAppWebhookResponse(
                        reply_text="",
                        is_in_domain=True,
                        is_fallback=False,
                        tool_called=None,
                        detected_intent="ignored_stale",
                        latency_ms=0,
                        wa_sent=False,
                        ignored=True,
                    )

        if _is_duplicate_waha_message(request_payload.payload.id):
            logger.info(
                "Mengabaikan pesan duplikat WAHA id=%s dari %s.",
                request_payload.payload.id,
                phone_wa_raw,
            )
            return WhatsAppWebhookResponse(
                reply_text="",
                is_in_domain=True,
                is_fallback=False,
                tool_called=None,
                detected_intent="ignored_duplicate",
                latency_ms=0,
                wa_sent=False,
                ignored=True,
            )

    if not phone_wa_raw or not phone_wa_raw.strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Nomor WhatsApp pengirim wajib diisi.",
        )

    normalized_message = message_text or ""

    orchestrator = ChatbotOrchestrator(
        llm_provider=llm_provider,
        whatsapp_provider=whatsapp_provider,
    )
    try:
        return await orchestrator.handle_incoming_message(
            db=db,
            phone_wa_raw=phone_wa_raw,
            message_text=normalized_message,
            media_url=media_url,
            reply_unregistered=settings.wa_reply_unregistered,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
