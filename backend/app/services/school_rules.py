from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
import json
import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Attendance,
    AttendanceSession,
    DailyParentAlertLog,
    LeaveRequest,
    Parent,
    Schedule,
    ScheduleSubstitution,
    SchoolClass,
    SchoolHoliday,
    SessionAuditLog,
    Student,
    SystemSetting,
    User,
)
from app.providers.whatsapp import (
    WhatsAppProvider,
    build_alfa_warning_wa_message,
    build_daily_absent_wa_message,
    build_missed_gate_wa_message,
)
from app.schemas import SchoolRulesSettingsResponse, SchoolRulesSettingsUpdateRequest

logger = logging.getLogger(__name__)

WIB = timezone(timedelta(hours=7))

SETTING_SCHOOL_ACTIVE_DAYS = "school_active_days"
SETTING_GATE_IN_START = "gate_in_start_time"
SETTING_GATE_IN_END = "gate_in_end_time"
SETTING_ENABLE_GATE_OUT = "enable_gate_out"
SETTING_ENFORCE_SCHEDULE_WINDOW = "enforce_schedule_time_window"
SETTING_UNLOCK_WINDOW_MINUTES = "unlock_window_minutes"
SETTING_ALFA_COUNT_MODE = "alfa_count_mode"
SETTING_ALFA_THRESHOLDS = "alfa_warning_thresholds"
SETTING_DAILY_RECONCILE_TIME = "daily_reconcile_time"


def wib_now() -> datetime:
    """Return the current datetime in Asia/Jakarta (UTC+7)."""
    return datetime.now(WIB)


def utc_now() -> datetime:
    """Return the current UTC datetime."""
    return datetime.now(timezone.utc)


def parse_hhmm(value: str, fallback: time = time(8, 0)) -> time:
    """Parse an `HH:MM` string into a naive `datetime.time`."""
    try:
        parts = value.strip().split(":")
        return time(hour=int(parts[0]), minute=int(parts[1]))
    except (ValueError, IndexError, AttributeError):
        return fallback


def compute_week_date_for_day(reference_date: date, target_day_of_week: int) -> date:
    """Return the date in `reference_date`'s ISO week matching `target_day_of_week` (1..7)."""
    delta_days = target_day_of_week - reference_date.isoweekday()
    return reference_date + timedelta(days=delta_days)


@dataclass(frozen=True, slots=True)
class SchoolRulesConfig:
    """Typed runtime school rules loaded from `system_settings`."""

    school_active_days: tuple[int, ...] = (1, 2, 3, 4, 5, 6)
    gate_in_start_time: str = "05:00"
    gate_in_end_time: str = "08:00"
    enable_gate_out: bool = False
    enforce_schedule_time_window: bool = True
    unlock_window_minutes: int = 120
    alfa_count_mode: str = "daily"
    alfa_warning_thresholds: tuple[int, ...] = (3, 5)
    daily_reconcile_time: str = "15:00"

    @property
    def gate_start(self) -> time:
        return parse_hhmm(self.gate_in_start_time, time(5, 0))

    @property
    def gate_end(self) -> time:
        return parse_hhmm(self.gate_in_end_time, time(8, 0))

    @property
    def reconcile_time(self) -> time:
        return parse_hhmm(self.daily_reconcile_time, time(15, 0))

    def to_response(self) -> SchoolRulesSettingsResponse:
        mode = "subject" if self.alfa_count_mode == "subject" else "daily"
        return SchoolRulesSettingsResponse(
            school_active_days=list(self.school_active_days),
            gate_in_start_time=self.gate_in_start_time,
            gate_in_end_time=self.gate_in_end_time,
            enable_gate_out=self.enable_gate_out,
            enforce_schedule_time_window=self.enforce_schedule_time_window,
            unlock_window_minutes=self.unlock_window_minutes,
            alfa_count_mode=mode,
            alfa_warning_thresholds=list(self.alfa_warning_thresholds),
            daily_reconcile_time=self.daily_reconcile_time,
        )


def _parse_int_list(raw: str | None, default: tuple[int, ...], *, min_v: int, max_v: int) -> tuple[int, ...]:
    if not raw:
        return default
    try:
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            return default
        values = tuple(sorted({int(x) for x in parsed if min_v <= int(x) <= max_v}))
        return values or default
    except (ValueError, TypeError):
        return default


async def _upsert_setting(db: AsyncSession, key: str, value: str) -> None:
    row = await db.get(SystemSetting, key)
    if row is None:
        db.add(SystemSetting(key=key, value=value))
    else:
        row.value = value


async def get_school_rules(db: AsyncSession) -> SchoolRulesConfig:
    """Load school operating rules from `system_settings`, falling back to defaults."""
    keys = (
        SETTING_SCHOOL_ACTIVE_DAYS,
        SETTING_GATE_IN_START,
        SETTING_GATE_IN_END,
        SETTING_ENABLE_GATE_OUT,
        SETTING_ENFORCE_SCHEDULE_WINDOW,
        SETTING_UNLOCK_WINDOW_MINUTES,
        SETTING_ALFA_COUNT_MODE,
        SETTING_ALFA_THRESHOLDS,
        SETTING_DAILY_RECONCILE_TIME,
    )
    rows = (
        await db.scalars(select(SystemSetting).where(SystemSetting.key.in_(keys)))
    ).all()
    kv = {row.key: row.value for row in rows}

    active_days = _parse_int_list(
        kv.get(SETTING_SCHOOL_ACTIVE_DAYS),
        (1, 2, 3, 4, 5, 6),
        min_v=1,
        max_v=7,
    )
    thresholds = _parse_int_list(
        kv.get(SETTING_ALFA_THRESHOLDS),
        (3, 5),
        min_v=1,
        max_v=365,
    )
    gate_start = kv.get(SETTING_GATE_IN_START, "05:00")
    gate_end = kv.get(SETTING_GATE_IN_END, "08:00")
    reconcile_time = kv.get(SETTING_DAILY_RECONCILE_TIME, "15:00")

    enable_gate_out = kv.get(SETTING_ENABLE_GATE_OUT, "false").strip().lower() == "true"
    enforce_window = (
        kv.get(SETTING_ENFORCE_SCHEDULE_WINDOW, "true").strip().lower() != "false"
    )
    try:
        unlock_minutes = max(15, min(1440, int(kv.get(SETTING_UNLOCK_WINDOW_MINUTES, "120"))))
    except ValueError:
        unlock_minutes = 120
    alfa_mode = kv.get(SETTING_ALFA_COUNT_MODE, "daily").strip().lower()
    if alfa_mode not in {"daily", "subject"}:
        alfa_mode = "daily"

    return SchoolRulesConfig(
        school_active_days=active_days,
        gate_in_start_time=gate_start,
        gate_in_end_time=gate_end,
        enable_gate_out=enable_gate_out,
        enforce_schedule_time_window=enforce_window,
        unlock_window_minutes=unlock_minutes,
        alfa_count_mode=alfa_mode,
        alfa_warning_thresholds=thresholds,
        daily_reconcile_time=reconcile_time,
    )


async def save_school_rules(
    db: AsyncSession,
    payload: SchoolRulesSettingsUpdateRequest,
) -> SchoolRulesConfig:
    """Persist partial updates to school rules in `system_settings`."""
    current = await get_school_rules(db)
    if payload.school_active_days is not None:
        await _upsert_setting(db, SETTING_SCHOOL_ACTIVE_DAYS, json.dumps(payload.school_active_days))
    if payload.gate_in_start_time is not None:
        await _upsert_setting(db, SETTING_GATE_IN_START, payload.gate_in_start_time)
    if payload.gate_in_end_time is not None:
        await _upsert_setting(db, SETTING_GATE_IN_END, payload.gate_in_end_time)
    if payload.enable_gate_out is not None:
        await _upsert_setting(
            db, SETTING_ENABLE_GATE_OUT, "true" if payload.enable_gate_out else "false"
        )
    if payload.enforce_schedule_time_window is not None:
        await _upsert_setting(
            db,
            SETTING_ENFORCE_SCHEDULE_WINDOW,
            "true" if payload.enforce_schedule_time_window else "false",
        )
    if payload.unlock_window_minutes is not None:
        await _upsert_setting(
            db, SETTING_UNLOCK_WINDOW_MINUTES, str(payload.unlock_window_minutes)
        )
    if payload.alfa_count_mode is not None:
        await _upsert_setting(db, SETTING_ALFA_COUNT_MODE, payload.alfa_count_mode)
    if payload.alfa_warning_thresholds is not None:
        await _upsert_setting(
            db, SETTING_ALFA_THRESHOLDS, json.dumps(payload.alfa_warning_thresholds)
        )
    if payload.daily_reconcile_time is not None:
        await _upsert_setting(db, SETTING_DAILY_RECONCILE_TIME, payload.daily_reconcile_time)

    # Validate merged gate window
    merged_start = payload.gate_in_start_time or current.gate_in_start_time
    merged_end = payload.gate_in_end_time or current.gate_in_end_time
    if merged_end <= merged_start:
        raise ValueError(
            f"Jam tutup gerbang ({merged_end} WIB) harus lebih lambat "
            f"dari jam buka gerbang ({merged_start} WIB)."
        )

    await db.commit()
    return await get_school_rules(db)


async def get_holiday_for_date(db: AsyncSession, target_date: date) -> SchoolHoliday | None:
    """Return matching SchoolHoliday row if `target_date` is marked as a holiday."""
    return await db.scalar(
        select(SchoolHoliday).where(SchoolHoliday.holiday_date == target_date).limit(1)
    )


async def get_substitutions_for_date(
    db: AsyncSession,
    target_date: date,
) -> dict[str, ScheduleSubstitution]:
    """Return mapping `schedule_id -> ScheduleSubstitution` for `target_date`."""
    rows = (
        await db.scalars(
            select(ScheduleSubstitution).where(ScheduleSubstitution.sub_date == target_date)
        )
    ).all()
    return {row.schedule_id: row for row in rows}


async def record_audit_log(
    db: AsyncSession,
    *,
    session_id: str | None = None,
    schedule_id: str | None = None,
    actor_user_id: str | None = None,
    actor_name: str,
    actor_role: str,
    action: str,
    reason: str | None = None,
    target_student_id: str | None = None,
    target_student_name: str | None = None,
    before_status: str | None = None,
    after_status: str | None = None,
) -> SessionAuditLog:
    """Append an immutable audit log entry for session unlock or manual modifications."""
    entry = SessionAuditLog(
        session_id=session_id,
        schedule_id=schedule_id,
        actor_user_id=actor_user_id,
        actor_name=actor_name,
        actor_role=actor_role,
        action=action,
        reason=reason,
        target_student_id=target_student_id,
        target_student_name=target_student_name,
        before_status=before_status,
        after_status=after_status,
    )
    db.add(entry)
    return entry


async def _approved_leaves_map(
    db: AsyncSession,
    target_date: date,
    student_ids: list[str],
) -> dict[str, LeaveRequest]:
    if not student_ids:
        return {}
    rows = (
        await db.scalars(
            select(LeaveRequest)
            .where(
                LeaveRequest.status == "approved",
                LeaveRequest.start_date <= target_date,
                LeaveRequest.end_date >= target_date,
                LeaveRequest.student_id.in_(student_ids),
            )
            .order_by(
                LeaveRequest.verified_at.desc().nullslast(),
                LeaveRequest.created_at.desc(),
            )
        )
    ).all()
    result: dict[str, LeaveRequest] = {}
    for item in rows:
        if item.student_id not in result:
            result[item.student_id] = item
    return result


async def auto_close_expired_sessions(
    db: AsyncSession,
    *,
    now_wib_dt: datetime | None = None,
) -> int:
    """Auto-close open sessions whose schedule/gate window or admin unlock window has expired."""
    current_wib = now_wib_dt or wib_now()
    current_utc = utc_now()
    today_date = current_wib.date()
    current_time = current_wib.time()
    rules = await get_school_rules(db)

    open_sessions = (
        await db.execute(
            select(AttendanceSession, Schedule)
            .outerjoin(Schedule, AttendanceSession.schedule_id == Schedule.id)
            .where(AttendanceSession.status == "open")
        )
    ).all()

    closed_count = 0
    for session_row, schedule in open_sessions:
        should_close = False
        close_reason = "Sesi ditutup otomatis karena batas waktu selesai."

        # If admin unlocked this session temporarily, honor `unlocked_until` first.
        if session_row.unlocked_until is not None:
            unlock_exp = (
                session_row.unlocked_until.replace(tzinfo=timezone.utc)
                if session_row.unlocked_until.tzinfo is None
                else session_row.unlocked_until
            )
            if current_utc >= unlock_exp:
                should_close = True
                close_reason = "Batas waktu buka kunci admin telah berakhir."
            else:
                continue
        elif session_row.session_type == "gate_in":
            if session_row.session_date < today_date or (
                session_row.session_date == today_date and current_time > rules.gate_end
            ):
                should_close = True
                close_reason = f"Sesi gerbang masuk ditutup otomatis melewati pukul {rules.gate_in_end_time} WIB."
        elif session_row.session_type == "subject" and schedule is not None:
            if rules.enforce_schedule_time_window and (
                session_row.session_date < today_date
                or (session_row.session_date == today_date and current_time > schedule.end_time)
            ):
                should_close = True
                close_reason = f"Sesi mata pelajaran ditutup otomatis setelah pukul {schedule.end_time.strftime('%H:%M')} WIB."

        if not should_close:
            continue

        if session_row.session_type == "subject":
            active_stmt = select(Student.id).where(Student.is_active.is_(True))
            if session_row.class_id is not None:
                active_stmt = active_stmt.where(Student.class_id == session_row.class_id)
            active_ids = list((await db.scalars(active_stmt)).all())
            recorded_ids = set(
                (
                    await db.scalars(
                        select(Attendance.student_id).where(
                            Attendance.session_id == session_row.id
                        )
                    )
                ).all()
            )
            unrecorded = [sid for sid in active_ids if sid not in recorded_ids]
            if unrecorded:
                leaves_map = await _approved_leaves_map(
                    db, session_row.session_date, unrecorded
                )
                for sid in unrecorded:
                    lr = leaves_map.get(sid)
                    att_status = lr.request_type if lr is not None else "absent"
                    att_method = "leave_approved" if lr is not None else "manual_teacher"
                    try:
                        async with db.begin_nested():
                            db.add(
                                Attendance(
                                    session_id=session_row.id,
                                    student_id=sid,
                                    status=att_status,
                                    verification_method=att_method,
                                    scanned_at=None,
                                    similarity_score=None,
                                    wa_status="skipped",
                                    wa_notified_at=None,
                                )
                            )
                            await db.flush()
                    except IntegrityError:
                        continue

        session_row.status = "closed"
        session_row.closed_at = current_utc
        await record_audit_log(
            db,
            session_id=session_row.id,
            schedule_id=session_row.schedule_id,
            actor_user_id=None,
            actor_name="Sistem Otomatis",
            actor_role="system",
            action="auto_closed",
            reason=close_reason,
            before_status="open",
            after_status="closed",
        )
        closed_count += 1

    if closed_count > 0:
        await db.commit()
    return closed_count


async def compute_student_alfa_count(
    db: AsyncSession,
    student_id: str,
    mode: str,
) -> int:
    """Compute cumulative alfa count for a student in `daily` or `subject` mode."""
    if mode == "subject":
        cnt = await db.scalar(
            select(func.count(Attendance.id))
            .join(AttendanceSession, Attendance.session_id == AttendanceSession.id)
            .where(
                Attendance.student_id == student_id,
                Attendance.status == "absent",
                AttendanceSession.session_type == "subject",
            )
        )
        return int(cnt or 0)

    # `daily` mode: count distinct dates where student has an `absent` record AND
    # no `present` / `late` / `permit` / `sick` record on that date.
    rows = (
        await db.execute(
            select(AttendanceSession.session_date, Attendance.status)
            .join(AttendanceSession, Attendance.session_id == AttendanceSession.id)
            .where(Attendance.student_id == student_id)
        )
    ).all()
    statuses_by_date: dict[date, set[str]] = {}
    for s_date, att_status in rows:
        statuses_by_date.setdefault(s_date, set()).add(att_status)

    daily_alfa = 0
    for statuses in statuses_by_date.values():
        if "absent" in statuses and not (statuses & {"present", "late", "permit", "sick"}):
            daily_alfa += 1
    return daily_alfa


async def _already_sent_daily_alert(
    db: AsyncSession,
    student_id: str,
    alert_date: date,
    alert_type: str,
) -> bool:
    existing = await db.scalar(
        select(DailyParentAlertLog.id).where(
            DailyParentAlertLog.student_id == student_id,
            DailyParentAlertLog.alert_date == alert_date,
            DailyParentAlertLog.alert_type == alert_type,
        )
    )
    return existing is not None


async def _send_and_log_daily_alert(
    db: AsyncSession,
    whatsapp_provider: WhatsAppProvider,
    *,
    student: Student,
    parent_phone_wa: str,
    alert_date: date,
    alert_type: str,
    message_text: str,
) -> bool:
    sent = False
    try:
        sent = await whatsapp_provider.send_message(parent_phone_wa, message_text)
    except Exception as exc:
        logger.warning(
            "Gagal kirim notifikasi harian (%s) ke %s: %s",
            alert_type,
            parent_phone_wa,
            exc,
        )
    try:
        async with db.begin_nested():
            db.add(
                DailyParentAlertLog(
                    student_id=student.id,
                    alert_date=alert_date,
                    alert_type=alert_type,
                    message_preview=message_text,
                    wa_sent=bool(sent),
                )
            )
            await db.flush()
    except IntegrityError:
        return False
    return bool(sent)


async def run_daily_end_of_day_notifications(
    db: AsyncSession,
    whatsapp_provider: WhatsAppProvider,
    *,
    target_date: date | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Run end-of-day attendance evaluation (Poin 8) and alfa escalation alerts (Poin 6)."""
    now_wib_dt = wib_now()
    eval_date = target_date or now_wib_dt.date()
    rules = await get_school_rules(db)

    auto_closed = await auto_close_expired_sessions(db, now_wib_dt=now_wib_dt)

    if not force:
        if eval_date.isoweekday() not in rules.school_active_days:
            return {
                "target_date": eval_date,
                "skipped_reason": "Bukan hari sekolah aktif.",
                "auto_closed_sessions": auto_closed,
                "absent_alerts_sent": 0,
                "missed_gate_alerts_sent": 0,
                "alfa_warning_alerts_sent": 0,
            }
        holiday = await get_holiday_for_date(db, eval_date)
        if holiday is not None:
            return {
                "target_date": eval_date,
                "skipped_reason": f"Hari libur: {holiday.title}",
                "auto_closed_sessions": auto_closed,
                "absent_alerts_sent": 0,
                "missed_gate_alerts_sent": 0,
                "alfa_warning_alerts_sent": 0,
            }

    students_rows = (
        await db.execute(
            select(Student, SchoolClass.name.label("class_name"), Parent.phone_wa)
            .join(SchoolClass, Student.class_id == SchoolClass.id)
            .join(Parent, Student.parent_id == Parent.id)
            .where(Student.is_active.is_(True))
            .order_by(Student.name)
        )
    ).all()
    if not students_rows:
        return {
            "target_date": eval_date,
            "skipped_reason": None,
            "auto_closed_sessions": auto_closed,
            "absent_alerts_sent": 0,
            "missed_gate_alerts_sent": 0,
            "alfa_warning_alerts_sent": 0,
        }

    student_ids = [s.id for s, _, _ in students_rows]
    approved_leaves = await _approved_leaves_map(db, eval_date, student_ids)

    # Fetch all attendances on eval_date ordered chronologically by expected_start_time
    att_rows = (
        await db.execute(
            select(Attendance, AttendanceSession, Schedule.subject_name)
            .join(AttendanceSession, Attendance.session_id == AttendanceSession.id)
            .outerjoin(Schedule, AttendanceSession.schedule_id == Schedule.id)
            .where(
                AttendanceSession.session_date == eval_date,
                Attendance.student_id.in_(student_ids),
            )
            .order_by(
                AttendanceSession.expected_start_time.asc().nullslast(),
                AttendanceSession.opened_at.asc(),
            )
        )
    ).all()

    gate_status_by_student: dict[str, str] = {}
    subject_att_by_student: dict[str, list[tuple[str, str | None]]] = {}
    for att, sess, subj_name in att_rows:
        if sess.session_type == "gate_in":
            gate_status_by_student[att.student_id] = att.status
        elif sess.session_type == "subject":
            subject_att_by_student.setdefault(att.student_id, []).append((att.status, subj_name))

    date_str = eval_date.strftime("%d/%m/%Y")
    absent_alerts_sent = 0
    missed_gate_alerts_sent = 0
    alfa_warning_alerts_sent = 0
    mode_label = (
        "total hari tidak masuk"
        if rules.alfa_count_mode == "daily"
        else "total mata pelajaran"
    )

    for student, class_name, parent_phone_wa in students_rows:
        has_leave = student.id in approved_leaves
        gate_status = gate_status_by_student.get(student.id)
        subj_list = subject_att_by_student.get(student.id, [])
        scanned_gate = gate_status in {"present", "late"}
        has_any_class_presence = any(st in {"present", "late"} for st, _ in subj_list)

        first_present_subject: str | None = None
        if subj_list and subj_list[0][0] in {"present", "late"}:
            first_present_subject = subj_list[0][1]
        elif has_any_class_presence:
            for st, s_name in subj_list:
                if st in {"present", "late"}:
                    first_present_subject = s_name
                    break

        if not has_leave:
            if not scanned_gate and has_any_class_presence:
                if not await _already_sent_daily_alert(
                    db, student.id, eval_date, "missed_gate_present_in_class"
                ):
                    msg = build_missed_gate_wa_message(
                        student_name=student.name,
                        class_name=class_name,
                        target_date_str=date_str,
                        first_subject_name=first_present_subject,
                    )
                    if await _send_and_log_daily_alert(
                        db,
                        whatsapp_provider,
                        student=student,
                        parent_phone_wa=parent_phone_wa,
                        alert_date=eval_date,
                        alert_type="missed_gate_present_in_class",
                        message_text=msg,
                    ):
                        missed_gate_alerts_sent += 1
            elif not scanned_gate and not has_any_class_presence:
                if not await _already_sent_daily_alert(
                    db, student.id, eval_date, "no_attendance_today"
                ):
                    msg = build_daily_absent_wa_message(
                        student_name=student.name,
                        class_name=class_name,
                        target_date_str=date_str,
                    )
                    if await _send_and_log_daily_alert(
                        db,
                        whatsapp_provider,
                        student=student,
                        parent_phone_wa=parent_phone_wa,
                        alert_date=eval_date,
                        alert_type="no_attendance_today",
                        message_text=msg,
                    ):
                        absent_alerts_sent += 1

        # Poin 6: Alfa threshold warnings (e.g. SP1 at 3x, SP2 at 5x)
        total_alfa = await compute_student_alfa_count(db, student.id, rules.alfa_count_mode)
        matched_index = 0
        matched_threshold: int | None = None
        for idx, threshold_val in enumerate(rules.alfa_warning_thresholds, start=1):
            if total_alfa >= threshold_val and threshold_val > student.last_notified_alfa_count:
                matched_index = idx
                matched_threshold = threshold_val

        if matched_threshold is not None:
            alert_type = f"alfa_warning_{matched_threshold}"
            if not await _already_sent_daily_alert(db, student.id, eval_date, alert_type):
                msg = build_alfa_warning_wa_message(
                    student_name=student.name,
                    class_name=class_name,
                    total_alfa=total_alfa,
                    threshold_hit=matched_threshold,
                    warning_index=matched_index,
                    mode_label=mode_label,
                )
                sent = await _send_and_log_daily_alert(
                    db,
                    whatsapp_provider,
                    student=student,
                    parent_phone_wa=parent_phone_wa,
                    alert_date=eval_date,
                    alert_type=alert_type,
                    message_text=msg,
                )
                if sent:
                    student.last_notified_alfa_count = matched_threshold
                    alfa_warning_alerts_sent += 1

    await db.commit()
    return {
        "target_date": eval_date,
        "skipped_reason": None,
        "auto_closed_sessions": auto_closed,
        "absent_alerts_sent": absent_alerts_sent,
        "missed_gate_alerts_sent": missed_gate_alerts_sent,
        "alfa_warning_alerts_sent": alfa_warning_alerts_sent,
    }
