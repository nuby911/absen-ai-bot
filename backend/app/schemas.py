from datetime import date, datetime, time, timezone
import math
import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
    model_validator,
)

from app.models import User
from app.security import normalize_wa_phone

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _serialize_utc_datetime(value: datetime) -> str:
    """Serialize any naive or aware datetime as an explicit UTC ISO-8601 `Z` string."""
    dt_utc = (
        value.replace(tzinfo=timezone.utc)
        if value.tzinfo is None
        else value.astimezone(timezone.utc)
    )
    return dt_utc.isoformat().replace("+00:00", "Z")


UtcDateTime = Annotated[
    datetime,
    PlainSerializer(_serialize_utc_datetime, return_type=str, when_used="json"),
]


def _strip_required_text(value: str, field_label: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_label} wajib diisi.")
    return stripped


def _strip_optional_text(value: str | None, field_label: str) -> str | None:
    if value is None:
        return None
    return _strip_required_text(value, field_label)


def _blank_to_none(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _validate_email_value(value: str) -> str:
    cleaned = value.strip().lower()
    if not cleaned or not _EMAIL_RE.fullmatch(cleaned):
        raise ValueError("Format email tidak valid.")
    return cleaned


def _validate_pin_format(value: str) -> str:
    if not re.fullmatch(r"\d{4,6}", value):
        raise ValueError("PIN Kiosk harus terdiri dari 4 hingga 6 digit angka.")
    return value


class LoginRequest(BaseModel):
    """Credentials payload accepting either email or NIP as identifier."""

    identifier: str = Field(..., min_length=1)
    password: str = Field(..., min_length=1)

    @field_validator("identifier")
    @classmethod
    def validate_identifier(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Email atau NIP wajib diisi.")
        return stripped


class UserResponse(BaseModel):
    """Public profile representation of an authenticated staff user."""

    id: str
    name: str
    email: str
    role: str
    nip: str | None
    has_kiosk_pin: bool

    @classmethod
    def from_user(cls, user: User) -> "UserResponse":
        return cls(
            id=user.id,
            name=user.name,
            email=user.email,
            role=user.role,
            nip=user.nip,
            has_kiosk_pin=bool(user.kiosk_pin_hash),
        )


class LoginResponse(BaseModel):
    """Bearer access token response alongside authenticated user metadata."""

    access_token: str
    token_type: str = "bearer"
    user: UserResponse


class KioskPinUpdateRequest(BaseModel):
    """Payload for setting or updating a teacher's 4–6 digit numeric kiosk PIN."""

    pin: str
    current_pin: str | None = None

    @field_validator("pin")
    @classmethod
    def validate_pin(cls, value: str) -> str:
        return _validate_pin_format(value)

    @field_validator("current_pin")
    @classmethod
    def normalize_current_pin(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class KioskPinUpdateResponse(BaseModel):
    """Confirmation returned after updating the kiosk PIN."""

    message: str
    has_kiosk_pin: bool = True


class VerifyPinRequest(BaseModel):
    """Payload for verifying a teacher's kiosk PIN."""

    pin: str = Field(..., min_length=1)


class VerifyPinResponse(BaseModel):
    """Result of kiosk PIN verification."""

    valid: bool
    has_kiosk_pin: bool


# ---------------------------------------------------------------------------
# Master Data & Face Dataset Schemas (Task 3)
# ---------------------------------------------------------------------------


class TeacherCreate(BaseModel):
    """Payload to create a teacher account (admin only)."""

    name: str = Field(..., min_length=1, max_length=255)
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=6, max_length=128)
    nip: str | None = Field(default=None, max_length=50)
    kiosk_pin: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required_text(value, "Nama guru")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return _validate_email_value(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not value.strip() or len(value) < 6:
            raise ValueError("Kata sandi minimal 6 karakter.")
        return value

    @field_validator("nip")
    @classmethod
    def normalize_nip(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("kiosk_pin")
    @classmethod
    def validate_kiosk_pin(cls, value: str | None) -> str | None:
        cleaned = _blank_to_none(value)
        if cleaned is None:
            return None
        return _validate_pin_format(cleaned)


class TeacherUpdate(BaseModel):
    """Payload to update an existing teacher account (admin only)."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    email: str | None = Field(default=None, min_length=3, max_length=255)
    nip: str | None = Field(default=None, max_length=50)
    password: str | None = Field(default=None, max_length=128)
    kiosk_pin: str | None = None
    reset_kiosk_pin: bool = False

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Nama guru")

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_email_value(value)

    @field_validator("nip")
    @classmethod
    def normalize_nip(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return None
        if not value.strip() or len(value) < 6:
            raise ValueError("Kata sandi minimal 6 karakter.")
        return value

    @field_validator("kiosk_pin")
    @classmethod
    def validate_kiosk_pin(cls, value: str | None) -> str | None:
        cleaned = _blank_to_none(value)
        if cleaned is None:
            return None
        return _validate_pin_format(cleaned)


class SchoolClassCreate(BaseModel):
    """Payload to create an academic class."""

    name: str = Field(..., min_length=1, max_length=100)
    grade_level: int | None = Field(default=None, ge=1, le=3)
    homeroom_teacher_id: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required_text(value, "Nama kelas")

    @field_validator("homeroom_teacher_id")
    @classmethod
    def normalize_homeroom_teacher_id(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class SchoolClassUpdate(BaseModel):
    """Payload to update an academic class."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    grade_level: int | None = Field(default=None, ge=1, le=3)
    homeroom_teacher_id: str | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Nama kelas")

    @field_validator("homeroom_teacher_id")
    @classmethod
    def normalize_homeroom_teacher_id(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class SchoolClassResponse(BaseModel):
    """Academic class metadata returned by admin and teacher endpoints."""

    id: str
    name: str
    grade_level: int | None = None
    homeroom_teacher_id: str | None
    homeroom_teacher_name: str | None = None
    student_count: int = 0
    created_at: UtcDateTime


class ParentCreate(BaseModel):
    """Payload to register a student parent/guardian with normalized WhatsApp number."""

    name: str = Field(..., min_length=1, max_length=255)
    phone_wa: str = Field(..., min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required_text(value, "Nama orang tua")

    @field_validator("phone_wa")
    @classmethod
    def validate_phone_wa(cls, value: str) -> str:
        return normalize_wa_phone(value)


class ParentUpdate(BaseModel):
    """Payload to update a parent/guardian record."""

    name: str | None = Field(default=None, min_length=1, max_length=255)
    phone_wa: str | None = Field(default=None, min_length=1, max_length=50)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Nama orang tua")

    @field_validator("phone_wa")
    @classmethod
    def validate_phone_wa(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_wa_phone(value)


class ParentResponse(BaseModel):
    """Parent/guardian representation."""

    id: str
    name: str
    phone_wa: str
    created_at: UtcDateTime


class StudentCreate(BaseModel):
    """Payload to register a student linked to an existing or inline-created parent."""

    nis: str = Field(..., min_length=1, max_length=50)
    name: str = Field(..., min_length=1, max_length=255)
    class_id: str = Field(..., min_length=1)
    parent_id: str | None = None
    parent_name: str | None = Field(default=None, max_length=255)
    parent_phone_wa: str | None = Field(default=None, max_length=50)
    is_active: bool = True

    @field_validator("nis")
    @classmethod
    def validate_nis(cls, value: str) -> str:
        return _strip_required_text(value, "NIS")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required_text(value, "Nama siswa")

    @field_validator("parent_id", "parent_name")
    @classmethod
    def normalize_optional_parent_fields(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("parent_phone_wa")
    @classmethod
    def validate_parent_phone_wa(cls, value: str | None) -> str | None:
        cleaned = _blank_to_none(value)
        if cleaned is None:
            return None
        return normalize_wa_phone(cleaned)

    @model_validator(mode="after")
    def validate_parent_reference(self) -> "StudentCreate":
        if self.parent_id is None and (
            self.parent_name is None or self.parent_phone_wa is None
        ):
            raise ValueError(
                "Wajib memilih orang tua (parent_id) atau mengisi nama dan nomor WhatsApp orang tua."
            )
        return self


class StudentUpdate(BaseModel):
    """Payload to update student details and optionally link/update parent inline."""

    nis: str | None = Field(default=None, min_length=1, max_length=50)
    name: str | None = Field(default=None, min_length=1, max_length=255)
    class_id: str | None = None
    parent_id: str | None = None
    parent_name: str | None = Field(default=None, max_length=255)
    parent_phone_wa: str | None = Field(default=None, max_length=50)
    update_linked_parent: bool = False
    is_active: bool | None = None

    @field_validator("nis")
    @classmethod
    def validate_nis(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "NIS")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Nama siswa")

    @field_validator("class_id", "parent_id", "parent_name")
    @classmethod
    def normalize_optional_ids(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("parent_phone_wa")
    @classmethod
    def validate_parent_phone_wa(cls, value: str | None) -> str | None:
        cleaned = _blank_to_none(value)
        if cleaned is None:
            return None
        return normalize_wa_phone(cleaned)


class StudentResponse(BaseModel):
    """Student detail including class, parent WA info, and face sample count."""

    id: str
    nis: str
    name: str
    class_id: str
    class_name: str
    parent_id: str
    parent_name: str
    parent_phone_wa: str
    is_active: bool
    enrollment_status: str = "active"
    graduated_at: UtcDateTime | None = None
    face_count: int
    last_notified_alfa_count: int = 0
    created_at: UtcDateTime


class ScheduleCreate(BaseModel):
    """Payload to create a weekly subject schedule."""

    class_id: str = Field(..., min_length=1)
    teacher_id: str = Field(..., min_length=1)
    subject_name: str = Field(..., min_length=1, max_length=255)
    day_of_week: int = Field(..., ge=1, le=7)
    start_time: time
    end_time: time
    late_tolerance_minutes: int = Field(default=15, ge=0, le=120)

    @field_validator("subject_name")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        return _strip_required_text(value, "Nama mata pelajaran")

    @model_validator(mode="after")
    def validate_time_range(self) -> "ScheduleCreate":
        if self.end_time <= self.start_time:
            raise ValueError("Jam selesai harus lebih lambat dari jam mulai.")
        return self


class ScheduleUpdate(BaseModel):
    """Payload to update an existing weekly subject schedule."""

    class_id: str | None = None
    teacher_id: str | None = None
    subject_name: str | None = Field(default=None, min_length=1, max_length=255)
    day_of_week: int | None = Field(default=None, ge=1, le=7)
    start_time: time | None = None
    end_time: time | None = None
    late_tolerance_minutes: int | None = Field(default=None, ge=0, le=120)

    @field_validator("subject_name")
    @classmethod
    def validate_subject(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Nama mata pelajaran")


class ScheduleResponse(BaseModel):
    """Weekly schedule representation enriched with class, teacher, and live session info."""

    id: str
    class_id: str
    class_name: str
    teacher_id: str
    teacher_name: str
    subject_name: str
    day_of_week: int
    start_time: time
    end_time: time
    late_tolerance_minutes: int
    is_substitution: bool = False
    original_teacher_name: str | None = None
    session_id: str | None = None
    session_status: str | None = None
    can_open_now: bool = True
    open_block_reason: str | None = None


class FaceEmbeddingResponse(BaseModel):
    """Registered face sample metadata returned by face dataset endpoints."""

    id: str
    student_id: str
    image_path: str
    image_url: str
    quality_score: float
    embedding_dim: int
    created_at: UtcDateTime


class FaceThresholdUpdateRequest(BaseModel):
    """Payload for updating the cosine similarity recognition threshold."""

    threshold: float

    @field_validator("threshold")
    @classmethod
    def validate_threshold(cls, value: float) -> float:
        if not math.isfinite(value) or not (0.2 <= value <= 0.95):
            raise ValueError("Ambang batas kemiripan wajah harus bernilai antara 0.20 dan 0.95.")
        return round(float(value), 4)


class FaceThresholdResponse(BaseModel):
    """Active cosine similarity threshold response."""

    threshold: float


# ---------------------------------------------------------------------------
# Attendance Sessions, Kiosk Scan & Manual Override Schemas (Task 4)
# ---------------------------------------------------------------------------


class AttendanceSessionCreate(BaseModel):
    """Payload to open a gate or subject attendance session."""

    class_id: str | None = None
    schedule_id: str | None = None
    session_type: Literal["gate_in", "gate_out", "subject"]
    session_date: date | None = None
    expected_start_time: time | None = None
    late_tolerance_minutes: int | None = Field(default=None, ge=0, le=120)


class SessionSummaryCounters(BaseModel):
    """Real-time attendance status counters for a session."""

    total_students: int = 0
    present_count: int = 0
    late_count: int = 0
    permit_count: int = 0
    sick_count: int = 0
    absent_count: int = 0
    unrecorded_count: int = 0
    recorded_count: int = 0


class AttendanceSessionSummary(BaseModel):
    """Summary metadata and counters for an attendance session."""

    id: str
    class_id: str | None = None
    class_name: str | None = None
    teacher_id: str
    teacher_name: str | None = None
    schedule_id: str | None = None
    subject_name: str | None = None
    session_type: str
    session_date: date
    expected_start_time: time | None = None
    end_time: time | None = None
    late_tolerance_minutes: int
    opened_at: UtcDateTime
    closed_at: UtcDateTime | None = None
    unlocked_until: UtcDateTime | None = None
    status: str
    total_students: int = 0
    present_count: int = 0
    late_count: int = 0
    permit_count: int = 0
    sick_count: int = 0
    absent_count: int = 0
    unrecorded_count: int = 0
    recorded_count: int = 0


class SessionStudentAttendanceItem(BaseModel):
    """Per-student real-time attendance status within a session."""

    student_id: str
    nis: str
    student_name: str
    class_id: str
    class_name: str
    parent_phone_wa: str
    attendance_id: str | None = None
    status: str
    verification_method: str | None = None
    scanned_at: UtcDateTime | None = None
    similarity_score: float | None = None
    wa_status: str | None = None
    wa_notified_at: UtcDateTime | None = None


class AttendanceSessionDetailResponse(AttendanceSessionSummary):
    """Full attendance session detail with summary counters and student statuses."""

    summary: SessionSummaryCounters
    students: list[SessionStudentAttendanceItem]


class TeacherDashboardStats(BaseModel):
    """Aggregated teacher dashboard statistics for today."""

    present_rate: float
    present_count: int
    late_count: int
    pending_leaves_count: int


class TeacherDashboardResponse(BaseModel):
    """Teacher mobile home dashboard payload."""

    teacher_name: str
    today_date: date
    selected_day_of_week: int | None = None
    selected_date: date | None = None
    school_active_days: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6])
    is_holiday: bool = False
    holiday_title: str | None = None
    gate_in_session: AttendanceSessionSummary | None = None
    gate_in_start_time: str = "05:00"
    gate_in_end_time: str = "08:00"
    gate_in_open_now: bool = False
    stats: TeacherDashboardStats
    sessions: list[AttendanceSessionSummary]
    today_schedules: list[ScheduleResponse]


class AttendanceScanResponse(BaseModel):
    """Structured response returned to the Kiosk scanner after face recognition."""

    matched: bool
    already_recorded: bool
    attendance_id: str | None = None
    student_id: str | None = None
    student_name: str | None = None
    nis: str | None = None
    class_name: str | None = None
    status: str | None = None
    scanned_at: UtcDateTime | None = None
    similarity_score: float
    threshold_used: float
    wa_status: str | None = None
    wa_queued: bool
    message: str


class ManualAttendanceRequest(BaseModel):
    """Manual teacher attendance request (PIN optional for subject sessions, required for gate)."""

    session_id: str = Field(..., min_length=1)
    student_id: str = Field(..., min_length=1)
    status: Literal["present", "late", "permit", "sick", "absent"]
    kiosk_pin: str | None = None
    notify_wa: bool = True

    @field_validator("kiosk_pin")
    @classmethod
    def normalize_kiosk_pin(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class ManualAttendanceResponse(BaseModel):
    """Result of manual teacher attendance entry."""

    attendance_id: str
    session_id: str
    student_id: str
    student_name: str
    nis: str
    class_name: str
    status: str
    verification_method: str
    scanned_at: UtcDateTime | None = None
    wa_status: str
    wa_notified_at: UtcDateTime | None = None
    message: str


class ResendWaResponse(BaseModel):
    """Result of retrying a parent WhatsApp attendance notification."""

    attendance_id: str
    wa_status: str
    wa_sent: bool
    wa_notified_at: UtcDateTime | None = None
    message: str


# ---------------------------------------------------------------------------
# Leave Request Verification Schemas (Task 5)
# ---------------------------------------------------------------------------


class LeaveRequestResponse(BaseModel):
    """Enriched student leave request returned to teacher and admin dashboards."""

    id: str
    student_id: str
    student_name: str
    student_nis: str
    class_id: str
    class_name: str
    parent_id: str
    parent_name: str
    parent_phone_wa: str
    request_type: str
    start_date: date
    end_date: date
    reason: str
    attachment_url: str | None = None
    status: str
    verified_by: str | None = None
    verified_by_name: str | None = None
    verified_at: UtcDateTime | None = None
    verification_note: str | None = None
    created_at: UtcDateTime


class LeaveVerifyRequest(BaseModel):
    """Payload for a teacher to approve or reject a parent leave request."""

    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=500)

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class LeaveVerifyResponse(BaseModel):
    """Result of verifying a leave request and syncing matching attendance sessions."""

    leave: LeaveRequestResponse
    synced_sessions_count: int
    wa_sent: bool
    message: str


# ---------------------------------------------------------------------------
# WhatsApp AI Chatbot Webhook Schemas (Task 6)
# ---------------------------------------------------------------------------


_IGNORED_WAHA_MESSAGE_TYPES = frozenset(
    {"sticker", "revoked", "e2e_notification", "protocol", "gp2", "call_log"}
)


class WahaMessagePayload(BaseModel):
    """Nested WAHA webhook message payload (`{id?, timestamp?, from, body, mediaUrl?, fromMe?, type?, _data?}`)."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    id: str | None = None
    timestamp: int | float | None = None
    from_: str | None = Field(default=None, alias="from")
    body: str | None = ""
    media_url: str | None = Field(default=None, alias="mediaUrl")
    media: dict[str, Any] | None = None
    from_me: bool = Field(default=False, alias="fromMe")
    type: str | None = None
    raw_data: dict[str, Any] | None = Field(default=None, alias="_data")

    def resolve_timestamp_seconds(self) -> float | None:
        """Resolve message creation timestamp in Unix seconds from WAHA payload or `_data`."""
        candidates: list[Any] = [self.timestamp]
        if isinstance(self.raw_data, dict):
            candidates.append(self.raw_data.get("messageTimestamp"))
            candidates.append(self.raw_data.get("timestamp"))

        for raw in candidates:
            if raw is None or isinstance(raw, bool):
                continue
            val: float | None = None
            if isinstance(raw, (int, float)):
                val = float(raw)
            elif isinstance(raw, str):
                stripped = raw.strip()
                if stripped:
                    try:
                        val = float(stripped)
                    except ValueError:
                        val = None
            elif isinstance(raw, dict):
                low = raw.get("low")
                if isinstance(low, (int, float)) and not isinstance(low, bool):
                    val = float(low)
            if val is not None and val > 0:
                if val > 1e11:
                    val /= 1000.0
                return val
        return None

    def resolve_phone_jid(self) -> str:
        """Resolve real phone JID when WhatsApp multi-device sends an `@lid` address."""
        sender = (self.from_ or "").strip()
        if not sender.lower().endswith("@lid") or not isinstance(self.raw_data, dict):
            return sender

        key_obj = self.raw_data.get("key")
        info_obj = self.raw_data.get("Info")
        candidates: list[Any] = [
            key_obj.get("remoteJidAlt") if isinstance(key_obj, dict) else None,
            key_obj.get("participantAlt") if isinstance(key_obj, dict) else None,
            self.raw_data.get("remoteJidAlt"),
            self.raw_data.get("senderPn"),
            info_obj.get("SenderAlt") if isinstance(info_obj, dict) else None,
        ]
        for cand in candidates:
            if isinstance(cand, str):
                trimmed = cand.strip()
                if trimmed and not trimmed.lower().endswith("@lid"):
                    return trimmed
        return sender


class WhatsAppWebhookRequest(BaseModel):
    """Incoming webhook payload supporting both standard and WAHA formats."""

    model_config = ConfigDict(populate_by_name=True, extra="ignore")

    phone_wa: str | None = None
    message_text: str | None = None
    media_url: str | None = None

    event: str | None = None
    payload: WahaMessagePayload | None = None

    @model_validator(mode="after")
    def validate_payload_shape(self) -> "WhatsAppWebhookRequest":
        phone_raw, msg_text, media, ignored = self.extract_normalized_fields()
        if not ignored:
            if not phone_raw or not phone_raw.strip():
                raise ValueError("Nomor WhatsApp pengirim wajib diisi.")
            normalize_wa_phone(phone_raw)
            if (not msg_text or not msg_text.strip()) and not (media and media.strip()):
                raise ValueError("Isi pesan WhatsApp wajib diisi.")
        return self

    def extract_normalized_fields(self) -> tuple[str | None, str | None, str | None, bool]:
        """Return `(phone_wa_raw, message_text, media_url, ignored)` for standard or WAHA input."""
        if self.payload is not None:
            if self.event is not None and self.event != "message":
                return None, None, None, True
            if self.payload.from_me:
                return None, None, None, True
            msg_type = (self.payload.type or "").strip().lower()
            if msg_type in _IGNORED_WAHA_MESSAGE_TYPES:
                return None, None, None, True
            raw_from = (self.payload.from_ or "").strip()
            lowered_raw_from = raw_from.lower()
            if (
                lowered_raw_from == "status@broadcast"
                or lowered_raw_from.endswith("@g.us")
                or lowered_raw_from.endswith("@newsletter")
                or lowered_raw_from.endswith("@broadcast")
            ):
                return None, None, None, True
            sender_raw = self.payload.resolve_phone_jid()

            media_val = self.payload.media_url
            if not media_val and isinstance(self.payload.media, dict):
                raw_url = self.payload.media.get("url")
                if isinstance(raw_url, str) and raw_url.strip():
                    media_val = raw_url.strip()

            return sender_raw, (self.payload.body or ""), media_val, False

        if self.event is not None and self.event != "message":
            return None, None, None, True

        return self.phone_wa, self.message_text, self.media_url, False


class WhatsAppWebhookResponse(BaseModel):
    """Structured response returned by the WhatsApp AI chatbot webhook."""

    reply_text: str = ""
    is_in_domain: bool = True
    is_fallback: bool = False
    tool_called: str | None = None
    detected_intent: str | None = None
    latency_ms: int = 0
    wa_sent: bool = False
    ignored: bool = False


# ---------------------------------------------------------------------------
# Scientific Evaluation Metrics & Lab Labeling Schemas (Task 7)
# ---------------------------------------------------------------------------


class FaceLogLabelRequest(BaseModel):
    """Payload for labeling or unlabeling a kiosk face recognition log."""

    actual_student_id: str | None = None
    is_impostor: bool = False
    condition_note: str | None = Field(default=None, max_length=255)

    @field_validator("actual_student_id")
    @classmethod
    def normalize_actual_student_id(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @field_validator("condition_note")
    @classmethod
    def normalize_condition_note(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def validate_impostor_xor_student(self) -> "FaceLogLabelRequest":
        if self.is_impostor and self.actual_student_id is not None:
            raise ValueError(
                "Tidak dapat menandai impostor sekaligus menetapkan actual_student_id."
            )
        return self


class FaceRecognitionLogItem(BaseModel):
    """Individual face recognition scan log with confusion matrix classification."""

    id: str
    session_id: str | None = None
    predicted_student_id: str | None = None
    predicted_student_name: str | None = None
    actual_student_id: str | None = None
    actual_student_name: str | None = None
    top_similarity_score: float
    threshold_used: float
    liveness_passed: bool
    is_match: bool
    latency_ms: int
    condition_note: str | None = None
    is_impostor: bool = False
    classification: str = "unlabeled"
    created_at: UtcDateTime


class PaginatedFaceLogsResponse(BaseModel):
    """Paginated face recognition evaluation logs."""

    items: list[FaceRecognitionLogItem] = Field(default_factory=list)
    total: int = 0
    limit: int = 20
    offset: int = 0


class FaceEvaluationMetrics(BaseModel):
    """Face recognition confusion matrix metrics (TP/FP/FN/TN, FAR, FRR, latency)."""

    total_scans: int = 0
    total_labeled: int = 0
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0
    accuracy: float = 0.0
    far: float = 0.0
    frr: float = 0.0
    avg_scan_latency_ms: float = 0.0
    threshold: float = 0.55


class ChatbotLogItem(BaseModel):
    """Individual WhatsApp AI chatbot evaluation log item."""

    id: str
    created_at: UtcDateTime
    phone_wa: str
    user_message: str
    bot_response: str = ""
    detected_intent: str | None = None
    tool_called: str | None = None
    is_in_domain: bool
    is_fallback: bool
    latency_ms: int


class PaginatedChatbotLogsResponse(BaseModel):
    """Paginated WhatsApp AI chatbot evaluation logs."""

    items: list[ChatbotLogItem] = Field(default_factory=list)
    total: int = 0
    limit: int = 20
    offset: int = 0


class ChatbotSimulateRequest(BaseModel):
    """Admin dry-run simulation request for the WhatsApp AI chatbot."""

    phone_wa: str = Field(..., min_length=1, max_length=50)
    message_text: str = Field(..., min_length=1, max_length=2000)
    media_url: str | None = None

    @field_validator("phone_wa")
    @classmethod
    def validate_phone_wa(cls, value: str) -> str:
        return normalize_wa_phone(value)

    @field_validator("message_text")
    @classmethod
    def validate_message_text(cls, value: str) -> str:
        return _strip_required_text(value, "Pesan simulasi")

    @field_validator("media_url")
    @classmethod
    def normalize_media_url(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class ChatbotEvaluationMetrics(BaseModel):
    """Aggregated WhatsApp AI chatbot domain accuracy, fallback rate, and latency."""

    total_messages: int = 0
    in_domain_count: int = 0
    out_of_domain_count: int = 0
    in_domain_rate: float = 0.0
    fallback_count: int = 0
    fallback_rate: float = 0.0
    avg_latency_ms: float = 0.0
    recent_logs: list[ChatbotLogItem] = Field(default_factory=list)


class ClassDailyRecap(BaseModel):
    """Daily attendance and WhatsApp notification recap for one academic class."""

    class_id: str
    class_name: str
    homeroom_teacher_name: str | None = None
    session_count: int = 0
    present_count: int = 0
    late_count: int = 0
    permit_or_sick_count: int = 0
    absent_count: int = 0
    wa_sent_count: int = 0
    wa_total_count: int = 0


class EvaluationDashboardResponse(BaseModel):
    """Combined scientific evaluation metrics and daily class recap for admin dashboard."""

    recap_date: date
    face_metrics: FaceEvaluationMetrics
    chatbot_metrics: ChatbotEvaluationMetrics
    class_recaps: list[ClassDailyRecap] = Field(default_factory=list)
    recent_face_logs: list[FaceRecognitionLogItem] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# School Rules, Holidays, Substitutions, Unlock Requests & Audit Log Schemas
# ---------------------------------------------------------------------------


_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class SchoolRulesSettingsResponse(BaseModel):
    """School operating rules configured by Admin and stored in system_settings."""

    school_active_days: list[int] = Field(default_factory=lambda: [1, 2, 3, 4, 5, 6])
    gate_in_start_time: str = "05:00"
    gate_in_end_time: str = "08:00"
    enable_gate_out: bool = False
    enforce_schedule_time_window: bool = True
    unlock_window_minutes: int = 120
    alfa_count_mode: Literal["daily", "subject"] = "daily"
    alfa_warning_thresholds: list[int] = Field(default_factory=lambda: [3, 5])
    daily_reconcile_time: str = "15:00"


class SchoolRulesSettingsUpdateRequest(BaseModel):
    """Update payload for school operating rules."""

    school_active_days: list[int] | None = None
    gate_in_start_time: str | None = None
    gate_in_end_time: str | None = None
    enable_gate_out: bool | None = None
    enforce_schedule_time_window: bool | None = None
    unlock_window_minutes: int | None = Field(default=None, ge=15, le=1440)
    alfa_count_mode: Literal["daily", "subject"] | None = None
    alfa_warning_thresholds: list[int] | None = None
    daily_reconcile_time: str | None = None

    @field_validator("school_active_days")
    @classmethod
    def validate_active_days(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        cleaned = sorted({int(d) for d in value if 1 <= int(d) <= 7})
        if not cleaned:
            raise ValueError("Minimal satu hari sekolah aktif (1-7) harus dipilih.")
        return cleaned

    @field_validator("gate_in_start_time", "gate_in_end_time", "daily_reconcile_time")
    @classmethod
    def validate_hhmm(cls, value: str | None) -> str | None:
        if value is None:
            return None
        trimmed = value.strip()
        if not _HHMM_RE.fullmatch(trimmed):
            raise ValueError("Format waktu harus HH:MM (contoh 05:00 atau 15:00).")
        return trimmed

    @field_validator("alfa_warning_thresholds")
    @classmethod
    def validate_thresholds(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        cleaned = sorted({int(n) for n in value if int(n) >= 1})
        if not cleaned:
            raise ValueError("Ambang batas peringatan alfa minimal berisi satu angka >= 1.")
        return cleaned

    @model_validator(mode="after")
    def validate_gate_window(self) -> "SchoolRulesSettingsUpdateRequest":
        if (
            self.gate_in_start_time is not None
            and self.gate_in_end_time is not None
            and self.gate_in_end_time <= self.gate_in_start_time
        ):
            raise ValueError(
                f"Jam tutup gerbang ({self.gate_in_end_time} WIB) harus lebih lambat "
                f"dari jam buka gerbang ({self.gate_in_start_time} WIB)."
            )
        return self


class SchoolHolidayCreate(BaseModel):
    """Payload to register a school holiday / non-instructional date."""

    holiday_date: date
    title: str = Field(..., min_length=1, max_length=255)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("title")
    @classmethod
    def validate_title(cls, value: str) -> str:
        return _strip_required_text(value, "Nama hari libur")

    @field_validator("description")
    @classmethod
    def normalize_desc(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class SchoolHolidayResponse(BaseModel):
    """School holiday item."""

    id: str
    holiday_date: date
    title: str
    description: str | None = None
    created_at: UtcDateTime


class ScheduleSubstitutionCreate(BaseModel):
    """Payload to assign a daily substitute teacher (inval) for a weekly schedule."""

    schedule_id: str = Field(..., min_length=1)
    substitute_teacher_id: str = Field(..., min_length=1)
    sub_date: date
    note: str | None = Field(default=None, max_length=500)

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class ScheduleSubstitutionResponse(BaseModel):
    """Daily substitute teacher assignment with class, subject, and teacher names."""

    id: str
    schedule_id: str
    class_id: str
    class_name: str
    subject_name: str
    sub_date: date
    start_time: time
    end_time: time
    original_teacher_id: str
    original_teacher_name: str
    substitute_teacher_id: str
    substitute_teacher_name: str
    note: str | None = None
    created_at: UtcDateTime


class SessionUnlockRequestCreate(BaseModel):
    """Teacher request to unlock a closed or missed schedule session."""

    session_id: str | None = None
    schedule_id: str | None = None
    session_date: date | None = None
    reason: str = Field(..., min_length=3, max_length=1000)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        stripped = _strip_required_text(value, "Alasan buka kunci")
        if len(stripped) < 3:
            raise ValueError("Alasan buka kunci minimal 3 karakter.")
        return stripped

    @model_validator(mode="after")
    def validate_target(self) -> "SessionUnlockRequestCreate":
        if not self.session_id and not self.schedule_id:
            raise ValueError("Wajib menyertakan session_id atau schedule_id.")
        return self


class SessionUnlockReviewRequest(BaseModel):
    """Admin decision on a teacher's unlock request."""

    decision: Literal["approved", "rejected"]
    admin_note: str | None = Field(default=None, max_length=500)
    unlock_minutes: int | None = Field(default=None, ge=15, le=1440)

    @field_validator("admin_note")
    @classmethod
    def normalize_admin_note(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class SessionUnlockRequestResponse(BaseModel):
    """Unlock request item enriched for Admin & Teacher views."""

    id: str
    session_id: str | None = None
    schedule_id: str | None = None
    class_name: str | None = None
    subject_name: str | None = None
    session_date: date
    teacher_id: str
    teacher_name: str
    reason: str
    status: str
    reviewed_by: str | None = None
    reviewed_by_name: str | None = None
    reviewed_at: UtcDateTime | None = None
    admin_note: str | None = None
    unlock_expires_at: UtcDateTime | None = None
    created_at: UtcDateTime


class SessionAuditLogResponse(BaseModel):
    """Audit trail item showing who requested/approved/modified a session and why."""

    id: str
    session_id: str | None = None
    schedule_id: str | None = None
    class_name: str | None = None
    subject_name: str | None = None
    actor_user_id: str | None = None
    actor_name: str
    actor_role: str
    action: str
    reason: str | None = None
    target_student_id: str | None = None
    target_student_name: str | None = None
    before_status: str | None = None
    after_status: str | None = None
    created_at: UtcDateTime


class DailyReconcileResultResponse(BaseModel):
    """Summary returned after running end-of-day attendance evaluation & WA alerts."""

    target_date: date
    skipped_reason: str | None = None
    auto_closed_sessions: int = 0
    absent_alerts_sent: int = 0
    missed_gate_alerts_sent: int = 0
    alfa_warning_alerts_sent: int = 0


# ---------------------------------------------------------------------------
# Academic Semesters, Promotion Maintenance, CSV Import & Semester Matrix Recap
# ---------------------------------------------------------------------------


class AcademicSemesterCreate(BaseModel):
    """Payload to register a new academic semester."""

    name: str = Field(..., min_length=1, max_length=120)
    academic_year: str = Field(..., min_length=4, max_length=20)
    term: Literal["ganjil", "genap"]
    start_date: date
    end_date: date
    is_active: bool = False

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _strip_required_text(value, "Nama semester")

    @field_validator("academic_year")
    @classmethod
    def validate_academic_year(cls, value: str) -> str:
        return _strip_required_text(value, "Tahun ajaran")

    @model_validator(mode="after")
    def validate_dates(self) -> "AcademicSemesterCreate":
        if self.end_date < self.start_date:
            raise ValueError("Tanggal selesai semester tidak boleh lebih awal dari tanggal mulai.")
        return self


class AcademicSemesterUpdate(BaseModel):
    """Payload to edit an existing academic semester."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    academic_year: str | None = Field(default=None, min_length=4, max_length=20)
    term: Literal["ganjil", "genap"] | None = None
    start_date: date | None = None
    end_date: date | None = None
    is_active: bool | None = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Nama semester")

    @field_validator("academic_year")
    @classmethod
    def validate_academic_year(cls, value: str | None) -> str | None:
        return _strip_optional_text(value, "Tahun ajaran")


class AcademicSemesterActivateRequest(BaseModel):
    """Options when switching the active school semester."""

    reset_alfa_counters: bool = False


class AcademicSemesterResponse(BaseModel):
    """Academic semester metadata."""

    id: str
    name: str
    academic_year: str
    term: str
    start_date: date
    end_date: date
    is_active: bool
    created_at: UtcDateTime


class ClassPromotionMappingItem(BaseModel):
    """Mapping rule for one source class during odd-semester promotion."""

    source_class_id: str = Field(..., min_length=1)
    action: Literal["promote", "graduate", "keep"]
    target_class_id: str | None = None
    exclude_student_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_mapping(self) -> "ClassPromotionMappingItem":
        if self.action == "promote":
            if not self.target_class_id or not self.target_class_id.strip():
                raise ValueError("Kelas tujuan wajib dipilih saat aksi adalah naik kelas.")
            if self.target_class_id == self.source_class_id:
                raise ValueError("Kelas tujuan tidak boleh sama dengan kelas asal.")
        return self


class SemesterPromotionRequest(BaseModel):
    """Request payload for previewing or executing odd-semester class promotion."""

    source_semester_id: str | None = None
    target_semester_id: str = Field(..., min_length=1)
    reset_alfa_counters: bool = True
    mappings: list[ClassPromotionMappingItem] = Field(..., min_length=1)


class ClassPromotionSummaryItem(BaseModel):
    """Per-class breakdown of promotion/graduation impact."""

    source_class_id: str
    source_class_name: str
    action: str
    target_class_id: str | None = None
    target_class_name: str | None = None
    promoted_count: int = 0
    graduated_count: int = 0
    retained_count: int = 0


class SemesterPromotionResultResponse(BaseModel):
    """Summary returned by promotion preview or execute endpoints."""

    executed: bool
    target_semester_id: str
    target_semester_name: str
    total_promoted: int = 0
    total_graduated: int = 0
    total_retained: int = 0
    alfa_counters_reset: bool = False
    class_summaries: list[ClassPromotionSummaryItem] = Field(default_factory=list)


class StudentCsvImportRowError(BaseModel):
    """Row-level validation error during bulk CSV student import."""

    row_number: int
    nis: str | None = None
    student_name: str | None = None
    error: str


class StudentCsvImportResponse(BaseModel):
    """Result returned by dry-run preview or actual execution of CSV student import."""

    dry_run: bool
    total_rows: int
    valid_count: int
    created_students_count: int = 0
    created_parents_count: int = 0
    reused_parents_count: int = 0
    errors: list[StudentCsvImportRowError] = Field(default_factory=list)


class TeacherRecapCourseItem(BaseModel):
    """Distinct (class, subject) combination taught by a teacher."""

    class_id: str
    class_name: str
    subject_name: str


class SemesterRecapMeetingItem(BaseModel):
    """Single class meeting column in the 1-semester attendance matrix."""

    session_id: str
    session_date: date
    label: str
    teacher_name: str | None = None


class SemesterRecapStudentRow(BaseModel):
    """One student row (sorted A-Z) in the 1-semester attendance matrix."""

    no: int
    student_id: str
    nis: str
    student_name: str
    class_name: str
    statuses: list[str] = Field(default_factory=list)
    total_meetings: int = 0
    present_count: int = 0
    late_count: int = 0
    permit_count: int = 0
    sick_count: int = 0
    absent_count: int = 0
    attendance_rate: float = 0.0


class SemesterRecapResponse(BaseModel):
    """Complete 1-semester matrix recap for a class and subject."""

    semester_id: str | None = None
    semester_name: str
    start_date: date
    end_date: date
    class_id: str
    class_name: str
    subject_name: str
    teacher_name: str | None = None
    meetings: list[SemesterRecapMeetingItem] = Field(default_factory=list)
    rows: list[SemesterRecapStudentRow] = Field(default_factory=list)
