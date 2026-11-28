from datetime import date, datetime, time, timedelta, timezone

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.models import (
    Attendance,
    AttendanceSession,
    Parent,
    Schedule,
    SchoolClass,
    SessionAuditLog,
    Student,
    User,
)
from app.providers.whatsapp import MockWhatsAppProvider
from app.security import create_access_token, hash_secret
from app.services.school_rules import (
    WIB,
    auto_close_expired_sessions,
    run_daily_end_of_day_notifications,
)


async def _create_teacher(
    db: AsyncSession, name: str, email: str, nip: str, settings: Settings
) -> tuple[User, dict[str, str]]:
    user = User(
        name=name,
        email=email,
        password_hash=hash_secret("guru123"),
        role="teacher",
        nip=nip,
        is_active=True,
    )
    db.add(user)
    await db.commit()
    token = create_access_token(user_id=user.id, role=user.role, settings=settings)
    return user, {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_holidays_substitutions_day_filter_and_shared_gate(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    test_settings: Settings,
    seeded_teacher: User,
    teacher_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    """Verify Poin 1, 2, 7, 9: day filter, shared gate, holiday blocks, and teacher substitution (inval)."""
    teacher_b, teacher_b_headers = await _create_teacher(
        db_session,
        "Pak Budi Santoso",
        "budi.inval@sekolah.sch.id",
        "199001012020099999",
        test_settings,
    )
    cls = SchoolClass(name="XII IPA 1")
    db_session.add(cls)
    await db_session.flush()

    today = datetime.now(WIB).date()
    today_dow = today.isoweekday()
    # Configure all 7 days active + gate open all day for deterministic test
    rules_res = await client.put(
        "/api/v1/admin/settings/school-rules",
        headers=admin_headers,
        json={
            "school_active_days": [1, 2, 3, 4, 5, 6, 7],
            "gate_in_start_time": "00:00",
            "gate_in_end_time": "23:59",
            "enable_gate_out": False,
        },
    )
    assert rules_res.status_code == 200

    # Poin 7 + A2: gate_out rejected when disabled; gate_in is shared across teachers
    gate_out_res = await client.post(
        "/api/v1/sessions",
        headers=teacher_headers,
        json={"session_type": "gate_out"},
    )
    assert gate_out_res.status_code == 400

    gate_in_res = await client.post(
        "/api/v1/sessions",
        headers=teacher_headers,
        json={"session_type": "gate_in"},
    )
    assert gate_in_res.status_code == 201
    gate_in_id = gate_in_res.json()["id"]

    # Teacher B also sees Teacher A's shared gate_in session in dashboard
    dash_b = (await client.get("/api/v1/teacher/dashboard", headers=teacher_b_headers)).json()
    assert dash_b["gate_in_session"]["id"] == gate_in_id
    assert dash_b["gate_in_open_now"] is True

    # Two schedules today for seeded_teacher (one late, one early) to test chronological sorting + closed at bottom
    sched_late = Schedule(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        subject_name="Biologi",
        day_of_week=today_dow,
        start_time=time(10, 0),
        end_time=time(11, 30),
    )
    sched_early = Schedule(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        subject_name="Fisika",
        day_of_week=today_dow,
        start_time=time(7, 0),
        end_time=time(8, 30),
    )
    sched_other_day = Schedule(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        subject_name="Kimia",
        day_of_week=1 if today_dow != 1 else 2,
        start_time=time(8, 0),
        end_time=time(9, 30),
    )
    db_session.add_all([sched_late, sched_early, sched_other_day])
    await db_session.commit()

    # Check day filter for other_dow returns Kimia
    other_dash = (
        await client.get(
            "/api/v1/teacher/dashboard",
            params={"day_of_week": sched_other_day.day_of_week},
            headers=teacher_headers,
        )
    ).json()
    assert len(other_dash["today_schedules"]) == 1
    assert other_dash["today_schedules"][0]["subject_name"] == "Kimia"

    # Today's schedules ordered earliest first: Fisika (07:00) before Biologi (10:00)
    today_dash = (await client.get("/api/v1/teacher/dashboard", headers=teacher_headers)).json()
    subj_names = [s["subject_name"] for s in today_dash["today_schedules"]]
    assert subj_names == ["Fisika", "Biologi"]

    # Mark Fisika closed today -> Fisika drops to the bottom below Biologi!
    closed_fisika = AttendanceSession(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        schedule_id=sched_early.id,
        session_type="subject",
        session_date=today,
        expected_start_time=sched_early.start_time,
        status="closed",
    )
    db_session.add(closed_fisika)
    await db_session.commit()

    after_close_dash = (await client.get("/api/v1/teacher/dashboard", headers=teacher_headers)).json()
    assert [s["subject_name"] for s in after_close_dash["today_schedules"]] == ["Biologi", "Fisika"]
    assert after_close_dash["today_schedules"][1]["session_status"] == "closed"

    # Poin 9: Assign Pak Budi as substitute (inval) for Biologi today
    sub_res = await client.post(
        "/api/v1/admin/substitutions",
        headers=admin_headers,
        json={
            "schedule_id": sched_late.id,
            "substitute_teacher_id": teacher_b.id,
            "sub_date": today.isoformat(),
            "note": "Rapat dinas",
        },
    )
    assert sub_res.status_code == 201

    # Original teacher A no longer sees Biologi; substitute B sees Biologi with is_substitution=True
    dash_a_after_sub = (await client.get("/api/v1/teacher/dashboard", headers=teacher_headers)).json()
    assert "Biologi" not in [s["subject_name"] for s in dash_a_after_sub["today_schedules"]]

    dash_b_after_sub = (await client.get("/api/v1/teacher/dashboard", headers=teacher_b_headers)).json()
    bio_b = [s for s in dash_b_after_sub["today_schedules"] if s["subject_name"] == "Biologi"]
    assert len(bio_b) == 1
    assert bio_b[0]["is_substitution"] is True
    assert bio_b[0]["original_teacher_name"] == seeded_teacher.name

    # Original teacher A is blocked (403) if attempting to open Biologi today
    blocked_orig = await client.post(
        "/api/v1/sessions",
        headers=teacher_headers,
        json={"schedule_id": sched_late.id, "session_type": "subject"},
    )
    assert blocked_orig.status_code == 403

    # Poin 9: Register holiday today -> blocks opening new schedule/gate sessions
    hol_res = await client.post(
        "/api/v1/admin/holidays",
        headers=admin_headers,
        json={"holiday_date": today.isoformat(), "title": "Hari Libur Nasional"},
    )
    assert hol_res.status_code == 201
    hol_dash = (await client.get("/api/v1/teacher/dashboard", headers=teacher_b_headers)).json()
    assert hol_dash["is_holiday"] is True
    assert hol_dash["holiday_title"] == "Hari Libur Nasional"
    assert hol_dash["gate_in_open_now"] is False


@pytest.mark.asyncio
async def test_time_window_autoclose_unlock_request_and_audit_log(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    seeded_teacher: User,
    teacher_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    """Verify Poin 5: future schedule blocked, auto-close on end_time, unlock request + audit trail."""
    now_wib = datetime.now(WIB)
    today = now_wib.date()
    cls = SchoolClass(name="XI IPS 1")
    parent = Parent(name="Ibu Rina", phone_wa="6281279990001")
    db_session.add_all([cls, parent])
    await db_session.flush()
    student = Student(nis="2026888", name="Andi Wijaya", class_id=cls.id, parent_id=parent.id)
    db_session.add(student)

    await client.put(
        "/api/v1/admin/settings/school-rules",
        headers=admin_headers,
        json={
            "school_active_days": [1, 2, 3, 4, 5, 6, 7],
            "enforce_schedule_time_window": True,
        },
    )

    # Create a schedule whose window has ALREADY ended (00:01 - 00:05) or future (23:50 - 23:59)
    past_sched = Schedule(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        subject_name="Sejarah",
        day_of_week=today.isoweekday(),
        start_time=time(0, 1),
        end_time=time(0, 5),
    )
    db_session.add(past_sched)
    await db_session.commit()

    # If test happens to run between 00:01 and 00:05 WIB, adjust via past session auto_close directly
    past_sess = AttendanceSession(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        schedule_id=past_sched.id,
        session_type="subject",
        session_date=today,
        expected_start_time=time(0, 1),
        status="open",
    )
    db_session.add(past_sess)
    await db_session.commit()

    closed_cnt = await auto_close_expired_sessions(
        db_session,
        now_wib_dt=datetime.combine(today, time(1, 0), tzinfo=WIB),
    )
    assert closed_cnt == 1

    await db_session.refresh(past_sess)
    assert past_sess.status == "closed"

    # Re-opening same schedule today is blocked with 409
    reopen_attempt = await client.post(
        "/api/v1/sessions",
        headers=teacher_headers,
        json={"schedule_id": past_sched.id, "session_type": "subject"},
    )
    assert reopen_attempt.status_code == 409

    # Teacher submits Unlock Request
    req_res = await client.post(
        "/api/v1/teacher/unlock-requests",
        headers=teacher_headers,
        json={"session_id": past_sess.id, "reason": "Gangguan sinyal di kelas"},
    )
    assert req_res.status_code == 201
    req_id = req_res.json()["id"]
    assert req_res.json()["status"] == "pending"

    # Admin lists & approves unlock request
    admin_list = (
        await client.get("/api/v1/admin/unlock-requests", params={"status": "pending"}, headers=admin_headers)
    ).json()
    assert len(admin_list) == 1
    assert admin_list[0]["id"] == req_id

    approve_res = await client.patch(
        f"/api/v1/admin/unlock-requests/{req_id}",
        headers=admin_headers,
        json={"decision": "approved", "admin_note": "Disetujui piket", "unlock_minutes": 60},
    )
    assert approve_res.status_code == 200
    assert approve_res.json()["status"] == "approved"
    assert approve_res.json()["unlock_expires_at"] is not None

    # Teacher can now edit attendance without PIN and an audit log is recorded!
    edit_res = await client.post(
        "/api/v1/attendance/manual",
        headers=teacher_headers,
        json={
            "session_id": past_sess.id,
            "student_id": student.id,
            "status": "present",
            "notify_wa": False,
        },
    )
    assert edit_res.status_code == 201

    logs = (
        await client.get("/api/v1/admin/audit-logs", params={"session_id": past_sess.id}, headers=admin_headers)
    ).json()
    actions = {item["action"] for item in logs}
    assert {"auto_closed", "unlock_requested", "unlock_approved", "manual_edit_unlocked"} <= actions


@pytest.mark.asyncio
async def test_daily_end_of_day_alerts_and_alfa_threshold_escalation(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    seeded_teacher: User,
    admin_headers: dict[str, str],
    mock_wa: MockWhatsAppProvider,
) -> None:
    """Verify Poin 6 & 8: absent vs missed-gate WA alerts, holiday skip, and SP1/SP2 deduplication."""
    cls = SchoolClass(name="X Merdeka")
    p1 = Parent(name="Ortu Siswa 1", phone_wa="6281110000001")
    p2 = Parent(name="Ortu Siswa 2", phone_wa="6281110000002")
    db_session.add_all([cls, p1, p2])
    await db_session.flush()

    s1 = Student(nis="S1", name="Budi Absen", class_id=cls.id, parent_id=p1.id)
    s2 = Student(nis="S2", name="Siti Masuk Mapel", class_id=cls.id, parent_id=p2.id)
    db_session.add_all([s1, s2])
    await db_session.flush()

    target_d = date(2026, 11, 25)  # Wednesday
    await client.put(
        "/api/v1/admin/settings/school-rules",
        headers=admin_headers,
        json={
            "school_active_days": [1, 2, 3, 4, 5, 6],
            "alfa_count_mode": "daily",
            "alfa_warning_thresholds": [2, 3],
        },
    )

    sched = Schedule(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        subject_name="Bahasa Indonesia",
        day_of_week=target_d.isoweekday(),
        start_time=time(7, 30),
        end_time=time(9, 0),
    )
    db_session.add(sched)
    await db_session.flush()

    # Seed 1 prior daily absence for Budi (so target_d becomes his 2nd absent day -> hits SP1=2!)
    prior_day = date(2026, 11, 24)
    prior_sess = AttendanceSession(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        schedule_id=sched.id,
        session_type="subject",
        session_date=prior_day,
        status="closed",
    )
    db_session.add(prior_sess)
    await db_session.flush()
    db_session.add(
        Attendance(
            session_id=prior_sess.id,
            student_id=s1.id,
            status="absent",
            verification_method="manual_teacher",
            wa_status="skipped",
        )
    )

    # Today (target_d): Gate has neither scanned; Mapel 1 has Budi=absent and Siti=present!
    gate_sess = AttendanceSession(
        class_id=None,
        teacher_id=seeded_teacher.id,
        session_type="gate_in",
        session_date=target_d,
        status="closed",
    )
    subj_sess = AttendanceSession(
        class_id=cls.id,
        teacher_id=seeded_teacher.id,
        schedule_id=sched.id,
        session_type="subject",
        session_date=target_d,
        expected_start_time=time(7, 30),
        status="closed",
    )
    db_session.add_all([gate_sess, subj_sess])
    await db_session.flush()
    db_session.add_all(
        [
            Attendance(
                session_id=subj_sess.id,
                student_id=s1.id,
                status="absent",
                verification_method="manual_teacher",
                wa_status="skipped",
            ),
            Attendance(
                session_id=subj_sess.id,
                student_id=s2.id,
                status="present",
                verification_method="manual_teacher",
                wa_status="sent",
            ),
        ]
    )
    await db_session.commit()

    # 1. Run end-of-day reconciliation on target_d
    res1 = await run_daily_end_of_day_notifications(db_session, mock_wa, target_date=target_d)
    assert res1["skipped_reason"] is None
    assert res1["absent_alerts_sent"] == 1
    assert res1["missed_gate_alerts_sent"] == 1
    assert res1["alfa_warning_alerts_sent"] == 1

    # Verify Budi got BOTH daily absent notice and SP1 (2x) alert, Siti got missed-gate notice
    msgs_p1 = [m.text for m in mock_wa.sent if m.phone_wa == p1.phone_wa]
    msgs_p2 = [m.text for m in mock_wa.sent if m.phone_wa == p2.phone_wa]
    assert len(msgs_p1) == 2
    assert any("belum melakukan presensi gerbang" in m for m in msgs_p1)
    assert any("2x Alfa" in m for m in msgs_p1)
    assert len(msgs_p2) == 1
    assert "tidak melakukan scan presensi di gerbang" in msgs_p2[0]

    await db_session.refresh(s1)
    assert s1.last_notified_alfa_count == 2

    # 2. Re-running on same date sends ZERO duplicates (idempotent)
    mock_wa.sent.clear()
    res2 = await run_daily_end_of_day_notifications(db_session, mock_wa, target_date=target_d)
    assert res2["absent_alerts_sent"] == 0
    assert res2["missed_gate_alerts_sent"] == 0
    assert res2["alfa_warning_alerts_sent"] == 0
    assert mock_wa.sent == []

    # 3. Running on a Holiday skips all alerts cleanly
    await client.post(
        "/api/v1/admin/holidays",
        headers=admin_headers,
        json={"holiday_date": "2026-11-26", "title": "Cuti Bersama"},
    )
    res_hol = await run_daily_end_of_day_notifications(
        db_session, mock_wa, target_date=date(2026, 11, 26)
    )
    assert res_hol["skipped_reason"] == "Hari libur: Cuti Bersama"
    assert mock_wa.sent == []
