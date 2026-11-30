from datetime import date, time

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import (
    Attendance,
    AttendanceSession,
    FaceEmbedding,
    Parent,
    Schedule,
    SchoolClass,
    SessionAuditLog,
    Student,
    User,
)
from app.security import create_access_token, hash_secret


async def _seed_promotion_world(db: AsyncSession) -> dict[str, object]:
    c1 = SchoolClass(name="Kelas 1A", grade_level=1)
    c2 = SchoolClass(name="Kelas 2A", grade_level=2)
    c3 = SchoolClass(name="Kelas 3A", grade_level=3)
    p1 = Parent(name="Ortu 1", phone_wa="628111000001")
    p2 = Parent(name="Ortu 2", phone_wa="628111000002")
    p3 = Parent(name="Ortu 3", phone_wa="628111000003")
    p4 = Parent(name="Ortu 4", phone_wa="628111000004")
    db.add_all([c1, c2, c3, p1, p2, p3, p4])
    await db.flush()

    s1_promote = Student(
        nis="1001",
        name="Ani Kelas 1",
        class_id=c1.id,
        parent_id=p1.id,
        last_notified_alfa_count=3,
    )
    s1_retain = Student(
        nis="1002",
        name="Budi Tinggal",
        class_id=c1.id,
        parent_id=p2.id,
        last_notified_alfa_count=2,
    )
    s2_promote = Student(
        nis="2001",
        name="Citra Kelas 2",
        class_id=c2.id,
        parent_id=p3.id,
        last_notified_alfa_count=1,
    )
    s3_grad = Student(
        nis="3001",
        name="Deni Kelas 3",
        class_id=c3.id,
        parent_id=p4.id,
        last_notified_alfa_count=4,
    )
    db.add_all([s1_promote, s1_retain, s2_promote, s3_grad])
    await db.flush()

    # Attach face embedding to graduating student to verify history preservation
    emb = FaceEmbedding(
        student_id=s3_grad.id,
        embedding=[0.01] * 512,
        image_path="faces/deni.jpg",
        quality_score=0.95,
    )
    db.add(emb)
    await db.commit()

    return {
        "c1": c1,
        "c2": c2,
        "c3": c3,
        "s1_promote": s1_promote,
        "s1_retain": s1_retain,
        "s2_promote": s2_promote,
        "s3_grad": s3_grad,
        "emb": emb,
    }


@pytest.mark.asyncio
async def test_semester_crud_and_activate_resets_alfa(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_headers: dict[str, str],
    teacher_headers: dict[str, str],
) -> None:
    world = await _seed_promotion_world(db_session)
    s1 = world["s1_promote"]
    assert isinstance(s1, Student)

    # Create Genap semester
    resp = await client.post(
        "/api/v1/admin/semesters",
        headers=admin_headers,
        json={
            "name": "2025/2026 Genap",
            "academic_year": "2025/2026",
            "term": "genap",
            "start_date": "2026-01-05",
            "end_date": "2026-06-20",
            "is_active": True,
        },
    )
    assert resp.status_code == 201, resp.text
    sem_genap = resp.json()
    assert sem_genap["is_active"] is True

    # Create Ganjil semester (inactive initially)
    resp2 = await client.post(
        "/api/v1/admin/semesters",
        headers=admin_headers,
        json={
            "name": "2026/2027 Ganjil",
            "academic_year": "2026/2027",
            "term": "ganjil",
            "start_date": "2026-07-13",
            "end_date": "2026-12-19",
            "is_active": False,
        },
    )
    assert resp2.status_code == 201
    sem_ganjil = resp2.json()

    # Teacher can list semesters
    list_resp = await client.get("/api/v1/semesters", headers=teacher_headers)
    assert list_resp.status_code == 200
    assert len(list_resp.json()) == 2

    # Activate ganjil with reset_alfa_counters=True
    act_resp = await client.post(
        f"/api/v1/admin/semesters/{sem_ganjil['id']}/activate",
        headers=admin_headers,
        json={"reset_alfa_counters": True},
    )
    assert act_resp.status_code == 200
    assert act_resp.json()["is_active"] is True

    await db_session.refresh(s1)
    assert s1.last_notified_alfa_count == 0


@pytest.mark.asyncio
async def test_odd_semester_chained_promotion_graduation_and_retention(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    world = await _seed_promotion_world(db_session)
    c1: SchoolClass = world["c1"]  # type: ignore[assignment]
    c2: SchoolClass = world["c2"]  # type: ignore[assignment]
    c3: SchoolClass = world["c3"]  # type: ignore[assignment]
    s1_promote: Student = world["s1_promote"]  # type: ignore[assignment]
    s1_retain: Student = world["s1_retain"]  # type: ignore[assignment]
    s2_promote: Student = world["s2_promote"]  # type: ignore[assignment]
    s3_grad: Student = world["s3_grad"]  # type: ignore[assignment]

    genap = (
        await client.post(
            "/api/v1/admin/semesters",
            headers=admin_headers,
            json={
                "name": "2025/2026 Genap",
                "academic_year": "2025/2026",
                "term": "genap",
                "start_date": "2026-01-05",
                "end_date": "2026-06-20",
                "is_active": True,
            },
        )
    ).json()
    ganjil = (
        await client.post(
            "/api/v1/admin/semesters",
            headers=admin_headers,
            json={
                "name": "2026/2027 Ganjil",
                "academic_year": "2026/2027",
                "term": "ganjil",
                "start_date": "2026-07-13",
                "end_date": "2026-12-19",
                "is_active": False,
            },
        )
    ).json()

    # Reject non-ganjil target semester
    bad_resp = await client.post(
        "/api/v1/admin/semesters/promote/preview",
        headers=admin_headers,
        json={
            "target_semester_id": genap["id"],
            "mappings": [
                {"source_class_id": c1.id, "action": "promote", "target_class_id": c2.id}
            ],
        },
    )
    assert bad_resp.status_code == 400

    # Chained mappings: 1A -> 2A (with s1_retain excluded), 2A -> 3A, 3A -> graduate
    promo_payload = {
        "source_semester_id": genap["id"],
        "target_semester_id": ganjil["id"],
        "reset_alfa_counters": True,
        "mappings": [
            {
                "source_class_id": c1.id,
                "action": "promote",
                "target_class_id": c2.id,
                "exclude_student_ids": [s1_retain.id],
            },
            {
                "source_class_id": c2.id,
                "action": "promote",
                "target_class_id": c3.id,
            },
            {
                "source_class_id": c3.id,
                "action": "graduate",
            },
        ],
    }

    # Preview must NOT mutate database
    prev_resp = await client.post(
        "/api/v1/admin/semesters/promote/preview",
        headers=admin_headers,
        json=promo_payload,
    )
    assert prev_resp.status_code == 200, prev_resp.text
    prev_data = prev_resp.json()
    assert prev_data["executed"] is False
    assert prev_data["total_promoted"] == 2
    assert prev_data["total_graduated"] == 1
    assert prev_data["total_retained"] == 1

    await db_session.refresh(s1_promote)
    assert s1_promote.class_id == c1.id

    # Execute promotion atomically
    exec_resp = await client.post(
        "/api/v1/admin/semesters/promote/execute",
        headers=admin_headers,
        json=promo_payload,
    )
    assert exec_resp.status_code == 200, exec_resp.text
    exec_data = exec_resp.json()
    assert exec_data["executed"] is True
    assert exec_data["total_promoted"] == 2
    assert exec_data["total_graduated"] == 1
    assert exec_data["total_retained"] == 1
    assert exec_data["alfa_counters_reset"] is True

    for st in (s1_promote, s1_retain, s2_promote, s3_grad):
        await db_session.refresh(st)

    # Zero double-promotion: s1_promote moved 1A -> 2A (NOT 3A!)
    assert s1_promote.class_id == c2.id
    assert s1_promote.is_active is True
    assert s1_promote.last_notified_alfa_count == 0

    # Excluded student stayed in 1A
    assert s1_retain.class_id == c1.id
    assert s1_retain.is_active is True

    # Class 2 moved 2A -> 3A
    assert s2_promote.class_id == c3.id
    assert s2_promote.is_active is True

    # Class 3 graduated while preserving face embeddings
    assert s3_grad.is_active is False
    assert s3_grad.enrollment_status == "graduated"
    assert s3_grad.graduated_at is not None

    emb_count = len(
        (
            await db_session.scalars(
                select(FaceEmbedding).where(FaceEmbedding.student_id == s3_grad.id)
            )
        ).all()
    )
    assert emb_count == 1

    audit = await db_session.scalar(
        select(SessionAuditLog).where(SessionAuditLog.action == "semester_promotion")
    )
    assert audit is not None


@pytest.mark.asyncio
async def test_bulk_csv_student_import_dry_run_and_commit(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    c1 = SchoolClass(name="Kelas 1A", grade_level=1)
    db_session.add(c1)
    await db_session.commit()

    csv_text = (
        "nis;nama_siswa;kelas;nama_ortu;no_wa_ortu\n"
        "26001;Alya Putri;Kelas 1A;Ibu Rina;081234567890\n"
        "26002;Bagas Pratama;Kelas 1A;Ibu Rina;+62 812-3456-7890\n"
        "26003;Salah Kelas;Kelas 9Z;Pak Budi;081299998888\n"
        "26001;Duplikat NIS;Kelas 1A;Pak Doni;081277776666\n"
    )

    # Dry run first
    dry_resp = await client.post(
        "/api/v1/admin/students/import-csv?dry_run=true",
        headers=admin_headers,
        files={"file": ("siswa_baru.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert dry_resp.status_code == 200, dry_resp.text
    dry_data = dry_resp.json()
    assert dry_data["dry_run"] is True
    assert dry_data["total_rows"] == 4
    assert dry_data["valid_count"] == 2
    assert dry_data["created_students_count"] == 0
    assert len(dry_data["errors"]) == 2

    # Ensure DB still empty
    assert len((await db_session.scalars(select(Student))).all()) == 0

    # Actual commit
    run_resp = await client.post(
        "/api/v1/admin/students/import-csv?dry_run=false",
        headers=admin_headers,
        files={"file": ("siswa_baru.csv", csv_text.encode("utf-8"), "text/csv")},
    )
    assert run_resp.status_code == 200, run_resp.text
    run_data = run_resp.json()
    assert run_data["dry_run"] is False
    assert run_data["created_students_count"] == 2
    assert run_data["created_parents_count"] == 1
    assert run_data["reused_parents_count"] == 1
    assert len(run_data["errors"]) == 2

    students = (await db_session.scalars(select(Student))).all()
    assert len(students) == 2


@pytest.mark.asyncio
async def test_teacher_semester_recap_inval_az_sort_and_semicolon_csv(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    seeded_teacher: User,
    test_settings: Settings,
    admin_headers: dict[str, str],
    teacher_headers: dict[str, str],
) -> None:
    # Create substitute teacher and unrelated teacher
    sub_teacher = User(
        name="Guru Inval",
        email="inval@sekolah.sch.id",
        password_hash=hash_secret("guru123"),
        role="teacher",
    )
    other_teacher = User(
        name="Guru Lain",
        email="lain@sekolah.sch.id",
        password_hash=hash_secret("guru123"),
        role="teacher",
    )
    c1 = SchoolClass(name="Kelas 1A", grade_level=1)
    p = Parent(name="Ortu A", phone_wa="628130000001")
    db_session.add_all([sub_teacher, other_teacher, c1, p])
    await db_session.flush()

    # Deliberately mixed case & non-alphabetical insertion order
    st_z = Student(nis="004", name="zaki", class_id=c1.id, parent_id=p.id)
    st_b = Student(nis="002", name="budi", class_id=c1.id, parent_id=p.id)
    st_a = Student(nis="001", name="Andi", class_id=c1.id, parent_id=p.id)
    st_c = Student(nis="003", name="Candra", class_id=c1.id, parent_id=p.id)
    db_session.add_all([st_z, st_b, st_a, st_c])
    await db_session.flush()

    sched = Schedule(
        class_id=c1.id,
        teacher_id=seeded_teacher.id,
        subject_name="Matematika",
        day_of_week=1,
        start_time=time(8, 0),
        end_time=time(9, 30),
    )
    db_session.add(sched)
    await db_session.flush()

    # Create active semester
    sem_resp = await client.post(
        "/api/v1/admin/semesters",
        headers=admin_headers,
        json={
            "name": "2026/2027 Ganjil",
            "academic_year": "2026/2027",
            "term": "ganjil",
            "start_date": "2026-07-01",
            "end_date": "2026-12-31",
            "is_active": True,
        },
    )
    assert sem_resp.status_code == 201
    sem_id = sem_resp.json()["id"]

    # Meeting 1 opened by original teacher; Meeting 2 opened by substitute (Inval) teacher
    sess1 = AttendanceSession(
        session_type="subject",
        schedule_id=sched.id,
        class_id=c1.id,
        teacher_id=seeded_teacher.id,
        session_date=date(2026, 8, 3),
        status="closed",
    )
    sess2 = AttendanceSession(
        session_type="subject",
        schedule_id=sched.id,
        class_id=c1.id,
        teacher_id=sub_teacher.id,
        session_date=date(2026, 8, 10),
        status="closed",
    )
    db_session.add_all([sess1, sess2])
    await db_session.flush()

    db_session.add_all(
        [
            Attendance(
                session_id=sess1.id,
                student_id=st_a.id,
                status="present",
                verification_method="manual_teacher",
            ),
            Attendance(
                session_id=sess1.id,
                student_id=st_b.id,
                status="late",
                verification_method="manual_teacher",
            ),
            Attendance(
                session_id=sess1.id,
                student_id=st_c.id,
                status="absent",
                verification_method="manual_teacher",
            ),
            # st_z intentionally has no record on sess1 -> should render "-"
            Attendance(
                session_id=sess2.id,
                student_id=st_a.id,
                status="present",
                verification_method="manual_teacher",
            ),
            Attendance(
                session_id=sess2.id,
                student_id=st_b.id,
                status="sick",
                verification_method="manual_teacher",
            ),
            Attendance(
                session_id=sess2.id,
                student_id=st_c.id,
                status="permit",
                verification_method="manual_teacher",
            ),
            Attendance(
                session_id=sess2.id,
                student_id=st_z.id,
                status="present",
                verification_method="manual_teacher",
            ),
        ]
    )
    await db_session.commit()

    # Check A-Z ordering on session detail too (Poin 13)
    det_resp = await client.get(f"/api/v1/sessions/{sess1.id}", headers=teacher_headers)
    assert det_resp.status_code == 200
    det_names = [item["student_name"] for item in det_resp.json()["students"]]
    assert det_names == ["Andi", "budi", "Candra", "zaki"]

    # List recap courses for teacher
    courses_resp = await client.get("/api/v1/teacher/recap/courses", headers=teacher_headers)
    assert courses_resp.status_code == 200
    courses = courses_resp.json()
    assert len(courses) == 1
    assert courses[0]["subject_name"] == "Matematika"

    # Unrelated teacher gets 403
    other_token = create_access_token(
        other_teacher.id, other_teacher.role, settings=test_settings
    )
    forbid_resp = await client.get(
        "/api/v1/teacher/recap/semester",
        headers={"Authorization": f"Bearer {other_token}"},
        params={"class_id": c1.id, "subject_name": "Matematika", "semester_id": sem_id},
    )
    assert forbid_resp.status_code == 403

    # Original teacher gets full recap INCLUDING substitute teacher's session
    recap_resp = await client.get(
        "/api/v1/teacher/recap/semester",
        headers=teacher_headers,
        params={"class_id": c1.id, "subject_name": "Matematika", "semester_id": sem_id},
    )
    assert recap_resp.status_code == 200, recap_resp.text
    recap = recap_resp.json()
    assert [m["label"] for m in recap["meetings"]] == ["03/08/2026", "10/08/2026"]
    assert [r["student_name"] for r in recap["rows"]] == ["Andi", "budi", "Candra", "zaki"]

    by_name = {r["student_name"]: r for r in recap["rows"]}
    assert by_name["Andi"]["statuses"] == ["H", "H"]
    assert by_name["Andi"]["attendance_rate"] == 100.0
    assert by_name["budi"]["statuses"] == ["T", "S"]
    assert by_name["budi"]["attendance_rate"] == 50.0
    assert by_name["Candra"]["statuses"] == ["A", "I"]
    assert by_name["Candra"]["attendance_rate"] == 0.0
    assert by_name["zaki"]["statuses"] == ["-", "H"]
    assert by_name["zaki"]["attendance_rate"] == 50.0

    # Export Excel ';' CSV with sep=;, school header block, 3 column groups, total row & legend
    csv_resp = await client.get(
        "/api/v1/teacher/recap/semester.csv",
        headers=teacher_headers,
        params={"class_id": c1.id, "subject_name": "Matematika", "semester_id": sem_id},
    )
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    raw_bytes = csv_resp.content
    assert raw_bytes.startswith(b"sep=;\r\n")
    lines = raw_bytes.decode("utf-8").splitlines()
    assert lines[0] == "sep=;"
    assert lines[1] == "REKAPITULASI KEHADIRAN SISWA 1 SEMESTER"
    assert lines[2] == "Semester;2026/2027 Ganjil;Periode;01/07/2026 s/d 31/12/2026"
    assert lines[3] == "Kelas;Kelas 1A;Mata Pelajaran;Matematika"
    assert lines[4] == "Guru Pengampu;Budi Santoso;Total Pertemuan;2"
    assert lines[6] == (
        "IDENTITAS PESERTA;;;;DAFTAR PERTEMUAN / TANGGAL;;REKAPITULASI KEHADIRAN;;;;;;"
    )
    assert lines[7] == (
        "No;NIS;Nama Siswa;Kelas;03/08/2026;10/08/2026;"
        "Total Pertemuan;Hadir (H);Telat (T);Izin (I);Sakit (S);Alfa (A);Kehadiran (%)"
    )
    assert lines[8] == "1;001;Andi;Kelas 1A;H;H;2;2;0;0;0;0;100.0%"
    assert lines[11] == "4;004;zaki;Kelas 1A;-;H;2;1;0;0;0;0;50.0%"
    assert lines[12] == ";;TOTAL / RATA-RATA KELAS;;;;2;3;1;1;1;1;50.0%"
    assert lines[14].startswith("Keterangan Kode;H = Hadir;")
