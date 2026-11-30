"""Academic semester lifecycle, odd-semester class promotion, and CSV student bulk import."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import io

from fastapi import HTTPException, status
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    AcademicSemester,
    Parent,
    SchoolClass,
    Student,
    StudentEnrollmentHistory,
    User,
)
from app.schemas import (
    AcademicSemesterCreate,
    AcademicSemesterResponse,
    AcademicSemesterUpdate,
    ClassPromotionSummaryItem,
    SemesterPromotionRequest,
    SemesterPromotionResultResponse,
    StudentCsvImportResponse,
    StudentCsvImportRowError,
)
from app.security import normalize_wa_phone
from app.services.school_rules import record_audit_log


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_semester_response(row: AcademicSemester) -> AcademicSemesterResponse:
    return AcademicSemesterResponse(
        id=row.id,
        name=row.name,
        academic_year=row.academic_year,
        term=row.term,
        start_date=row.start_date,
        end_date=row.end_date,
        is_active=row.is_active,
        created_at=row.created_at,
    )


async def list_semesters(db: AsyncSession) -> list[AcademicSemesterResponse]:
    rows = (
        await db.scalars(
            select(AcademicSemester).order_by(
                AcademicSemester.is_active.desc(),
                AcademicSemester.start_date.desc(),
                AcademicSemester.created_at.desc(),
            )
        )
    ).all()
    return [_to_semester_response(r) for r in rows]


async def create_semester(
    db: AsyncSession,
    payload: AcademicSemesterCreate,
) -> AcademicSemesterResponse:
    if payload.is_active:
        await db.execute(update(AcademicSemester).values(is_active=False))

    sem = AcademicSemester(
        name=payload.name,
        academic_year=payload.academic_year,
        term=payload.term,
        start_date=payload.start_date,
        end_date=payload.end_date,
        is_active=payload.is_active,
    )
    db.add(sem)
    await db.commit()
    await db.refresh(sem)
    return _to_semester_response(sem)


async def update_semester(
    db: AsyncSession,
    semester_id: str,
    payload: AcademicSemesterUpdate,
) -> AcademicSemesterResponse:
    sem = await db.get(AcademicSemester, semester_id)
    if sem is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Data semester tidak ditemukan.",
        )

    if "name" in payload.model_fields_set and payload.name is not None:
        sem.name = payload.name
    if "academic_year" in payload.model_fields_set and payload.academic_year is not None:
        sem.academic_year = payload.academic_year
    if "term" in payload.model_fields_set and payload.term is not None:
        sem.term = payload.term
    if "start_date" in payload.model_fields_set and payload.start_date is not None:
        sem.start_date = payload.start_date
    if "end_date" in payload.model_fields_set and payload.end_date is not None:
        sem.end_date = payload.end_date

    if sem.end_date < sem.start_date:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Tanggal selesai semester tidak boleh lebih awal dari tanggal mulai.",
        )

    if "is_active" in payload.model_fields_set and payload.is_active is not None:
        if payload.is_active:
            await db.execute(
                update(AcademicSemester)
                .where(AcademicSemester.id != sem.id)
                .values(is_active=False)
            )
        sem.is_active = payload.is_active

    await db.commit()
    await db.refresh(sem)
    return _to_semester_response(sem)


async def activate_semester(
    db: AsyncSession,
    semester_id: str,
    *,
    reset_alfa_counters: bool,
    actor: User,
) -> AcademicSemesterResponse:
    sem = await db.get(AcademicSemester, semester_id)
    if sem is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Data semester tidak ditemukan.",
        )

    await db.execute(
        update(AcademicSemester)
        .where(AcademicSemester.id != sem.id)
        .values(is_active=False)
    )
    sem.is_active = True

    if reset_alfa_counters:
        await db.execute(
            update(Student)
            .where(Student.is_active.is_(True))
            .values(last_notified_alfa_count=0)
        )

    await record_audit_log(
        db,
        actor_user_id=actor.id,
        actor_name=actor.name,
        actor_role=actor.role,
        action="semester_activated",
        reason=(
            f"Mengaktifkan semester {sem.name}"
            + (" (dengan reset hitungan SP Alfa)" if reset_alfa_counters else "")
        ),
    )

    await db.commit()
    await db.refresh(sem)
    return _to_semester_response(sem)


async def _upsert_enrollment_history(
    db: AsyncSession,
    *,
    semester_id: str,
    student_id: str,
    class_id: str,
    status_value: str,
    note: str | None = None,
) -> None:
    existing = await db.scalar(
        select(StudentEnrollmentHistory).where(
            StudentEnrollmentHistory.semester_id == semester_id,
            StudentEnrollmentHistory.student_id == student_id,
        )
    )
    if existing is None:
        db.add(
            StudentEnrollmentHistory(
                semester_id=semester_id,
                student_id=student_id,
                class_id=class_id,
                status=status_value,
                note=note,
            )
        )
    else:
        existing.class_id = class_id
        existing.status = status_value
        if note is not None:
            existing.note = note


async def preview_or_execute_promotion(
    db: AsyncSession,
    payload: SemesterPromotionRequest,
    *,
    execute: bool,
    actor: User,
) -> SemesterPromotionResultResponse:
    """Preview or atomically execute odd-semester class promotion & graduation."""
    target_sem = await db.get(AcademicSemester, payload.target_semester_id)
    if target_sem is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Semester tujuan tidak ditemukan.",
        )
    if target_sem.term != "ganjil":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Kenaikan kelas & kelulusan hanya dapat dijalankan untuk Semester Ganjil (Tahun Ajaran Baru).",
        )

    source_sem: AcademicSemester | None = None
    if payload.source_semester_id is not None:
        source_sem = await db.get(AcademicSemester, payload.source_semester_id)
        if source_sem is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Semester asal tidak ditemukan.",
            )
    else:
        source_sem = await db.scalar(
            select(AcademicSemester).where(
                AcademicSemester.is_active.is_(True),
                AcademicSemester.id != target_sem.id,
            )
        )

    seen_sources: set[str] = set()
    class_ids_needed: set[str] = set()
    for m in payload.mappings:
        if m.source_class_id in seen_sources:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Setiap kelas asal hanya boleh muncul satu kali pada pemetaan.",
            )
        seen_sources.add(m.source_class_id)
        class_ids_needed.add(m.source_class_id)
        if m.target_class_id:
            class_ids_needed.add(m.target_class_id)

    classes = (
        await db.scalars(select(SchoolClass).where(SchoolClass.id.in_(class_ids_needed)))
    ).all()
    class_map = {c.id: c for c in classes}
    for cid in class_ids_needed:
        if cid not in class_map:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Kelas dengan ID '{cid}' tidak ditemukan.",
            )

    # Snapshot all active students per source class BEFORE mutating any student.class_id
    # so chained mappings (e.g. 1A -> 2A and 2A -> 3A) never collide or double-promote.
    active_students = (
        await db.scalars(
            select(Student)
            .where(
                Student.class_id.in_(seen_sources),
                Student.is_active.is_(True),
            )
            .order_by(func.lower(Student.name).asc(), Student.nis.asc())
        )
    ).all()
    students_by_source: dict[str, list[Student]] = {cid: [] for cid in seen_sources}
    for st in active_students:
        students_by_source[st.class_id].append(st)

    total_promoted = 0
    total_graduated = 0
    total_retained = 0
    summaries: list[ClassPromotionSummaryItem] = []
    now_utc = _utc_now()

    for m in payload.mappings:
        src_cls = class_map[m.source_class_id]
        tgt_cls = class_map[m.target_class_id] if m.target_class_id else None
        excluded = set(m.exclude_student_ids)
        roster = students_by_source.get(m.source_class_id, [])

        cls_promoted = 0
        cls_graduated = 0
        cls_retained = 0

        for st in roster:
            is_excluded = st.id in excluded
            if m.action == "keep" or is_excluded:
                cls_retained += 1
                if execute:
                    if source_sem is not None:
                        await _upsert_enrollment_history(
                            db,
                            semester_id=source_sem.id,
                            student_id=st.id,
                            class_id=src_cls.id,
                            status_value="retained",
                            note=f"Tetap di {src_cls.name}",
                        )
                    await _upsert_enrollment_history(
                        db,
                        semester_id=target_sem.id,
                        student_id=st.id,
                        class_id=src_cls.id,
                        status_value="retained",
                        note=f"Tinggal/tetap di {src_cls.name}",
                    )
            elif m.action == "graduate":
                cls_graduated += 1
                if execute:
                    if source_sem is not None:
                        await _upsert_enrollment_history(
                            db,
                            semester_id=source_sem.id,
                            student_id=st.id,
                            class_id=src_cls.id,
                            status_value="graduated",
                            note=f"Lulus dari {src_cls.name}",
                        )
                    st.is_active = False
                    st.enrollment_status = "graduated"
                    st.graduated_at = now_utc
            elif m.action == "promote" and tgt_cls is not None:
                cls_promoted += 1
                if execute:
                    if source_sem is not None:
                        await _upsert_enrollment_history(
                            db,
                            semester_id=source_sem.id,
                            student_id=st.id,
                            class_id=src_cls.id,
                            status_value="promoted",
                            note=f"Naik dari {src_cls.name} ke {tgt_cls.name}",
                        )
                    st.class_id = tgt_cls.id
                    st.is_active = True
                    st.enrollment_status = "active"
                    await _upsert_enrollment_history(
                        db,
                        semester_id=target_sem.id,
                        student_id=st.id,
                        class_id=tgt_cls.id,
                        status_value="active",
                        note=f"Naik dari {src_cls.name}",
                    )

        total_promoted += cls_promoted
        total_graduated += cls_graduated
        total_retained += cls_retained
        summaries.append(
            ClassPromotionSummaryItem(
                source_class_id=src_cls.id,
                source_class_name=src_cls.name,
                action=m.action,
                target_class_id=tgt_cls.id if tgt_cls else None,
                target_class_name=tgt_cls.name if tgt_cls else None,
                promoted_count=cls_promoted,
                graduated_count=cls_graduated,
                retained_count=cls_retained,
            )
        )

    if execute:
        await db.execute(
            update(AcademicSemester)
            .where(AcademicSemester.id != target_sem.id)
            .values(is_active=False)
        )
        target_sem.is_active = True

        if payload.reset_alfa_counters:
            await db.execute(
                update(Student)
                .where(Student.is_active.is_(True))
                .values(last_notified_alfa_count=0)
            )

        await record_audit_log(
            db,
            actor_user_id=actor.id,
            actor_name=actor.name,
            actor_role=actor.role,
            action="semester_promotion",
            reason=(
                f"Kenaikan kelas ke {target_sem.name}: "
                f"{total_promoted} naik kelas, {total_graduated} lulus, {total_retained} tetap."
            ),
        )
        await db.commit()

    return SemesterPromotionResultResponse(
        executed=execute,
        target_semester_id=target_sem.id,
        target_semester_name=target_sem.name,
        total_promoted=total_promoted,
        total_graduated=total_graduated,
        total_retained=total_retained,
        alfa_counters_reset=payload.reset_alfa_counters if execute else False,
        class_summaries=summaries,
    )


def _detect_csv_delimiter(sample_line: str) -> str:
    return ";" if sample_line.count(";") >= sample_line.count(",") else ","


def _normalize_header(raw: str) -> str:
    return raw.strip().lower().replace(" ", "_")


async def import_students_csv(
    db: AsyncSession,
    raw_bytes: bytes,
    *,
    dry_run: bool = False,
) -> StudentCsvImportResponse:
    """Validate and bulk-import new students + parents from CSV (; or , delimited)."""
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File CSV harus berformat UTF-8.",
        ) from exc

    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines and lines[0].strip().lower().startswith("sep="):
        lines = lines[1:]
    if len(lines) < 2:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="File CSV minimal berisi baris header dan 1 baris data siswa.",
        )

    delimiter = _detect_csv_delimiter(lines[0])
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    if not reader.fieldnames:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Header CSV tidak valid.",
        )

    header_map = {_normalize_header(h): h for h in reader.fieldnames if h}

    def _pick(row: dict[str, str | None], *aliases: str) -> str:
        for alias in aliases:
            orig_key = header_map.get(alias)
            if orig_key is not None and row.get(orig_key) is not None:
                val = (row.get(orig_key) or "").strip()
                if val:
                    return val
        return ""

    # Preload classes, existing NIS, and existing parents by normalized phone_wa
    all_classes = (await db.scalars(select(SchoolClass))).all()
    class_by_name = {c.name.strip().lower(): c for c in all_classes}

    existing_nis = {
        nis.strip().lower()
        for nis in (await db.scalars(select(Student.nis))).all()
    }
    existing_parents = {
        p.phone_wa: p for p in (await db.scalars(select(Parent))).all()
    }
    active_sem = await db.scalar(
        select(AcademicSemester).where(AcademicSemester.is_active.is_(True))
    )

    seen_nis_in_file: set[str] = set()
    errors: list[StudentCsvImportRowError] = []
    valid_rows: list[tuple[str, str, SchoolClass, str, str]] = []
    total_rows = 0

    for idx, row in enumerate(reader, start=2):
        total_rows += 1
        nis = _pick(row, "nis")
        student_name = _pick(row, "nama_siswa", "nama", "name")
        class_name = _pick(row, "kelas", "class_name", "class")
        parent_name = _pick(row, "nama_ortu", "orang_tua", "parent_name")
        raw_phone = _pick(row, "no_wa_ortu", "no_wa", "phone_wa", "wa")

        if not nis:
            errors.append(
                StudentCsvImportRowError(
                    row_number=idx, student_name=student_name or None, error="NIS wajib diisi."
                )
            )
            continue
        if not student_name:
            errors.append(
                StudentCsvImportRowError(
                    row_number=idx, nis=nis, error="Nama siswa wajib diisi."
                )
            )
            continue
        nis_key = nis.lower()
        if nis_key in existing_nis or nis_key in seen_nis_in_file:
            errors.append(
                StudentCsvImportRowError(
                    row_number=idx,
                    nis=nis,
                    student_name=student_name,
                    error="NIS sudah terdaftar atau duplikat di file CSV.",
                )
            )
            continue

        school_cls = class_by_name.get(class_name.lower())
        if school_cls is None:
            errors.append(
                StudentCsvImportRowError(
                    row_number=idx,
                    nis=nis,
                    student_name=student_name,
                    error=f"Kelas '{class_name or '-'}' tidak ditemukan di Data Sekolah.",
                )
            )
            continue

        if not parent_name:
            errors.append(
                StudentCsvImportRowError(
                    row_number=idx,
                    nis=nis,
                    student_name=student_name,
                    error="Nama orang tua wajib diisi.",
                )
            )
            continue

        try:
            normalized_phone = normalize_wa_phone(raw_phone)
        except ValueError as exc:
            errors.append(
                StudentCsvImportRowError(
                    row_number=idx,
                    nis=nis,
                    student_name=student_name,
                    error=str(exc),
                )
            )
            continue

        seen_nis_in_file.add(nis_key)
        valid_rows.append((nis, student_name, school_cls, parent_name, normalized_phone))

    created_students = 0
    created_parents = 0
    reused_parents = 0

    if not dry_run and valid_rows:
        for nis, student_name, school_cls, parent_name, phone_wa in valid_rows:
            parent = existing_parents.get(phone_wa)
            if parent is None:
                parent = Parent(name=parent_name, phone_wa=phone_wa)
                db.add(parent)
                await db.flush()
                existing_parents[phone_wa] = parent
                created_parents += 1
            else:
                reused_parents += 1

            student = Student(
                nis=nis,
                name=student_name,
                class_id=school_cls.id,
                parent_id=parent.id,
                is_active=True,
                enrollment_status="active",
            )
            db.add(student)
            await db.flush()
            created_students += 1

            if active_sem is not None:
                await _upsert_enrollment_history(
                    db,
                    semester_id=active_sem.id,
                    student_id=student.id,
                    class_id=school_cls.id,
                    status_value="active",
                    note="Import siswa baru (CSV)",
                )

        await db.commit()

    return StudentCsvImportResponse(
        dry_run=dry_run,
        total_rows=total_rows,
        valid_count=len(valid_rows),
        created_students_count=created_students,
        created_parents_count=created_parents,
        reused_parents_count=reused_parents,
        errors=errors,
    )
