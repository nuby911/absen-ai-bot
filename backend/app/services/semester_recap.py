"""Teacher 1-semester matrix attendance recap and Excel-ready ';' CSV exporter."""

from __future__ import annotations

import csv
from datetime import date, datetime
import io
import re

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AcademicSemester,
    Attendance,
    AttendanceSession,
    Schedule,
    SchoolClass,
    Student,
    StudentEnrollmentHistory,
    User,
)
from app.schemas import (
    SemesterRecapMeetingItem,
    SemesterRecapResponse,
    SemesterRecapStudentRow,
    TeacherRecapCourseItem,
)
from app.services.school_rules import WIB

STATUS_CODE_MAP: dict[str, str] = {
    "present": "H",
    "late": "T",
    "permit": "I",
    "sick": "S",
    "absent": "A",
}

_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _sanitize_csv_cell(value: object) -> str:
    text = "" if value is None else str(value)
    if text == "-":
        return text
    if text and text[0] in {"=", "+", "-", "@", "\t", "\r"}:
        return f"'{text}"
    return text


def _safe_slug(raw: str) -> str:
    slug = _FILENAME_SAFE_RE.sub("-", raw.strip()).strip("-").lower()
    return slug or "data"


async def list_teacher_recap_courses(
    db: AsyncSession,
    current_user: User,
) -> list[TeacherRecapCourseItem]:
    """Return distinct (class_id, class_name, subject_name) pairs taught by this user (or all for admin)."""
    stmt = (
        select(
            Schedule.class_id,
            SchoolClass.name.label("class_name"),
            Schedule.subject_name,
        )
        .join(SchoolClass, Schedule.class_id == SchoolClass.id)
        .distinct()
        .order_by(func.lower(SchoolClass.name).asc(), func.lower(Schedule.subject_name).asc())
    )
    if current_user.role != "admin":
        stmt = stmt.where(Schedule.teacher_id == current_user.id)

    rows = (await db.execute(stmt)).all()
    seen: set[tuple[str, str]] = set()
    items: list[TeacherRecapCourseItem] = []
    for class_id, class_name, subject_name in rows:
        key = (class_id, subject_name.strip().lower())
        if key in seen:
            continue
        seen.add(key)
        items.append(
            TeacherRecapCourseItem(
                class_id=class_id,
                class_name=class_name,
                subject_name=subject_name,
            )
        )
    return items


async def _resolve_semester_window(
    db: AsyncSession,
    *,
    semester_id: str | None,
    start_date: date | None,
    end_date: date | None,
) -> tuple[AcademicSemester | None, str, date, date]:
    if semester_id is not None:
        sem = await db.get(AcademicSemester, semester_id)
        if sem is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Semester yang dipilih tidak ditemukan.",
            )
        return sem, sem.name, sem.start_date, sem.end_date

    if start_date is not None and end_date is not None:
        if end_date < start_date:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Tanggal akhir tidak boleh lebih awal dari tanggal mulai.",
            )
        return None, f"{start_date.isoformat()} s/d {end_date.isoformat()}", start_date, end_date

    active_sem = await db.scalar(
        select(AcademicSemester).where(AcademicSemester.is_active.is_(True))
    )
    if active_sem is not None:
        return active_sem, active_sem.name, active_sem.start_date, active_sem.end_date

    # Fallback default semester window if admin has not created any semester yet
    today = datetime.now(WIB).date()
    if today.month >= 7:
        s_date = date(today.year, 7, 1)
        e_date = date(today.year, 12, 31)
        label = f"{today.year}/{today.year + 1} Ganjil"
    else:
        s_date = date(today.year, 1, 1)
        e_date = date(today.year, 6, 30)
        label = f"{today.year - 1}/{today.year} Genap"
    return None, label, s_date, e_date


async def build_semester_recap(
    db: AsyncSession,
    current_user: User,
    *,
    class_id: str,
    subject_name: str,
    semester_id: str | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
) -> SemesterRecapResponse:
    """Build 1-semester matrix attendance recap for a class & subject (including Inval sessions)."""
    school_class = await db.get(SchoolClass, class_id)
    if school_class is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Kelas tidak ditemukan.",
        )

    trimmed_subject = subject_name.strip()
    if not trimmed_subject:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Nama mata pelajaran wajib diisi.",
        )

    # Authorization: teacher must own at least one Schedule for (class_id, subject_name)
    sched_stmt = select(Schedule).where(
        Schedule.class_id == class_id,
        func.lower(Schedule.subject_name) == trimmed_subject.lower(),
    )
    if current_user.role != "admin":
        sched_stmt = sched_stmt.where(Schedule.teacher_id == current_user.id)

    matching_schedules = (await db.scalars(sched_stmt)).all()
    if current_user.role != "admin" and not matching_schedules:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Anda tidak terdaftar mengajar mata pelajaran tersebut pada kelas ini.",
        )

    sem_row, sem_name, window_start, window_end = await _resolve_semester_window(
        db,
        semester_id=semester_id,
        start_date=start_date,
        end_date=end_date,
    )

    schedule_ids = [s.id for s in matching_schedules]
    canonical_subject = (
        matching_schedules[0].subject_name if matching_schedules else trimmed_subject
    )

    # Fetch ALL subject sessions for those schedules within the semester window,
    # INCLUDING sessions opened by a substitute teacher (Inval), so the recap is complete.
    sessions_stmt = (
        select(AttendanceSession, User.name.label("opened_by_name"))
        .join(User, AttendanceSession.teacher_id == User.id)
        .outerjoin(Schedule, AttendanceSession.schedule_id == Schedule.id)
        .where(
            AttendanceSession.session_type == "subject",
            AttendanceSession.class_id == class_id,
            AttendanceSession.session_date >= window_start,
            AttendanceSession.session_date <= window_end,
        )
        .order_by(AttendanceSession.session_date.asc(), AttendanceSession.opened_at.asc())
    )
    if schedule_ids:
        sessions_stmt = sessions_stmt.where(
            (AttendanceSession.schedule_id.in_(schedule_ids))
            | (func.lower(Schedule.subject_name) == trimmed_subject.lower())
        )
    else:
        sessions_stmt = sessions_stmt.where(
            func.lower(Schedule.subject_name) == trimmed_subject.lower()
        )

    session_rows = (await db.execute(sessions_stmt)).all()

    # Build chronological meeting headers with duplicate-date disambiguation
    date_counts: dict[date, int] = {}
    meetings: list[SemesterRecapMeetingItem] = []
    session_ids: list[str] = []
    for sess, opened_by_name in session_rows:
        session_ids.append(sess.id)
        count = date_counts.get(sess.session_date, 0) + 1
        date_counts[sess.session_date] = count
        base_label = sess.session_date.strftime("%d/%m/%Y")
        label = base_label if count == 1 else f"{base_label} ({count})"
        meetings.append(
            SemesterRecapMeetingItem(
                session_id=sess.id,
                session_date=sess.session_date,
                label=label,
                teacher_name=opened_by_name,
            )
        )

    # Fetch all attendances for those meetings
    att_by_session_student: dict[tuple[str, str], str] = {}
    attended_student_ids: set[str] = set()
    if session_ids:
        att_rows = (
            await db.scalars(
                select(Attendance).where(Attendance.session_id.in_(session_ids))
            )
        ).all()
        for att in att_rows:
            att_by_session_student[(att.session_id, att.student_id)] = att.status
            attended_student_ids.add(att.student_id)

    # Determine student roster: enrollment history for semester + active students (if active/current) + attended students
    roster_student_ids: set[str] = set(attended_student_ids)

    if sem_row is not None:
        hist_ids = (
            await db.scalars(
                select(StudentEnrollmentHistory.student_id).where(
                    StudentEnrollmentHistory.semester_id == sem_row.id,
                    StudentEnrollmentHistory.class_id == class_id,
                )
            )
        ).all()
        roster_student_ids.update(hist_ids)

    if sem_row is None or sem_row.is_active:
        active_ids = (
            await db.scalars(
                select(Student.id).where(
                    Student.class_id == class_id,
                    Student.is_active.is_(True),
                )
            )
        ).all()
        roster_student_ids.update(active_ids)

    students: list[Student] = []
    if roster_student_ids:
        students = list(
            (
                await db.scalars(
                    select(Student)
                    .where(Student.id.in_(roster_student_ids))
                    .order_by(func.lower(Student.name).asc(), Student.nis.asc())
                )
            ).all()
        )
        students.sort(key=lambda s: (s.name.casefold(), s.nis))

    total_meetings = len(meetings)
    rows: list[SemesterRecapStudentRow] = []
    for idx, st in enumerate(students, start=1):
        codes: list[str] = []
        h_cnt = 0
        t_cnt = 0
        i_cnt = 0
        s_cnt = 0
        a_cnt = 0
        for mt in meetings:
            raw_status = att_by_session_student.get((mt.session_id, st.id))
            code = STATUS_CODE_MAP.get(raw_status or "", "-")
            codes.append(code)
            if code == "H":
                h_cnt += 1
            elif code == "T":
                t_cnt += 1
            elif code == "I":
                i_cnt += 1
            elif code == "S":
                s_cnt += 1
            elif code == "A":
                a_cnt += 1

        rate = (
            round(((h_cnt + t_cnt) / total_meetings) * 100.0, 1)
            if total_meetings > 0
            else 0.0
        )
        rows.append(
            SemesterRecapStudentRow(
                no=idx,
                student_id=st.id,
                nis=st.nis,
                student_name=st.name,
                class_name=school_class.name,
                statuses=codes,
                total_meetings=total_meetings,
                present_count=h_cnt,
                late_count=t_cnt,
                permit_count=i_cnt,
                sick_count=s_cnt,
                absent_count=a_cnt,
                attendance_rate=rate,
            )
        )

    teacher_display_name: str | None = current_user.name if current_user.role != "admin" else None
    if teacher_display_name is None and matching_schedules:
        owner = await db.get(User, matching_schedules[0].teacher_id)
        teacher_display_name = owner.name if owner else None

    return SemesterRecapResponse(
        semester_id=sem_row.id if sem_row else None,
        semester_name=sem_name,
        start_date=window_start,
        end_date=window_end,
        class_id=school_class.id,
        class_name=school_class.name,
        subject_name=canonical_subject,
        teacher_name=teacher_display_name,
        meetings=meetings,
        rows=rows,
    )


def render_semester_recap_csv(recap: SemesterRecapResponse) -> tuple[str, str]:
    """Render Indonesian school-standard Excel CSV (sep=;) with 3 column groups."""
    output = io.StringIO()
    # Baris 1 'sep=;' (tanpa BOM di depan) membuat Microsoft Excel di Windows
    # otomatis memisahkan kolom ';' saat klik ganda, baik regional Indonesia maupun US.
    output.write("sep=;\r\n")
    writer = csv.writer(output, delimiter=";", lineterminator="\r\n")

    period_label = (
        f"{recap.start_date.strftime('%d/%m/%Y')} s/d {recap.end_date.strftime('%d/%m/%Y')}"
    )
    meeting_count = len(recap.meetings)

    # Blok 1: Kop / Identitas Daftar Hadir 1 Semester
    writer.writerow(["REKAPITULASI KEHADIRAN SISWA 1 SEMESTER"])
    writer.writerow(
        [
            "Semester",
            _sanitize_csv_cell(recap.semester_name),
            "Periode",
            period_label,
        ]
    )
    writer.writerow(
        [
            "Kelas",
            _sanitize_csv_cell(recap.class_name),
            "Mata Pelajaran",
            _sanitize_csv_cell(recap.subject_name),
        ]
    )
    writer.writerow(
        [
            "Guru Pengampu",
            _sanitize_csv_cell(recap.teacher_name or "-"),
            "Total Pertemuan",
            meeting_count,
        ]
    )
    writer.writerow([])

    # Blok 2: Baris Pengelompokan 3 Grup Kolom Utama
    group_row: list[str] = ["IDENTITAS PESERTA", "", "", ""]
    if meeting_count > 0:
        group_row.append("DAFTAR PERTEMUAN / TANGGAL")
        group_row.extend([""] * (meeting_count - 1))
    group_row.extend(["REKAPITULASI KEHADIRAN", "", "", "", "", "", ""])
    writer.writerow(group_row)

    # Blok 3: Header Kolom Tabel
    header = [
        "No",
        "NIS",
        "Nama Siswa",
        "Kelas",
        *[m.label for m in recap.meetings],
        "Total Pertemuan",
        "Hadir (H)",
        "Telat (T)",
        "Izin (I)",
        "Sakit (S)",
        "Alfa (A)",
        "Kehadiran (%)",
    ]
    writer.writerow([_sanitize_csv_cell(col) for col in header])

    # Blok 4: Baris Data Siswa (sudah terurut A-Z)
    sum_present = 0
    sum_late = 0
    sum_permit = 0
    sum_sick = 0
    sum_absent = 0
    sum_rate = 0.0

    for row in recap.rows:
        sum_present += row.present_count
        sum_late += row.late_count
        sum_permit += row.permit_count
        sum_sick += row.sick_count
        sum_absent += row.absent_count
        sum_rate += row.attendance_rate

        cells = [
            row.no,
            row.nis,
            row.student_name,
            row.class_name,
            *row.statuses,
            row.total_meetings,
            row.present_count,
            row.late_count,
            row.permit_count,
            row.sick_count,
            row.absent_count,
            f"{row.attendance_rate:.1f}%",
        ]
        writer.writerow([_sanitize_csv_cell(c) for c in cells])

    # Blok 5: Baris Ringkasan Total & Rata-Rata Kelas
    avg_rate = round(sum_rate / len(recap.rows), 1) if recap.rows else 0.0
    total_row: list[object] = [
        "",
        "",
        "TOTAL / RATA-RATA KELAS",
        "",
        *[""] * meeting_count,
        meeting_count,
        sum_present,
        sum_late,
        sum_permit,
        sum_sick,
        sum_absent,
        f"{avg_rate:.1f}%",
    ]
    writer.writerow(total_row)

    # Blok 6: Keterangan Kode Standar
    writer.writerow([])
    writer.writerow(
        [
            "Keterangan Kode",
            "H = Hadir",
            "T = Terlambat",
            "I = Izin",
            "S = Sakit",
            "A = Alfa",
            "- = Belum Tercatat",
        ]
    )

    filename = (
        f"rekap-{_safe_slug(recap.class_name)}-"
        f"{_safe_slug(recap.subject_name)}-"
        f"{_safe_slug(recap.semester_name)}.csv"
    )
    return filename, output.getvalue()
