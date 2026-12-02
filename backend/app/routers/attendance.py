import asyncio
from datetime import date, datetime, time, timedelta, timezone
import logging
import time as time_perf
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.database import get_db
from app.models import (
    Attendance,
    AttendanceSession,
    FaceEmbedding,
    FaceRecognitionLog,
    LeaveRequest,
    Parent,
    Schedule,
    ScheduleSubstitution,
    SchoolClass,
    SessionUnlockRequest,
    Student,
    User,
)
from app.providers.face_engine import (
    EMBEDDING_DIM,
    MAX_FACE_IMAGE_BYTES,
    FaceEngine,
    FaceValidationError,
    cosine_similarity,
    get_face_engine,
    read_upload_bytes_limited,
)
from app.providers.whatsapp import (
    ATTENDANCE_STATUS_LABELS_ID,
    WhatsAppProvider,
    build_attendance_wa_message,
    get_whatsapp_provider,
)
from app.routers.admin import get_active_face_threshold
from app.routers.leaves import (
    _teacher_taught_dates_by_class,
    _teacher_teaches_class_in_range,
)
from app.schemas import (
    AttendanceScanResponse,
    AttendanceSessionCreate,
    AttendanceSessionDetailResponse,
    AttendanceSessionSummary,
    ManualAttendanceRequest,
    ManualAttendanceResponse,
    ResendWaResponse,
    ScheduleResponse,
    SemesterRecapResponse,
    SessionStudentAttendanceItem,
    SessionSummaryCounters,
    SessionUnlockRequestCreate,
    SessionUnlockRequestResponse,
    TeacherDashboardResponse,
    TeacherDashboardStats,
    TeacherRecapCourseItem,
)
from app.security import (
    AttemptRateLimiter,
    get_pin_rate_limiter,
    require_staff,
    require_teacher,
    verify_secret_async,
)
from app.services.face_index import FaceIndexCache, get_face_index_cache
from app.services.school_rules import (
    auto_close_expired_sessions,
    compute_week_date_for_day,
    get_holiday_for_date,
    get_school_rules,
    get_substitutions_for_date,
    record_audit_log,
)
from app.services.semester_recap import (
    build_semester_recap,
    list_teacher_recap_courses,
    render_semester_recap_csv,
)
from app.services.wa_queue import (
    AttendanceWaJob,
    WhatsAppNotificationQueue,
    get_wa_queue,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["attendance"])

WIB = timezone(timedelta(hours=7))
_SESSION_TYPE_LABELS: dict[str, str] = {
    "gate_in": "Gerbang Masuk",
    "gate_out": "Gerbang Pulang",
    "subject": "Sesi Mata Pelajaran",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _wib_now() -> datetime:
    return datetime.now(WIB)


def _format_wib_timestamp(dt: datetime | None) -> str:
    target = dt or _utc_now()
    if target.tzinfo is None:
        target = target.replace(tzinfo=timezone.utc)
    return target.astimezone(WIB).strftime("%d/%m/%Y %H:%M WIB")


def _build_session_label(session_type: str, subject_name: str | None) -> str:
    if subject_name:
        return f"Mata Pelajaran {subject_name}"
    return _SESSION_TYPE_LABELS.get(session_type, "Sesi Presensi")


def _resolve_scan_status(
    session_date: date,
    expected_start_time: time | None,
    late_tolerance_minutes: int,
    scan_dt_utc: datetime,
    session_type: str = "subject",
) -> str:
    if session_type == "gate_out" or expected_start_time is None:
        return "present"
    target_dt = (
        scan_dt_utc
        if scan_dt_utc.tzinfo is not None
        else scan_dt_utc.replace(tzinfo=timezone.utc)
    )
    scan_wib = target_dt.astimezone(WIB)
    deadline = datetime.combine(
        session_date,
        expected_start_time,
        tzinfo=WIB,
    ) + timedelta(minutes=late_tolerance_minutes)
    return "late" if scan_wib > deadline else "present"


async def _get_approved_leaves_for_students(
    db: AsyncSession,
    session_date: date,
    student_ids: list[str],
) -> dict[str, LeaveRequest]:
    """Return latest approved LeaveRequest per student covering `session_date`."""
    if not student_ids:
        return {}
    leaves = (
        await db.scalars(
            select(LeaveRequest)
            .where(
                LeaveRequest.status == "approved",
                LeaveRequest.start_date <= session_date,
                LeaveRequest.end_date >= session_date,
                LeaveRequest.student_id.in_(student_ids),
            )
            .order_by(
                LeaveRequest.verified_at.desc().nullslast(),
                LeaveRequest.created_at.desc(),
            )
        )
    ).all()
    latest_by_student: dict[str, LeaveRequest] = {}
    for lr in leaves:
        if lr.student_id not in latest_by_student:
            latest_by_student[lr.student_id] = lr
    return latest_by_student


def _compute_counters(
    items: list[SessionStudentAttendanceItem],
    total_students: int | None = None,
) -> SessionSummaryCounters:
    counts: dict[str, int] = {
        "present": 0,
        "late": 0,
        "permit": 0,
        "sick": 0,
        "absent": 0,
        "unrecorded": 0,
    }
    for item in items:
        if item.status in counts:
            counts[item.status] += 1

    recorded = (
        counts["present"]
        + counts["late"]
        + counts["permit"]
        + counts["sick"]
        + counts["absent"]
    )
    resolved_total = len(items) if total_students is None else total_students
    return SessionSummaryCounters(
        total_students=resolved_total,
        present_count=counts["present"],
        late_count=counts["late"],
        permit_count=counts["permit"],
        sick_count=counts["sick"],
        absent_count=counts["absent"],
        unrecorded_count=counts["unrecorded"],
        recorded_count=recorded,
    )


async def _get_session_with_meta(
    db: AsyncSession,
    session_id: str,
) -> tuple[AttendanceSession, str | None, str | None, str | None]:
    stmt = (
        select(
            AttendanceSession,
            SchoolClass.name.label("class_name"),
            User.name.label("teacher_name"),
            Schedule.subject_name.label("subject_name"),
        )
        .join(User, AttendanceSession.teacher_id == User.id)
        .outerjoin(SchoolClass, AttendanceSession.class_id == SchoolClass.id)
        .outerjoin(Schedule, AttendanceSession.schedule_id == Schedule.id)
        .where(AttendanceSession.id == session_id)
    )
    row = (await db.execute(stmt)).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sesi presensi tidak ditemukan.",
        )
    return row[0], row[1], row[2], row[3]


def _to_student_attendance_item(
    student: Student,
    class_name: str,
    parent_phone_wa: str,
    attendance: Attendance | None = None,
) -> SessionStudentAttendanceItem:
    return SessionStudentAttendanceItem(
        student_id=student.id,
        nis=student.nis,
        student_name=student.name,
        class_id=student.class_id,
        class_name=class_name,
        parent_phone_wa=parent_phone_wa,
        attendance_id=attendance.id if attendance is not None else None,
        status=attendance.status if attendance is not None else "unrecorded",
        verification_method=attendance.verification_method if attendance is not None else None,
        scanned_at=attendance.scanned_at if attendance is not None else None,
        similarity_score=attendance.similarity_score if attendance is not None else None,
        wa_status=attendance.wa_status if attendance is not None else None,
        wa_notified_at=attendance.wa_notified_at if attendance is not None else None,
    )


async def _build_session_detail(
    db: AsyncSession,
    session_id: str,
) -> AttendanceSessionDetailResponse:
    session_row, class_name, teacher_name, subject_name = await _get_session_with_meta(
        db, session_id
    )

    attendance_stmt = (
        select(
            Attendance,
            Student,
            SchoolClass.name.label("student_class_name"),
            Parent.phone_wa.label("parent_phone_wa"),
        )
        .join(Student, Attendance.student_id == Student.id)
        .join(SchoolClass, Student.class_id == SchoolClass.id)
        .join(Parent, Student.parent_id == Parent.id)
        .where(Attendance.session_id == session_row.id)
        .order_by(func.lower(Student.name).asc(), Student.nis.asc())
    )
    attendance_rows = (await db.execute(attendance_stmt)).all()
    attendance_by_student: dict[
        str, tuple[Attendance, Student, str, str]
    ] = {
        student.id: (attendance, student, s_class_name, phone_wa)
        for attendance, student, s_class_name, phone_wa in attendance_rows
    }

    roster_stmt = (
        select(
            Student,
            SchoolClass.name.label("student_class_name"),
            Parent.phone_wa.label("parent_phone_wa"),
        )
        .join(SchoolClass, Student.class_id == SchoolClass.id)
        .join(Parent, Student.parent_id == Parent.id)
        .where(Student.is_active.is_(True))
        .order_by(func.lower(Student.name).asc(), Student.nis.asc())
    )
    if session_row.class_id is not None:
        roster_stmt = roster_stmt.where(Student.class_id == session_row.class_id)

    roster_rows = (await db.execute(roster_stmt)).all()
    items: list[SessionStudentAttendanceItem] = []
    seen_ids: set[str] = set()
    for student, s_class_name, phone_wa in roster_rows:
        seen_ids.add(student.id)
        rec = attendance_by_student.get(student.id)
        items.append(
            _to_student_attendance_item(
                student,
                s_class_name,
                phone_wa,
                attendance=rec[0] if rec is not None else None,
            )
        )

    # Include any already-recorded students even if moved or deactivated later
    for student_id, (att, student, s_class_name, phone_wa) in attendance_by_student.items():
        if student_id in seen_ids:
            continue
        items.append(
            _to_student_attendance_item(
                student,
                s_class_name,
                phone_wa,
                attendance=att,
            )
        )

    # Guarantee deterministic A-Z alphabetical order regardless of capitalization or merged records
    items.sort(key=lambda item: (item.student_name.casefold(), item.nis))

    sched_end_time: time | None = None
    if session_row.schedule_id is not None:
        sched_row = await db.get(Schedule, session_row.schedule_id)
        if sched_row is not None:
            sched_end_time = sched_row.end_time
    elif session_row.session_type == "gate_in":
        sched_end_time = (await get_school_rules(db)).gate_end

    summary = _compute_counters(items)
    return AttendanceSessionDetailResponse(
        id=session_row.id,
        class_id=session_row.class_id,
        class_name=class_name,
        teacher_id=session_row.teacher_id,
        teacher_name=teacher_name,
        schedule_id=session_row.schedule_id,
        subject_name=subject_name,
        session_type=session_row.session_type,
        session_date=session_row.session_date,
        expected_start_time=session_row.expected_start_time,
        end_time=sched_end_time,
        late_tolerance_minutes=session_row.late_tolerance_minutes,
        opened_at=session_row.opened_at,
        closed_at=session_row.closed_at,
        unlocked_until=session_row.unlocked_until,
        status=session_row.status,
        total_students=summary.total_students,
        present_count=summary.present_count,
        late_count=summary.late_count,
        permit_count=summary.permit_count,
        sick_count=summary.sick_count,
        absent_count=summary.absent_count,
        unrecorded_count=summary.unrecorded_count,
        recorded_count=summary.recorded_count,
        summary=summary,
        students=items,
    )


async def _query_session_summaries(
    db: AsyncSession,
    *,
    teacher_id: str | None = None,
    session_date: date | None = None,
    include_prior_open: bool = False,
    include_shared_gate: bool = False,
    status_filter: str | None = None,
    class_id: str | None = None,
    session_type_filter: str | None = None,
) -> list[AttendanceSessionSummary]:
    rules = await get_school_rules(db)
    stmt = (
        select(
            AttendanceSession,
            SchoolClass.name.label("class_name"),
            User.name.label("teacher_name"),
            Schedule.subject_name.label("subject_name"),
            Schedule.end_time.label("schedule_end_time"),
        )
        .join(User, AttendanceSession.teacher_id == User.id)
        .outerjoin(SchoolClass, AttendanceSession.class_id == SchoolClass.id)
        .outerjoin(Schedule, AttendanceSession.schedule_id == Schedule.id)
    )
    if teacher_id is not None:
        if include_shared_gate:
            stmt = stmt.where(
                or_(
                    AttendanceSession.teacher_id == teacher_id,
                    AttendanceSession.session_type == "gate_in",
                )
            )
        else:
            stmt = stmt.where(AttendanceSession.teacher_id == teacher_id)
    if session_date is not None:
        if include_prior_open:
            stmt = stmt.where(
                or_(
                    AttendanceSession.session_date == session_date,
                    AttendanceSession.status == "open",
                )
            )
        else:
            stmt = stmt.where(AttendanceSession.session_date == session_date)
    if status_filter is not None:
        stmt = stmt.where(AttendanceSession.status == status_filter)
    if class_id is not None:
        stmt = stmt.where(AttendanceSession.class_id == class_id)
    if session_type_filter is not None:
        stmt = stmt.where(AttendanceSession.session_type == session_type_filter)

    session_rows = (await db.execute(stmt)).all()
    if not session_rows:
        return []

    class_ids = {s.class_id for s, _, _, _, _ in session_rows if s.class_id is not None}
    has_general_gate = any(s.class_id is None for s, _, _, _, _ in session_rows)
    class_student_counts: dict[str, int] = {}
    if class_ids:
        roster_counts = (
            await db.execute(
                select(Student.class_id, func.count(Student.id))
                .where(Student.class_id.in_(class_ids), Student.is_active.is_(True))
                .group_by(Student.class_id)
            )
        ).all()
        class_student_counts = {cid: int(cnt) for cid, cnt in roster_counts}

    total_active_students = 0
    if has_general_gate:
        total_active_students = int(
            (
                await db.scalar(
                    select(func.count(Student.id)).where(Student.is_active.is_(True))
                )
            )
            or 0
        )

    session_ids = [s.id for s, _, _, _, _ in session_rows]
    status_counts_by_session: dict[str, dict[str, int]] = {sid: {} for sid in session_ids}
    att_counts = (
        await db.execute(
            select(Attendance.session_id, Attendance.status, func.count(Attendance.id))
            .where(Attendance.session_id.in_(session_ids))
            .group_by(Attendance.session_id, Attendance.status)
        )
    ).all()
    for sid, att_status, cnt in att_counts:
        status_counts_by_session[sid][att_status] = int(cnt)

    summaries: list[AttendanceSessionSummary] = []
    for session_row, class_name, teacher_name, subject_name, sched_end_time in session_rows:
        sc = status_counts_by_session[session_row.id]
        present_cnt = sc.get("present", 0)
        late_cnt = sc.get("late", 0)
        permit_cnt = sc.get("permit", 0)
        sick_cnt = sc.get("sick", 0)
        absent_cnt = sc.get("absent", 0)
        recorded_cnt = present_cnt + late_cnt + permit_cnt + sick_cnt + absent_cnt
        base_roster_cnt = (
            class_student_counts.get(session_row.class_id, 0)
            if session_row.class_id is not None
            else total_active_students
        )
        total_cnt = max(base_roster_cnt, recorded_cnt)
        unrecorded_cnt = max(0, total_cnt - recorded_cnt)
        resolved_end_time = (
            sched_end_time
            if sched_end_time is not None
            else (rules.gate_end if session_row.session_type == "gate_in" else None)
        )
        summaries.append(
            AttendanceSessionSummary(
                id=session_row.id,
                class_id=session_row.class_id,
                class_name=class_name,
                teacher_id=session_row.teacher_id,
                teacher_name=teacher_name,
                schedule_id=session_row.schedule_id,
                subject_name=subject_name,
                session_type=session_row.session_type,
                session_date=session_row.session_date,
                expected_start_time=session_row.expected_start_time,
                end_time=resolved_end_time,
                late_tolerance_minutes=session_row.late_tolerance_minutes,
                opened_at=session_row.opened_at,
                closed_at=session_row.closed_at,
                unlocked_until=session_row.unlocked_until,
                status=session_row.status,
                total_students=total_cnt,
                present_count=present_cnt,
                late_count=late_cnt,
                permit_count=permit_cnt,
                sick_count=sick_cnt,
                absent_count=absent_cnt,
                unrecorded_count=unrecorded_cnt,
                recorded_count=recorded_cnt,
            )
        )

    # Order: open sessions first (earliest schedule/start at top), closed sessions at bottom.
    summaries.sort(
        key=lambda item: (
            0 if item.status == "open" else 1,
            item.expected_start_time or time(23, 59, 59),
            item.opened_at,
        )
    )
    return summaries


def _should_use_async_wa_queue(
    settings: Settings,
    wa_queue: WhatsAppNotificationQueue | None,
) -> bool:
    if wa_queue is None or not wa_queue.is_running:
        return False
    mode = settings.wa_delivery_mode.strip().lower()
    if mode == "async":
        return True
    if mode == "sync":
        return False
    return settings.whatsapp_provider_mode.strip().lower() == "waha"


async def _dispatch_attendance_wa(
    db: AsyncSession,
    whatsapp_provider: WhatsAppProvider,
    attendance: Attendance,
    student_name: str,
    class_name: str,
    parent_phone_wa: str,
    session_label: str,
) -> tuple[bool, str, datetime | None]:
    """Send WA notification safely and persist `wa_status` without expiring caller scalars."""
    attendance_id = attendance.id
    attendance_status = attendance.status
    scanned_at = attendance.scanned_at
    existing_wa_notified_at = attendance.wa_notified_at

    message_text = build_attendance_wa_message(
        student_name=student_name,
        class_name=class_name,
        status=attendance_status,
        scanned_at_str=_format_wib_timestamp(scanned_at),
        session_label=session_label,
    )
    sent = False
    try:
        sent = bool(await whatsapp_provider.send_message(parent_phone_wa, message_text))
    except Exception as exc:
        logger.warning(
            "Exception saat mengirim notifikasi WA untuk attendance %s: %s",
            attendance_id,
            exc,
        )
        sent = False

    resolved_wa_status = "sent" if sent else "failed"
    resolved_wa_notified_at = _utc_now() if sent else existing_wa_notified_at

    attendance.wa_status = resolved_wa_status
    if sent:
        attendance.wa_notified_at = resolved_wa_notified_at

    try:
        await db.commit()
        await db.refresh(attendance)
        resolved_wa_status = attendance.wa_status
        resolved_wa_notified_at = attendance.wa_notified_at
    except Exception as exc:
        logger.warning(
            "Gagal menyimpan status WA untuk attendance %s: %s",
            attendance_id,
            exc,
        )
        await db.rollback()
    return sent, resolved_wa_status, resolved_wa_notified_at


async def _fetch_matched_student_meta(
    db: AsyncSession,
    student_id: str,
    class_id: str | None,
) -> tuple[Student, SchoolClass, Parent] | None:
    stmt = (
        select(Student, SchoolClass, Parent)
        .join(SchoolClass, Student.class_id == SchoolClass.id)
        .join(Parent, Student.parent_id == Parent.id)
        .where(Student.id == student_id, Student.is_active.is_(True))
    )
    if class_id is not None:
        stmt = stmt.where(Student.class_id == class_id)
    row = (await db.execute(stmt)).first()
    if row is None:
        return None
    return row[0], row[1], row[2]


async def _match_best_student(
    db: AsyncSession,
    query_embedding: list[float],
    class_id: str | None,
    face_index: FaceIndexCache | None = None,
) -> tuple[Student | None, SchoolClass | None, Parent | None, float, int]:
    cache = face_index if face_index is not None else FaceIndexCache(ttl_seconds=0.0)
    best_student_id, top_score, valid_candidates = await cache.match_best(
        db, query_embedding, class_id
    )
    if best_student_id is None:
        return None, None, None, 0.0, valid_candidates

    matched = await _fetch_matched_student_meta(db, best_student_id, class_id)
    if matched is None:
        # Student was deactivated or moved classes since snapshot build; rebuild once and retry.
        cache.invalidate()
        best_student_id, top_score, valid_candidates = await cache.match_best(
            db, query_embedding, class_id
        )
        if best_student_id is None:
            return None, None, None, 0.0, valid_candidates
        matched = await _fetch_matched_student_meta(db, best_student_id, class_id)
        if matched is None:
            return None, None, None, 0.0, valid_candidates

    best_student, best_class, best_parent = matched
    return best_student, best_class, best_parent, top_score, valid_candidates


# ---------------------------------------------------------------------------
# Teacher Dashboard & Session Endpoints
# ---------------------------------------------------------------------------


@router.get("/teacher/dashboard", response_model=TeacherDashboardResponse)
async def get_teacher_dashboard(
    day_of_week: int | None = Query(default=None, ge=1, le=7),
    current_user: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
) -> TeacherDashboardResponse:
    """Return stats, weekly day-filtered schedules (with substitutions), and shared gate session."""
    now_wib = _wib_now()
    today = now_wib.date()
    selected_dow = day_of_week or today.isoweekday()
    selected_date = compute_week_date_for_day(today, selected_dow)

    await auto_close_expired_sessions(db, now_wib_dt=now_wib)
    rules = await get_school_rules(db)
    selected_holiday = await get_holiday_for_date(db, selected_date)
    today_holiday = (
        selected_holiday
        if selected_date == today
        else await get_holiday_for_date(db, today)
    )
    subs_map = await get_substitutions_for_date(db, selected_date)

    # Sessions for selected_date (+ prior open sessions only when viewing today)
    sessions = await _query_session_summaries(
        db,
        teacher_id=current_user.id,
        session_date=selected_date,
        include_prior_open=(selected_date == today),
        include_shared_gate=True,
    )

    today_gate_summaries = await _query_session_summaries(
        db,
        session_date=today,
        session_type_filter="gate_in",
    )
    gate_in_session = today_gate_summaries[0] if today_gate_summaries else None
    gate_in_open_now = (
        today_holiday is None
        and today.isoweekday() in rules.school_active_days
        and (
            not rules.enforce_schedule_time_window
            or (rules.gate_start <= now_wib.time() <= rules.gate_end)
        )
    )

    today_sessions = [s for s in sessions if s.session_date == today]
    present_count = sum(s.present_count for s in today_sessions)
    late_count = sum(s.late_count for s in today_sessions)
    total_students = sum(s.total_students for s in today_sessions)
    present_rate = (
        round((present_count + late_count) / total_students * 100.0, 2)
        if total_students > 0
        else 0.0
    )

    # Scoped pending leave count for this teacher's classes
    class_scheds, subs_away, subs_to_me = await _teacher_taught_dates_by_class(
        db, current_user.id
    )
    pending_leave_rows = (
        await db.execute(
            select(LeaveRequest, Student.class_id)
            .join(Student, LeaveRequest.student_id == Student.id)
            .where(LeaveRequest.status == "pending")
        )
    ).all()
    pending_leaves_count = sum(
        1
        for lr, cls_id in pending_leave_rows
        if _teacher_teaches_class_in_range(
            cls_id,
            lr.start_date,
            lr.end_date,
            class_scheds,
            subs_away,
            subs_to_me,
        )
    )

    # Gather schedules for selected_dow (own schedules not substituted away + incoming inval)
    own_sched_rows = (
        await db.execute(
            select(Schedule, SchoolClass.name.label("class_name"), User.name.label("teacher_name"))
            .join(SchoolClass, Schedule.class_id == SchoolClass.id)
            .join(User, Schedule.teacher_id == User.id)
            .where(
                Schedule.teacher_id == current_user.id,
                Schedule.day_of_week == selected_dow,
            )
            .order_by(Schedule.start_time)
        )
    ).all()

    sub_in_sched_ids = [
        sched_id
        for sched_id, sub in subs_map.items()
        if sub.substitute_teacher_id == current_user.id
    ]
    sub_in_rows: list[Any] = []
    if sub_in_sched_ids:
        sub_in_rows = list(
            (
                await db.execute(
                    select(
                        Schedule,
                        SchoolClass.name.label("class_name"),
                        User.name.label("teacher_name"),
                    )
                    .join(SchoolClass, Schedule.class_id == SchoolClass.id)
                    .join(User, Schedule.teacher_id == User.id)
                    .where(
                        Schedule.id.in_(sub_in_sched_ids),
                        Schedule.day_of_week == selected_dow,
                    )
                )
            ).all()
        )

    effective_rows: list[tuple[Schedule, str, str, bool, str | None]] = []
    seen_sched_ids: set[str] = set()
    for sched, c_name, t_name in own_sched_rows:
        sub_item = subs_map.get(sched.id)
        if sub_item is not None and sub_item.substitute_teacher_id != current_user.id:
            # Assigned to substitute teacher on selected_date -> hidden from original teacher
            continue
        seen_sched_ids.add(sched.id)
        effective_rows.append((sched, c_name, t_name, False, None))
    for sched, c_name, orig_t_name in sub_in_rows:
        if sched.id in seen_sched_ids:
            continue
        seen_sched_ids.add(sched.id)
        effective_rows.append((sched, c_name, current_user.name, True, orig_t_name))

    existing_sess_by_sched: dict[str, AttendanceSession] = {}
    if seen_sched_ids:
        sess_rows = (
            await db.scalars(
                select(AttendanceSession)
                .where(
                    AttendanceSession.schedule_id.in_(seen_sched_ids),
                    AttendanceSession.session_date == selected_date,
                )
                .order_by(AttendanceSession.opened_at.desc())
            )
        ).all()
        for sr in sess_rows:
            if sr.schedule_id and sr.schedule_id not in existing_sess_by_sched:
                existing_sess_by_sched[sr.schedule_id] = sr

    today_schedules: list[ScheduleResponse] = []
    for sched, c_name, resolved_t_name, is_sub, orig_t_name in effective_rows:
        existing_sess = existing_sess_by_sched.get(sched.id)
        sess_id = existing_sess.id if existing_sess is not None else None
        sess_status = existing_sess.status if existing_sess is not None else None

        can_open = True
        block_reason: str | None = None
        if selected_holiday is not None:
            can_open = False
            block_reason = f"Hari libur: {selected_holiday.title}"
        elif selected_dow not in rules.school_active_days:
            can_open = False
            block_reason = "Bukan hari aktif sekolah."
        elif sess_status == "open":
            can_open = True
        elif sess_status == "closed":
            can_open = False
            block_reason = "Sesi sudah selesai & terkunci. Ajukan Buka Kunci ke Admin jika perlu perubahan."
        elif rules.enforce_schedule_time_window:
            if selected_date > today:
                can_open = False
                block_reason = f"Jadwal baru tersedia pada {selected_date.strftime('%d/%m/%Y')}."
            elif selected_date < today:
                can_open = False
                block_reason = "Jam jadwal sudah terlewat. Ajukan Buka Kunci ke Admin jika terkendala."
            elif now_wib.time() < sched.start_time:
                can_open = False
                block_reason = f"Baru dapat dibuka mulai {sched.start_time.strftime('%H:%M')} WIB."
            elif now_wib.time() > sched.end_time:
                can_open = False
                block_reason = "Jam pelajaran telah berakhir. Ajukan Buka Kunci ke Admin jika terkendala."

        today_schedules.append(
            ScheduleResponse(
                id=sched.id,
                class_id=sched.class_id,
                class_name=c_name,
                teacher_id=current_user.id if is_sub else sched.teacher_id,
                teacher_name=resolved_t_name,
                subject_name=sched.subject_name,
                day_of_week=sched.day_of_week,
                start_time=sched.start_time,
                end_time=sched.end_time,
                late_tolerance_minutes=sched.late_tolerance_minutes,
                is_substitution=is_sub,
                original_teacher_name=orig_t_name,
                session_id=sess_id,
                session_status=sess_status,
                can_open_now=can_open,
                open_block_reason=block_reason,
            )
        )

    # Order: open/upcoming earliest first, closed at bottom
    today_schedules.sort(
        key=lambda s: (
            1 if s.session_status == "closed" else 0,
            s.start_time,
        )
    )

    return TeacherDashboardResponse(
        teacher_name=current_user.name,
        today_date=today,
        selected_day_of_week=selected_dow,
        selected_date=selected_date,
        school_active_days=list(rules.school_active_days),
        is_holiday=selected_holiday is not None,
        holiday_title=selected_holiday.title if selected_holiday else None,
        gate_in_session=gate_in_session,
        gate_in_start_time=rules.gate_in_start_time,
        gate_in_end_time=rules.gate_in_end_time,
        gate_in_open_now=gate_in_open_now,
        stats=TeacherDashboardStats(
            present_rate=present_rate,
            present_count=present_count,
            late_count=late_count,
            pending_leaves_count=pending_leaves_count,
        ),
        sessions=sessions,
        today_schedules=today_schedules,
    )


@router.get("/sessions", response_model=list[AttendanceSessionSummary])
async def list_attendance_sessions(
    status_filter: Literal["open", "closed"] | None = Query(default=None, alias="status"),
    session_date: date | None = Query(default=None),
    class_id: str | None = Query(default=None),
    teacher_id: str | None = Query(default=None),
    _: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
) -> list[AttendanceSessionSummary]:
    """List attendance sessions with optional status, date, class, and teacher filters."""
    return await _query_session_summaries(
        db,
        teacher_id=teacher_id,
        session_date=session_date,
        status_filter=status_filter,
        class_id=class_id,
    )


@router.post(
    "/sessions",
    response_model=AttendanceSessionSummary,
    status_code=status.HTTP_201_CREATED,
)
async def create_attendance_session(
    payload: AttendanceSessionCreate,
    current_user: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
) -> AttendanceSessionSummary:
    """Open a gate or subject session while enforcing school calendar, inval, and time-window rules."""
    rules = await get_school_rules(db)
    now_wib = _wib_now()
    today_wib = now_wib.date()
    resolved_session_date = payload.session_date or today_wib

    if payload.schedule_id is not None and payload.session_type != "subject":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Jadwal mata pelajaran hanya dapat dipilih untuk sesi bertipe 'subject'.",
        )

    if payload.session_type == "gate_out" and not rules.enable_gate_out:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sesi Gerbang Pulang dinonaktifkan. Hanya Gerbang Masuk pagi yang aktif.",
        )

    class_id = payload.class_id
    expected_start_time = payload.expected_start_time
    late_tolerance_minutes = payload.late_tolerance_minutes
    subject_name: str | None = None
    sched_end_time: time | None = None

    if payload.session_type == "gate_in":
        holiday = await get_holiday_for_date(db, resolved_session_date)
        if holiday is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Hari ini terdaftar sebagai hari libur ({holiday.title}).",
            )
        if resolved_session_date.isoweekday() not in rules.school_active_days:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Hari ini bukan hari sekolah aktif.",
            )
        if (
            rules.enforce_schedule_time_window
            and resolved_session_date == today_wib
            and not (rules.gate_start <= now_wib.time() <= rules.gate_end)
        ):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"Sesi Gerbang Masuk hanya dapat dibuka pukul "
                    f"{rules.gate_in_start_time}–{rules.gate_in_end_time} WIB."
                ),
            )
        if expected_start_time is None:
            expected_start_time = rules.gate_end
        sched_end_time = rules.gate_end

    if payload.schedule_id is not None:
        if payload.session_type != "subject":
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Jadwal mata pelajaran hanya dapat dipilih untuk sesi bertipe 'subject'.",
            )
        schedule = await db.get(Schedule, payload.schedule_id)
        if schedule is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Jadwal pelajaran tidak ditemukan.",
            )

        holiday = await get_holiday_for_date(db, resolved_session_date)
        if holiday is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Tanggal {resolved_session_date.strftime('%d/%m/%Y')} adalah hari libur ({holiday.title}).",
            )
        if resolved_session_date.isoweekday() not in rules.school_active_days:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Tanggal tersebut bukan hari sekolah aktif.",
            )

        subs_map = await get_substitutions_for_date(db, resolved_session_date)
        active_sub = subs_map.get(schedule.id)
        effective_teacher_id = (
            active_sub.substitute_teacher_id if active_sub is not None else schedule.teacher_id
        )
        if current_user.id != effective_teacher_id:
            if active_sub is not None and current_user.id == schedule.teacher_id:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Jadwal Anda pada tanggal ini sedang digantikan oleh guru pengganti.",
                )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Anda tidak terdaftar sebagai pengampu atau guru pengganti jadwal ini.",
            )

        existing_for_sched = await db.scalar(
            select(AttendanceSession).where(
                AttendanceSession.schedule_id == schedule.id,
                AttendanceSession.session_date == resolved_session_date,
            ).limit(1)
        )
        if existing_for_sched is not None:
            if existing_for_sched.status == "closed":
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=(
                        "Sesi untuk jadwal ini sudah ditutup pada tanggal tersebut dan terkunci hingga minggu depan. "
                        "Ajukan Buka Kunci ke Admin jika perlu perubahan."
                    ),
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Sesi presensi serupa masih berstatus terbuka (session_id={existing_for_sched.id}). "
                    "Lanjutkan sesi yang sedang aktif atau tutup terlebih dahulu."
                ),
            )

        if rules.enforce_schedule_time_window:
            if resolved_session_date != today_wib or schedule.day_of_week != resolved_session_date.isoweekday():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Sesi jadwal hanya dapat dibuka pada hari dan tanggal jadwal berlangsung.",
                )
            if now_wib.time() < schedule.start_time:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Jadwal belum dimulai. Sesi baru dapat dibuka mulai pukul {schedule.start_time.strftime('%H:%M')} WIB.",
                )
            if now_wib.time() > schedule.end_time:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Jam pelajaran telah selesai. Ajukan Permintaan Buka Kunci ke Admin jika terkendala teknis.",
                )

        if class_id is None:
            class_id = schedule.class_id
        elif class_id != schedule.class_id:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Kelas sesi tidak sesuai dengan jadwal pelajaran.",
            )
        if expected_start_time is None:
            expected_start_time = schedule.start_time
        if late_tolerance_minutes is None:
            late_tolerance_minutes = schedule.late_tolerance_minutes
        subject_name = schedule.subject_name
        sched_end_time = schedule.end_time

    if payload.session_type == "subject" and class_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Sesi mata pelajaran wajib memilih kelas atau jadwal.",
        )

    class_name: str | None = None
    if class_id is not None:
        school_class = await db.get(SchoolClass, class_id)
        if school_class is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Kelas tidak ditemukan.",
            )
        class_name = school_class.name

    # Duplicate open session guard on (session_date, session_type, class_id, schedule_id)
    dup_stmt = select(AttendanceSession).where(
        AttendanceSession.status == "open",
        AttendanceSession.session_date == resolved_session_date,
        AttendanceSession.session_type == payload.session_type,
        (
            AttendanceSession.class_id.is_(None)
            if class_id is None
            else AttendanceSession.class_id == class_id
        ),
        (
            AttendanceSession.schedule_id.is_(None)
            if payload.schedule_id is None
            else AttendanceSession.schedule_id == payload.schedule_id
        ),
    )
    existing_open = await db.scalar(dup_stmt.limit(1))
    if existing_open is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Sesi presensi serupa masih berstatus terbuka (session_id={existing_open.id}). "
                "Lanjutkan sesi yang sedang aktif atau tutup terlebih dahulu."
            ),
        )

    student_stmt = select(Student.id).where(Student.is_active.is_(True))
    if class_id is not None:
        student_stmt = student_stmt.where(Student.class_id == class_id)
    active_student_ids = list((await db.scalars(student_stmt)).all())
    total_students = len(active_student_ids)

    session_row = AttendanceSession(
        class_id=class_id,
        teacher_id=current_user.id,
        schedule_id=payload.schedule_id,
        session_type=payload.session_type,
        session_date=resolved_session_date,
        expected_start_time=expected_start_time,
        late_tolerance_minutes=15 if late_tolerance_minutes is None else late_tolerance_minutes,
        status="open",
    )
    db.add(session_row)
    await db.flush()

    # Auto-apply pre-approved leaves covering session_date
    approved_leaves = await _get_approved_leaves_for_students(
        db,
        session_date=resolved_session_date,
        student_ids=active_student_ids,
    )
    permit_count = 0
    sick_count = 0
    for stu_id, lr in approved_leaves.items():
        db.add(
            Attendance(
                session_id=session_row.id,
                student_id=stu_id,
                status=lr.request_type,
                verification_method="leave_approved",
                scanned_at=None,
                similarity_score=None,
                wa_status="skipped",
                wa_notified_at=None,
            )
        )
        if lr.request_type == "sick":
            sick_count += 1
        else:
            permit_count += 1

    await db.commit()
    await db.refresh(session_row)

    recorded_count = permit_count + sick_count
    unrecorded_count = max(0, total_students - recorded_count)

    return AttendanceSessionSummary(
        id=session_row.id,
        class_id=session_row.class_id,
        class_name=class_name,
        teacher_id=session_row.teacher_id,
        teacher_name=current_user.name,
        schedule_id=session_row.schedule_id,
        subject_name=subject_name,
        session_type=session_row.session_type,
        session_date=session_row.session_date,
        expected_start_time=session_row.expected_start_time,
        end_time=sched_end_time,
        late_tolerance_minutes=session_row.late_tolerance_minutes,
        opened_at=session_row.opened_at,
        closed_at=session_row.closed_at,
        unlocked_until=session_row.unlocked_until,
        status=session_row.status,
        total_students=total_students,
        permit_count=permit_count,
        sick_count=sick_count,
        recorded_count=recorded_count,
        unrecorded_count=unrecorded_count,
    )


@router.get("/sessions/{session_id}", response_model=AttendanceSessionDetailResponse)
async def get_attendance_session_detail(
    session_id: str,
    _: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    """Return session metadata, summary counters, and real-time per-student statuses."""
    return await _build_session_detail(db, session_id)


@router.post("/sessions/{session_id}/close", response_model=AttendanceSessionDetailResponse)
async def close_attendance_session(
    session_id: str,
    _: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
) -> AttendanceSessionDetailResponse:
    """Close an open session, syncing approved leaves and marking unrecorded students absent."""
    session_row = await db.get(AttendanceSession, session_id)
    if session_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Sesi presensi tidak ditemukan.",
        )
    if session_row.status == "closed":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sesi presensi sudah ditutup sebelumnya.",
        )

    if session_row.session_type in {"gate_in", "subject"}:
        active_stmt = select(Student.id).where(Student.is_active.is_(True))
        if session_row.class_id is not None:
            active_stmt = active_stmt.where(Student.class_id == session_row.class_id)
        active_student_ids = list((await db.scalars(active_stmt)).all())

        recorded_student_ids = set(
            (
                await db.scalars(
                    select(Attendance.student_id).where(Attendance.session_id == session_row.id)
                )
            ).all()
        )
        unrecorded_ids = [
            student_id for student_id in active_student_ids if student_id not in recorded_student_ids
        ]
        if unrecorded_ids:
            approved_leaves = await _get_approved_leaves_for_students(
                db,
                session_date=session_row.session_date,
                student_ids=unrecorded_ids,
            )
            for student_id in unrecorded_ids:
                approved_lr = approved_leaves.get(student_id)
                att_status = approved_lr.request_type if approved_lr is not None else "absent"
                att_method = "leave_approved" if approved_lr is not None else "manual_teacher"
                try:
                    async with db.begin_nested():
                        db.add(
                            Attendance(
                                session_id=session_row.id,
                                student_id=student_id,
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
                    # Concurrent scan recorded this student while closing; keep the recorded row.
                    continue

    session_row.status = "closed"
    session_row.closed_at = _utc_now()
    await db.commit()

    return await _build_session_detail(db, session_id)


# ---------------------------------------------------------------------------
# Kiosk Face Scan, Manual PIN Override & WA Resend
# ---------------------------------------------------------------------------


@router.post("/attendance/scan", response_model=AttendanceScanResponse)
async def scan_kiosk_face(
    session_id: str = Form(...),
    liveness_passed: bool = Form(...),
    file: UploadFile = File(...),
    condition_note: str | None = Form(default=None),
    _: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    face_engine: FaceEngine = Depends(get_face_engine),
    face_index: FaceIndexCache = Depends(get_face_index_cache),
    whatsapp_provider: WhatsAppProvider = Depends(get_whatsapp_provider),
    wa_queue: WhatsAppNotificationQueue | None = Depends(get_wa_queue),
) -> AttendanceScanResponse:
    """Process a kiosk face scan, record attendance, log telemetry, and notify parent WA."""
    session_row, _, _, subject_name = await _get_session_with_meta(db, session_id)
    if session_row.status != "open":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sesi presensi sudah ditutup. Tidak dapat memindai wajah.",
        )
    if session_row.session_type not in {"gate_in", "gate_out"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Scan wajah hanya diperbolehkan untuk sesi Gerbang Masuk. Sesi mata pelajaran menggunakan presensi manual guru.",
        )

    normalized_note = condition_note.strip() or None if condition_note is not None else None
    threshold = await get_active_face_threshold(db, default=settings.face_similarity_threshold)

    if not liveness_passed:
        db.add(
            FaceRecognitionLog(
                session_id=session_row.id,
                predicted_student_id=None,
                top_similarity_score=0.0,
                threshold_used=threshold,
                liveness_passed=False,
                is_match=False,
                latency_ms=0,
                condition_note=normalized_note,
            )
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Verifikasi keaktifan (liveness) gagal. Mohon berkedip saat memindai.",
        )

    image_bytes = await read_upload_bytes_limited(file, MAX_FACE_IMAGE_BYTES)
    if not image_bytes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="File foto wajah kosong.",
        )

    started_at = time_perf.perf_counter()

    try:
        extraction = await asyncio.to_thread(face_engine.extract_single_face, image_bytes)
    except FaceValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=exc.message,
        ) from exc

    if extraction.face_count != 1 or len(extraction.embedding) != EMBEDDING_DIM:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Foto harus menampilkan tepat satu wajah yang jelas.",
        )

    session_id_val = session_row.id
    session_type_val = session_row.session_type
    session_date_val = session_row.session_date
    expected_start_time_val = session_row.expected_start_time
    late_tolerance_minutes_val = session_row.late_tolerance_minutes

    best_student, best_class, best_parent, top_score, candidate_count = await _match_best_student(
        db, extraction.embedding, session_row.class_id, face_index=face_index
    )
    latency_ms = max(0, int(round((time_perf.perf_counter() - started_at) * 1000)))
    rounded_score = round(float(top_score), 4)

    if candidate_count == 0:
        return AttendanceScanResponse(
            matched=False,
            already_recorded=False,
            similarity_score=0.0,
            threshold_used=threshold,
            wa_queued=False,
            message="Belum ada dataset wajah siswa terdaftar untuk sesi ini.",
        )

    if best_student is None or best_class is None or best_parent is None or top_score < threshold:
        db.add(
            FaceRecognitionLog(
                session_id=session_id_val,
                predicted_student_id=None,
                top_similarity_score=rounded_score,
                threshold_used=threshold,
                liveness_passed=True,
                is_match=False,
                latency_ms=latency_ms,
                condition_note=normalized_note,
            )
        )
        await db.commit()
        return AttendanceScanResponse(
            matched=False,
            already_recorded=False,
            similarity_score=rounded_score,
            threshold_used=threshold,
            wa_queued=False,
            message="Wajah tidak dikenali. Silakan posisikan ulang wajah Anda.",
        )

    best_student_id = best_student.id
    best_student_name = best_student.name
    best_student_nis = best_student.nis
    best_class_name = best_class.name
    best_parent_phone_wa = best_parent.phone_wa

    existing_attendance = await db.scalar(
        select(Attendance).where(
            Attendance.session_id == session_id_val,
            Attendance.student_id == best_student_id,
        )
    )
    if existing_attendance is not None and existing_attendance.status in {"present", "late"}:
        existing_att_id = existing_attendance.id
        existing_att_status = existing_attendance.status
        existing_att_scanned_at = existing_attendance.scanned_at
        existing_att_wa_status = existing_attendance.wa_status
        db.add(
            FaceRecognitionLog(
                session_id=session_id_val,
                predicted_student_id=best_student_id,
                top_similarity_score=rounded_score,
                threshold_used=threshold,
                liveness_passed=True,
                is_match=True,
                latency_ms=latency_ms,
                condition_note=normalized_note,
            )
        )
        await db.commit()
        return AttendanceScanResponse(
            matched=True,
            already_recorded=True,
            attendance_id=existing_att_id,
            student_id=best_student_id,
            student_name=best_student_name,
            nis=best_student_nis,
            class_name=best_class_name,
            status=existing_att_status,
            scanned_at=existing_att_scanned_at,
            similarity_score=rounded_score,
            threshold_used=threshold,
            wa_status=existing_att_wa_status,
            wa_queued=False,
            message=f"{best_student_name} sudah tercatat presensi pada sesi ini.",
        )

    scanned_at = _utc_now()
    attendance_status = _resolve_scan_status(
        session_date_val,
        expected_start_time_val,
        late_tolerance_minutes_val,
        scanned_at,
        session_type=session_type_val,
    )
    face_log = FaceRecognitionLog(
        session_id=session_id_val,
        predicted_student_id=best_student_id,
        top_similarity_score=rounded_score,
        threshold_used=threshold,
        liveness_passed=True,
        is_match=True,
        latency_ms=latency_ms,
        condition_note=normalized_note,
    )

    if existing_attendance is not None:
        # Upgrade existing absent/permit/sick record because student physically scanned at kiosk
        existing_attendance.status = attendance_status
        existing_attendance.verification_method = "face_kiosk"
        existing_attendance.scanned_at = scanned_at
        existing_attendance.similarity_score = rounded_score
        existing_attendance.wa_status = "pending"
        attendance = existing_attendance
        db.add(face_log)
        await db.commit()
    else:
        attendance = Attendance(
            session_id=session_id_val,
            student_id=best_student_id,
            status=attendance_status,
            verification_method="face_kiosk",
            scanned_at=scanned_at,
            similarity_score=rounded_score,
            wa_status="pending",
        )
        db.add_all([attendance, face_log])
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            concurrent_existing = await db.scalar(
                select(Attendance).where(
                    Attendance.session_id == session_id_val,
                    Attendance.student_id == best_student_id,
                )
            )
            if concurrent_existing is not None:
                if concurrent_existing.status in {"present", "late"}:
                    concurrent_att_id = concurrent_existing.id
                    concurrent_att_status = concurrent_existing.status
                    concurrent_att_scanned_at = concurrent_existing.scanned_at
                    concurrent_att_wa_status = concurrent_existing.wa_status
                    db.add(
                        FaceRecognitionLog(
                            session_id=session_id_val,
                            predicted_student_id=best_student_id,
                            top_similarity_score=rounded_score,
                            threshold_used=threshold,
                            liveness_passed=True,
                            is_match=True,
                            latency_ms=latency_ms,
                            condition_note=normalized_note,
                        )
                    )
                    await db.commit()
                    return AttendanceScanResponse(
                        matched=True,
                        already_recorded=True,
                        attendance_id=concurrent_att_id,
                        student_id=best_student_id,
                        student_name=best_student_name,
                        nis=best_student_nis,
                        class_name=best_class_name,
                        status=concurrent_att_status,
                        scanned_at=concurrent_att_scanned_at,
                        similarity_score=rounded_score,
                        threshold_used=threshold,
                        wa_status=concurrent_att_wa_status,
                        wa_queued=False,
                        message=f"{best_student_name} sudah tercatat presensi pada sesi ini.",
                    )
                concurrent_existing.status = attendance_status
                concurrent_existing.verification_method = "face_kiosk"
                concurrent_existing.scanned_at = scanned_at
                concurrent_existing.similarity_score = rounded_score
                concurrent_existing.wa_status = "pending"
                attendance = concurrent_existing
                db.add(
                    FaceRecognitionLog(
                        session_id=session_id_val,
                        predicted_student_id=best_student_id,
                        top_similarity_score=rounded_score,
                        threshold_used=threshold,
                        liveness_passed=True,
                        is_match=True,
                        latency_ms=latency_ms,
                        condition_note=normalized_note,
                    )
                )
                await db.commit()
            else:
                raise

    await db.refresh(attendance)
    attendance_id_val = attendance.id
    attendance_status_val = attendance.status
    attendance_scanned_at = attendance.scanned_at

    session_label = _build_session_label(session_type_val, subject_name)
    enqueued_async = False
    if _should_use_async_wa_queue(settings, wa_queue):
        assert wa_queue is not None
        message_text = build_attendance_wa_message(
            student_name=best_student_name,
            class_name=best_class_name,
            status=attendance_status_val,
            scanned_at_str=_format_wib_timestamp(attendance_scanned_at),
            session_label=session_label,
        )
        enqueued_async = wa_queue.enqueue(
            AttendanceWaJob(
                attendance_id=attendance_id_val,
                phone_wa=best_parent_phone_wa,
                message_text=message_text,
            )
        )

    if enqueued_async:
        wa_status_val = "pending"
    else:
        _, wa_status_val, _ = await _dispatch_attendance_wa(
            db=db,
            whatsapp_provider=whatsapp_provider,
            attendance=attendance,
            student_name=best_student_name,
            class_name=best_class_name,
            parent_phone_wa=best_parent_phone_wa,
            session_label=session_label,
        )

    status_label = ATTENDANCE_STATUS_LABELS_ID.get(attendance_status_val, attendance_status_val)
    return AttendanceScanResponse(
        matched=True,
        already_recorded=False,
        attendance_id=attendance_id_val,
        student_id=best_student_id,
        student_name=best_student_name,
        nis=best_student_nis,
        class_name=best_class_name,
        status=attendance_status_val,
        scanned_at=attendance_scanned_at,
        similarity_score=rounded_score,
        threshold_used=threshold,
        wa_status=wa_status_val,
        wa_queued=True,
        message=f"Presensi {best_student_name} berhasil dicatat ({status_label}).",
    )


@router.post(
    "/attendance/manual",
    response_model=ManualAttendanceResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_manual_attendance(
    payload: ManualAttendanceRequest,
    current_user: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    whatsapp_provider: WhatsAppProvider = Depends(get_whatsapp_provider),
    wa_queue: WhatsAppNotificationQueue | None = Depends(get_wa_queue),
    pin_limiter: AttemptRateLimiter = Depends(get_pin_rate_limiter),
) -> ManualAttendanceResponse:
    """Record or update manual teacher attendance (no PIN required on subject sessions)."""
    session_row, _, _, subject_name = await _get_session_with_meta(db, payload.session_id)
    if session_row.unlocked_until is not None:
        exp = (
            session_row.unlocked_until.replace(tzinfo=timezone.utc)
            if session_row.unlocked_until.tzinfo is None
            else session_row.unlocked_until
        )
        if _utc_now() >= exp:
            await auto_close_expired_sessions(db)
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Masa buka kunci sesi oleh Admin telah berakhir.",
            )
    if session_row.status != "open":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Sesi presensi sudah ditutup. Ajukan Buka Kunci ke Admin jika perlu perubahan.",
        )

    if session_row.session_type != "subject":
        if not current_user.kiosk_pin_hash:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="PIN Guru belum diatur. Silakan atur PIN Guru terlebih dahulu.",
            )
        allowed, retry_after = pin_limiter.check_allowed(current_user.id)
        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"Terlalu banyak percobaan PIN gagal. Coba lagi dalam {retry_after} detik."
                ),
                headers={"Retry-After": str(retry_after)},
            )
        if not payload.kiosk_pin or not (
            await verify_secret_async(payload.kiosk_pin, current_user.kiosk_pin_hash)
        ):
            pin_limiter.record_failure(current_user.id)
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="PIN Guru tidak valid.",
            )
        pin_limiter.reset(current_user.id)

    student_row = (
        await db.execute(
            select(Student, SchoolClass, Parent)
            .join(SchoolClass, Student.class_id == SchoolClass.id)
            .join(Parent, Student.parent_id == Parent.id)
            .where(Student.id == payload.student_id)
        )
    ).first()
    if student_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Siswa tidak ditemukan.",
        )
    student, school_class, parent = student_row

    if not student.is_active:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Siswa berstatus tidak aktif.",
        )

    if session_row.class_id is not None and student.class_id != session_row.class_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Siswa tidak terdaftar pada kelas sesi ini.",
        )

    session_id_val = session_row.id
    session_type_val = session_row.session_type
    student_id_val = student.id
    student_name_val = student.name
    student_nis_val = student.nis
    class_name_val = school_class.name
    parent_phone_wa_val = parent.phone_wa

    now_utc = _utc_now()
    resolved_scanned_at = now_utc if payload.status in {"present", "late"} else None
    # On subject sessions, only send parent WA for issue statuses (late, absent, permit, sick)
    # to avoid high-volume spam across multiple daily classes.
    subject_wa_alert_statuses = {"late", "absent", "permit", "sick"}
    should_notify_wa = payload.notify_wa and (
        session_type_val != "subject" or payload.status in subject_wa_alert_statuses
    )

    attendance = await db.scalar(
        select(Attendance).where(
            Attendance.session_id == session_id_val,
            Attendance.student_id == student_id_val,
        )
    )
    prev_status = attendance.status if attendance is not None else "unrecorded"
    if attendance is None:
        attendance = Attendance(
            session_id=session_id_val,
            student_id=student_id_val,
            status=payload.status,
            verification_method="manual_teacher",
            scanned_at=resolved_scanned_at,
            similarity_score=None,
            wa_status="pending" if should_notify_wa else "skipped",
        )
        db.add(attendance)
    else:
        attendance.status = payload.status
        attendance.verification_method = "manual_teacher"
        attendance.scanned_at = resolved_scanned_at
        attendance.similarity_score = None
        if should_notify_wa:
            attendance.wa_status = "pending"
        elif attendance.wa_status != "sent":
            attendance.wa_status = "skipped"

    if session_row.unlocked_until is not None:
        await record_audit_log(
            db,
            session_id=session_id_val,
            schedule_id=session_row.schedule_id,
            actor_user_id=current_user.id,
            actor_name=current_user.name,
            actor_role=current_user.role,
            action="manual_edit_unlocked",
            reason="Perubahan presensi manual selama masa buka kunci Admin.",
            target_student_id=student_id_val,
            target_student_name=student_name_val,
            before_status=prev_status,
            after_status=payload.status,
        )

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        attendance = await db.scalar(
            select(Attendance).where(
                Attendance.session_id == session_id_val,
                Attendance.student_id == student_id_val,
            )
        )
        if attendance is None:
            raise
        attendance.status = payload.status
        attendance.verification_method = "manual_teacher"
        attendance.scanned_at = resolved_scanned_at
        attendance.similarity_score = None
        if should_notify_wa:
            attendance.wa_status = "pending"
        elif attendance.wa_status != "sent":
            attendance.wa_status = "skipped"
        await db.commit()

    await db.refresh(attendance)

    attendance_id_val = attendance.id
    attendance_session_id = attendance.session_id
    attendance_status_val = attendance.status
    attendance_method_val = attendance.verification_method
    attendance_scanned_at = attendance.scanned_at
    attendance_wa_status = attendance.wa_status
    attendance_wa_notified_at = attendance.wa_notified_at

    if should_notify_wa:
        session_label = _build_session_label(session_type_val, subject_name)
        enqueued_async = False
        if _should_use_async_wa_queue(settings, wa_queue):
            assert wa_queue is not None
            message_text = build_attendance_wa_message(
                student_name=student_name_val,
                class_name=class_name_val,
                status=attendance_status_val,
                scanned_at_str=_format_wib_timestamp(attendance_scanned_at),
                session_label=session_label,
            )
            enqueued_async = wa_queue.enqueue(
                AttendanceWaJob(
                    attendance_id=attendance_id_val,
                    phone_wa=parent_phone_wa_val,
                    message_text=message_text,
                )
            )
        if enqueued_async:
            attendance_wa_status = "pending"
            attendance_wa_notified_at = None
        else:
            _, attendance_wa_status, attendance_wa_notified_at = await _dispatch_attendance_wa(
                db=db,
                whatsapp_provider=whatsapp_provider,
                attendance=attendance,
                student_name=student_name_val,
                class_name=class_name_val,
                parent_phone_wa=parent_phone_wa_val,
                session_label=session_label,
            )

    response_msg = (
        f"Presensi hadir untuk {student_name_val} berhasil disimpan (tanpa notifikasi WA)."
        if session_type_val == "subject" and payload.status == "present"
        else f"Presensi manual untuk {student_name_val} berhasil disimpan."
    )

    return ManualAttendanceResponse(
        attendance_id=attendance_id_val,
        session_id=attendance_session_id,
        student_id=student_id_val,
        student_name=student_name_val,
        nis=student_nis_val,
        class_name=class_name_val,
        status=attendance_status_val,
        verification_method=attendance_method_val,
        scanned_at=attendance_scanned_at,
        wa_status=attendance_wa_status,
        wa_notified_at=attendance_wa_notified_at,
        message=response_msg,
    )


@router.post("/attendance/{attendance_id}/resend-wa", response_model=ResendWaResponse)
async def resend_attendance_wa(
    attendance_id: str,
    _: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
    whatsapp_provider: WhatsAppProvider = Depends(get_whatsapp_provider),
) -> ResendWaResponse:
    """Retry sending a parent WhatsApp notification for an existing attendance record."""
    row = (
        await db.execute(
            select(
                Attendance,
                AttendanceSession,
                Student,
                SchoolClass,
                Parent,
                Schedule.subject_name.label("subject_name"),
            )
            .join(AttendanceSession, Attendance.session_id == AttendanceSession.id)
            .join(Student, Attendance.student_id == Student.id)
            .join(SchoolClass, Student.class_id == SchoolClass.id)
            .join(Parent, Student.parent_id == Parent.id)
            .outerjoin(Schedule, AttendanceSession.schedule_id == Schedule.id)
            .where(Attendance.id == attendance_id)
        )
    ).first()
    if row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Data presensi tidak ditemukan.",
        )

    attendance, session_row, student, school_class, parent, subject_name = row
    attendance_id_val = attendance.id
    student_name_val = student.name
    class_name_val = school_class.name
    parent_phone_wa_val = parent.phone_wa
    session_label = _build_session_label(session_row.session_type, subject_name)

    sent, wa_status_val, wa_notified_at_val = await _dispatch_attendance_wa(
        db=db,
        whatsapp_provider=whatsapp_provider,
        attendance=attendance,
        student_name=student_name_val,
        class_name=class_name_val,
        parent_phone_wa=parent_phone_wa_val,
        session_label=session_label,
    )

    return ResendWaResponse(
        attendance_id=attendance_id_val,
        wa_status=wa_status_val,
        wa_sent=sent,
        wa_notified_at=wa_notified_at_val,
        message=(
            "Notifikasi WhatsApp berhasil dikirim ulang ke orang tua siswa."
            if sent
            else "Gagal mengirim ulang notifikasi WhatsApp. Periksa koneksi gateway WA."
        ),
    )


# ---------------------------------------------------------------------------
# Teacher Unlock Request Endpoints (Poin 5)
# ---------------------------------------------------------------------------


@router.get("/teacher/unlock-requests", response_model=list[SessionUnlockRequestResponse])
async def list_my_unlock_requests(
    current_user: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
) -> list[SessionUnlockRequestResponse]:
    """List unlock requests submitted by the authenticated teacher."""
    rows = (
        await db.execute(
            select(
                SessionUnlockRequest,
                Schedule.subject_name.label("subject_name"),
                SchoolClass.name.label("class_name"),
            )
            .outerjoin(Schedule, SessionUnlockRequest.schedule_id == Schedule.id)
            .outerjoin(SchoolClass, Schedule.class_id == SchoolClass.id)
            .where(SessionUnlockRequest.teacher_id == current_user.id)
            .order_by(SessionUnlockRequest.created_at.desc())
        )
    ).all()

    reviewer_ids = {req.reviewed_by for req, _, _ in rows if req.reviewed_by}
    reviewer_names: dict[str, str] = {}
    if reviewer_ids:
        reviewers = (await db.scalars(select(User).where(User.id.in_(reviewer_ids)))).all()
        reviewer_names = {u.id: u.name for u in reviewers}

    return [
        SessionUnlockRequestResponse(
            id=req.id,
            session_id=req.session_id,
            schedule_id=req.schedule_id,
            class_name=c_name,
            subject_name=s_name,
            session_date=req.session_date,
            teacher_id=req.teacher_id,
            teacher_name=current_user.name,
            reason=req.reason,
            status=req.status,
            reviewed_by=req.reviewed_by,
            reviewed_by_name=reviewer_names.get(req.reviewed_by) if req.reviewed_by else None,
            reviewed_at=req.reviewed_at,
            admin_note=req.admin_note,
            unlock_expires_at=req.unlock_expires_at,
            created_at=req.created_at,
        )
        for req, s_name, c_name in rows
    ]


@router.post(
    "/teacher/unlock-requests",
    response_model=SessionUnlockRequestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def submit_unlock_request(
    payload: SessionUnlockRequestCreate,
    current_user: User = Depends(require_teacher),
    db: AsyncSession = Depends(get_db),
) -> SessionUnlockRequestResponse:
    """Submit a request to Admin to unlock/reopen a locked or missed schedule session."""
    target_session: AttendanceSession | None = None
    target_schedule: Schedule | None = None
    target_date = payload.session_date or _wib_now().date()
    class_name: str | None = None
    subject_name: str | None = None

    if payload.session_id is not None:
        target_session, class_name, _, subject_name = await _get_session_with_meta(
            db, payload.session_id
        )
        target_date = target_session.session_date
        if target_session.schedule_id is not None:
            target_schedule = await db.get(Schedule, target_session.schedule_id)
    if target_schedule is None and payload.schedule_id is not None:
        target_schedule = await db.get(Schedule, payload.schedule_id)
        if target_schedule is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Jadwal pelajaran tidak ditemukan.",
            )
        subject_name = target_schedule.subject_name
        sc = await db.get(SchoolClass, target_schedule.class_id)
        class_name = sc.name if sc else None

    if target_schedule is not None:
        subs = await get_substitutions_for_date(db, target_date)
        active_sub = subs.get(target_schedule.id)
        effective_teacher_id = (
            active_sub.substitute_teacher_id
            if active_sub is not None
            else target_schedule.teacher_id
        )
        if current_user.id != effective_teacher_id:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Anda tidak berwenang mengajukan buka kunci untuk jadwal ini.",
            )

    existing_pending = await db.scalar(
        select(SessionUnlockRequest).where(
            SessionUnlockRequest.teacher_id == current_user.id,
            SessionUnlockRequest.status == "pending",
            SessionUnlockRequest.session_date == target_date,
            (
                SessionUnlockRequest.session_id == target_session.id
                if target_session is not None
                else SessionUnlockRequest.schedule_id
                == (target_schedule.id if target_schedule is not None else None)
            ),
        )
    )
    if existing_pending is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Pengajuan buka kunci Anda untuk sesi ini masih menunggu persetujuan Admin.",
        )

    req = SessionUnlockRequest(
        session_id=target_session.id if target_session is not None else None,
        schedule_id=target_schedule.id if target_schedule is not None else None,
        session_date=target_date,
        teacher_id=current_user.id,
        reason=payload.reason,
        status="pending",
    )
    db.add(req)
    await db.flush()
    await record_audit_log(
        db,
        session_id=req.session_id,
        schedule_id=req.schedule_id,
        actor_user_id=current_user.id,
        actor_name=current_user.name,
        actor_role=current_user.role,
        action="unlock_requested",
        reason=payload.reason,
    )
    await db.commit()
    await db.refresh(req)

    return SessionUnlockRequestResponse(
        id=req.id,
        session_id=req.session_id,
        schedule_id=req.schedule_id,
        class_name=class_name,
        subject_name=subject_name,
        session_date=req.session_date,
        teacher_id=req.teacher_id,
        teacher_name=current_user.name,
        reason=req.reason,
        status=req.status,
        reviewed_by=None,
        reviewed_by_name=None,
        reviewed_at=None,
        admin_note=None,
        unlock_expires_at=None,
        created_at=req.created_at,
    )


# ---------------------------------------------------------------------------
# Teacher 1-Semester Matrix Recap & Excel CSV Export (Poin 12)
# ---------------------------------------------------------------------------


@router.get("/teacher/recap/courses", response_model=list[TeacherRecapCourseItem])
async def get_teacher_recap_courses(
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
) -> list[TeacherRecapCourseItem]:
    """List distinct (class, subject) pairs taught by this teacher (or all for admin)."""
    return await list_teacher_recap_courses(db, current_user)


@router.get("/teacher/recap/semester", response_model=SemesterRecapResponse)
async def get_teacher_semester_recap(
    class_id: str = Query(..., min_length=1),
    subject_name: str = Query(..., min_length=1),
    semester_id: str | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
) -> SemesterRecapResponse:
    """Return 1-semester matrix attendance recap for a class & subject (including Inval sessions)."""
    return await build_semester_recap(
        db,
        current_user,
        class_id=class_id,
        subject_name=subject_name,
        semester_id=semester_id,
        start_date=start_date,
        end_date=end_date,
    )


@router.get("/teacher/recap/semester.csv")
async def export_teacher_semester_recap_csv(
    class_id: str = Query(..., min_length=1),
    subject_name: str = Query(..., min_length=1),
    semester_id: str | None = Query(default=None),
    start_date: date | None = Query(default=None),
    end_date: date | None = Query(default=None),
    current_user: User = Depends(require_staff),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Export Excel-ready UTF-8 BOM ';' CSV of 1-semester matrix attendance recap."""
    recap = await build_semester_recap(
        db,
        current_user,
        class_id=class_id,
        subject_name=subject_name,
        semester_id=semester_id,
        start_date=start_date,
        end_date=end_date,
    )
    filename, csv_content = render_semester_recap_csv(recap)
    return Response(
        content=csv_content.encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
