import asyncio
from io import BytesIO
import time
from typing import Any

import httpx
import numpy as np
from PIL import Image
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.database as database_mod
from app.config import Settings, get_settings
from app.database import Base, create_engine_and_session, get_db
from app.main import create_app
from app.models import (
    Attendance,
    FaceEmbedding,
    Parent,
    SchoolClass,
    Student,
    User,
)
from app.providers.face_engine import (
    EMBEDDING_DIM,
    DeterministicFaceEngine,
    cosine_similarity,
)
from app.providers.whatsapp import (
    MockWhatsAppProvider,
    WahaWhatsAppProvider,
    WhatsAppRateLimiter,
    create_whatsapp_provider,
)
from app.schemas import SchoolRulesSettingsUpdateRequest
from app.security import create_access_token, hash_secret
from app.services.face_index import (
    FaceIndexCache,
    _FaceIndexSnapshot,
    bump_face_index_version,
)
from app.services.school_rules import save_school_rules
from app.services.wa_queue import AttendanceWaJob, WhatsAppNotificationQueue


def _make_png(seed: int, size: tuple[int, int] = (128, 128)) -> bytes:
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 256, size=(size[1], size[0], 3), dtype=np.uint8)
    buf = BytesIO()
    Image.fromarray(arr, mode="RGB").save(buf, format="PNG")
    return buf.getvalue()


async def test_face_index_cache_vectorized_matching_and_invalidation(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    admin_headers: dict[str, str],
) -> None:
    """Verify vectorized NumPy matching, cache hit reuse, cross-worker invalidation, and 7,500-vector speed."""
    engine = DeterministicFaceEngine()

    class_a = SchoolClass(name="XII IPA 1")
    class_b = SchoolClass(name="XII IPA 2")
    parent_a = Parent(name="Orang Tua A", phone_wa="6281270000001")
    parent_b = Parent(name="Orang Tua B", phone_wa="6281270000002")
    db_session.add_all([class_a, class_b, parent_a, parent_b])
    await db_session.flush()

    student_a = Student(
        nis="SCALE-001",
        name="Andi Pratama",
        class_id=class_a.id,
        parent_id=parent_a.id,
        is_active=True,
    )
    student_b = Student(
        nis="SCALE-002",
        name="Bunga Citra",
        class_id=class_b.id,
        parent_id=parent_b.id,
        is_active=True,
    )
    db_session.add_all([student_a, student_b])
    await db_session.flush()

    vec_a = engine.extract_single_face(_make_png(seed=101)).embedding
    vec_b = engine.extract_single_face(_make_png(seed=202)).embedding
    db_session.add_all(
        [
            FaceEmbedding(
                student_id=student_a.id,
                image_path="faces/scale_a.jpg",
                embedding=vec_a,
                quality_score=0.96,
            ),
            FaceEmbedding(
                student_id=student_b.id,
                image_path="faces/scale_b.jpg",
                embedding=vec_b,
                quality_score=0.96,
            ),
        ]
    )
    await db_session.commit()

    # Two independent worker caches sharing the same DB
    worker1_cache = FaceIndexCache(ttl_seconds=60.0)
    worker2_cache = FaceIndexCache(ttl_seconds=60.0)

    # 1. First lookup builds snapshot; second lookup hits RAM cache without reloading
    matched_id, score, count = await worker1_cache.match_best(db_session, vec_a, class_id=None)
    assert matched_id == student_a.id
    assert count == 2
    assert score == pytest.approx(cosine_similarity(vec_a, vec_a), abs=1e-4)
    assert worker1_cache.reload_count == 1

    matched_cls, score_cls, count_cls = await worker1_cache.match_best(
        db_session, vec_b, class_id=class_b.id
    )
    assert matched_cls == student_b.id
    assert count_cls == 1
    assert score_cls == pytest.approx(cosine_similarity(vec_b, vec_b), abs=1e-4)
    assert worker1_cache.reload_count == 1  # Cache hit!

    # Warm worker2 cache as well
    matched_w2, _, _ = await worker2_cache.match_best(db_session, vec_a, class_id=None)
    assert matched_w2 == student_a.id
    assert worker2_cache.reload_count == 1

    # 2. Admin deactivates student_a via API -> bumps DB face_index_version -> worker2 immediately reloads
    deact_res = await client.put(
        f"/api/v1/students/{student_a.id}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact_res.status_code == 200

    matched_after, _, count_after = await worker2_cache.match_best(
        db_session, vec_a, class_id=None
    )
    assert worker2_cache.reload_count == 2
    assert count_after == 1
    assert matched_after == student_b.id

    # 3. Direct bump_face_index_version invalidates local cache and bumps DB version
    student_a.is_active = True
    await bump_face_index_version(db_session, worker1_cache)
    await db_session.commit()
    assert worker1_cache._snapshot is None
    matched_restored, _, count_restored = await worker2_cache.match_best(
        db_session, vec_a, class_id=None
    )
    assert worker2_cache.reload_count == 3
    assert count_restored == 2
    assert matched_restored == student_a.id

    # 4. 7,500 x 512 float32 matrix benchmark (1,500 students x 5 photos)
    rng = np.random.default_rng(2026)
    raw_matrix = rng.standard_normal((7500, EMBEDDING_DIM)).astype(np.float32)
    norms = np.linalg.norm(raw_matrix, axis=1, keepdims=True)
    unit_matrix = raw_matrix / norms
    target_idx = 5432
    query = unit_matrix[target_idx].tolist()

    bench_cache = FaceIndexCache(ttl_seconds=60.0)
    bench_cache._snapshot = _FaceIndexSnapshot(
        matrix=unit_matrix,
        student_ids=tuple(f"stu-{i // 5}" for i in range(7500)),
        class_ids=tuple(f"cls-{i % 45}" for i in range(7500)),
        class_row_indices={},
        built_at=time.monotonic(),
        db_version=await bench_cache._fetch_db_version(db_session),
    )

    t0 = time.perf_counter()
    best_id, best_score, total_n = await bench_cache.match_best(db_session, query, class_id=None)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    assert best_id == f"stu-{target_idx // 5}"
    assert total_n == 7500
    assert best_score == pytest.approx(1.0, abs=1e-4)
    assert elapsed_ms < 200.0


def test_postgresql_engine_pool_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify PostgreSQL receives tuned async pool settings while SQLite omits them."""
    captured: list[tuple[str, dict[str, Any]]] = []

    class _DummyEngine:
        sync_engine = object()

    def _fake_create_async_engine(url: str, **kwargs: Any) -> Any:
        captured.append((url, kwargs))
        return _DummyEngine()

    monkeypatch.setattr(database_mod, "create_async_engine", _fake_create_async_engine)
    monkeypatch.setattr(database_mod.event, "listen", lambda *_args, **_kwargs: None)

    pg_url = "postgresql+asyncpg://postgres:secret@postgres:5432/smart_school_attendance"
    create_engine_and_session(
        pg_url,
        pool_size=12,
        max_overflow=15,
        pool_timeout=45,
        pool_recycle=900,
    )
    assert len(captured) == 1
    assert captured[0][0] == pg_url
    assert captured[0][1] == {
        "echo": False,
        "pool_pre_ping": True,
        "pool_size": 12,
        "max_overflow": 15,
        "pool_timeout": 45,
        "pool_recycle": 900,
    }

    sqlite_url = "sqlite+aiosqlite:///:memory:"
    create_engine_and_session(sqlite_url, pool_size=12, max_overflow=15)
    assert len(captured) == 2
    assert captured[1][0] == sqlite_url
    assert "pool_size" not in captured[1][1]
    assert "max_overflow" not in captured[1][1]


async def test_whatsapp_rate_limiter_pacing_and_per_minute_cap() -> None:
    """Verify anti-ban WhatsAppRateLimiter enforces min_delay + jitter and per-minute cap."""
    now = 100.0
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now

    async def fake_sleep(seconds: float) -> None:
        nonlocal now
        sleeps.append(seconds)
        now += seconds

    limiter = WhatsAppRateLimiter(
        min_delay_seconds=1.5,
        jitter_seconds=0.5,
        max_per_minute=3,
        sleep_fn=fake_sleep,
        clock_fn=fake_clock,
        rand_fn=lambda _a, b: b,  # Deterministic max jitter = 0.5 -> total spacing 2.0s
    )

    # First 3 sends: 0s wait, then 2.0s, then 2.0s (at t=100, 102, 104)
    await limiter.acquire()
    await limiter.acquire()
    await limiter.acquire()
    assert sleeps == pytest.approx([2.0, 2.0])
    assert now == pytest.approx(104.0)

    # 4th send hits max_per_minute=3 -> must wait until oldest timestamp (100.0) + 60.0 = 160.0
    await limiter.acquire()
    assert sleeps[-1] == pytest.approx(56.0)
    assert now == pytest.approx(160.0)


async def test_waha_provider_retries_on_429_and_5xx_not_on_400() -> None:
    """Verify WahaWhatsAppProvider retries transient 429/5xx/network errors and skips retry on 400."""
    retry_sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        retry_sleeps.append(delay)

    # Case 1: 429 (with Retry-After: 3) -> 500 -> 201 succeeds on 3rd attempt
    attempts_1 = 0

    def _retry_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts_1
        attempts_1 += 1
        if attempts_1 == 1:
            return httpx.Response(429, headers={"Retry-After": "3"}, json={"error": "rate"})
        if attempts_1 == 2:
            return httpx.Response(500, json={"error": "server"})
        return httpx.Response(201, json={"id": "ok"})

    waha_retry = WahaWhatsAppProvider(
        base_url="http://waha.local:3000",
        transport=httpx.MockTransport(_retry_handler),
        max_retries=2,
        retry_base_delay_seconds=1.5,
        sleep_fn=fake_sleep,
    )
    assert await waha_retry.send_message("6281234567890", "Halo") is True
    assert attempts_1 == 3
    assert retry_sleeps == pytest.approx([3.0, 3.0])  # Retry-After=3, then 1.5 * 2^1 = 3.0

    # Case 2: ConnectError -> succeeds on retry
    retry_sleeps.clear()
    attempts_2 = 0

    def _net_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts_2
        attempts_2 += 1
        if attempts_2 == 1:
            raise httpx.ConnectError("temporary reset")
        return httpx.Response(200, json={"id": "ok"})

    waha_net = WahaWhatsAppProvider(
        base_url="http://waha.local:3000",
        transport=httpx.MockTransport(_net_handler),
        max_retries=1,
        retry_base_delay_seconds=1.0,
        sleep_fn=fake_sleep,
    )
    assert await waha_net.send_message("6281234567890", "Halo") is True
    assert attempts_2 == 2
    assert retry_sleeps == pytest.approx([1.0])

    # Case 3: HTTP 400 Bad Request must NOT retry
    retry_sleeps.clear()
    attempts_3 = 0

    def _bad_req_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts_3
        attempts_3 += 1
        return httpx.Response(400, json={"error": "invalid number"})

    waha_400 = WahaWhatsAppProvider(
        base_url="http://waha.local:3000",
        transport=httpx.MockTransport(_bad_req_handler),
        max_retries=3,
        retry_base_delay_seconds=1.0,
        sleep_fn=fake_sleep,
    )
    assert await waha_400.send_message("6281234567890", "Halo") is False
    assert attempts_3 == 1
    assert retry_sleeps == []

    # Case 4: create_whatsapp_provider wires rate limiter & retry settings for WAHA mode
    settings_waha = Settings(
        _env_file=None,
        whatsapp_provider_mode="waha",
        wa_min_delay_seconds=2.0,
        wa_jitter_seconds=0.5,
        wa_max_per_minute=20,
        wa_max_retries=3,
    )
    built = create_whatsapp_provider(settings_waha)
    assert isinstance(built, WahaWhatsAppProvider)
    assert built.max_retries == 3
    assert built._rate_limiter is not None
    assert built._rate_limiter.min_delay_seconds == pytest.approx(2.0)
    assert built._rate_limiter.max_per_minute == 20


async def test_async_wa_queue_non_blocking_scan_and_db_status_update(tmp_path: Any) -> None:
    """Verify async WA queue returns pending immediately from kiosk scan and updates DB in background."""
    engine, session_factory = create_engine_and_session("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    settings = Settings(
        _env_file=None,
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret="test-jwt-secret-key-for-smart-school-2026",
        face_engine_mode="deterministic",
        whatsapp_provider_mode="mock",
        wa_delivery_mode="async",
        llm_provider_mode="fallback",
        upload_dir=str(tmp_path / "uploads"),
    )

    gate_event = asyncio.Event()
    mock_wa = MockWhatsAppProvider()

    class _GatedWhatsAppProvider:
        async def send_message(self, phone_wa: str, text: str) -> bool:
            await gate_event.wait()
            return await mock_wa.send_message(phone_wa, text)

    gated_wa = _GatedWhatsAppProvider()
    app = create_app(settings=settings, whatsapp_provider=gated_wa)

    async def _override_get_db() -> Any:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = lambda: settings

    # Seed teacher, class, parent, student, face, and unrestricted rules
    face_engine = DeterministicFaceEngine()
    png_student = _make_png(seed=777)
    async with session_factory() as seed_db:
        await save_school_rules(
            seed_db,
            SchoolRulesSettingsUpdateRequest(
                school_active_days=[1, 2, 3, 4, 5, 6, 7],
                gate_in_start_time="00:00",
                gate_in_end_time="23:59",
                enable_gate_out=True,
                enforce_schedule_time_window=False,
            ),
        )
        teacher = User(
            name="Guru Piket",
            email="piket@sekolah.sch.id",
            password_hash=hash_secret("guru123"),
            role="teacher",
            nip="199001012015011001",
        )
        cls = SchoolClass(name="X IPA 1")
        parent = Parent(name="Ibu Wali", phone_wa="6281279990001")
        seed_db.add_all([teacher, cls, parent])
        await seed_db.flush()

        student = Student(
            nis="ASYNC-001",
            name="Citra Lestari",
            class_id=cls.id,
            parent_id=parent.id,
            is_active=True,
        )
        seed_db.add(student)
        await seed_db.flush()

        seed_db.add(
            FaceEmbedding(
                student_id=student.id,
                image_path="faces/citra.jpg",
                embedding=face_engine.extract_single_face(png_student).embedding,
                quality_score=0.95,
            )
        )
        await seed_db.commit()
        teacher_id = teacher.id
        teacher_role = teacher.role

    token = create_access_token(teacher_id, teacher_role, settings=settings)
    headers = {"Authorization": f"Bearer {token}"}

    wa_queue: WhatsAppNotificationQueue = app.state.wa_queue
    wa_queue.start(session_factory, gated_wa)

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
            sess_res = await async_client.post(
                "/api/v1/sessions",
                headers=headers,
                json={"session_type": "gate_in"},
            )
            assert sess_res.status_code == 201
            session_id = sess_res.json()["id"]

            # Scan returns immediately BEFORE WA delivery finishes!
            scan_res = await async_client.post(
                "/api/v1/attendance/scan",
                headers=headers,
                data={"session_id": session_id, "liveness_passed": "true"},
                files={"file": ("citra.png", png_student, "image/png")},
            )
            assert scan_res.status_code == 200
            body = scan_res.json()
            assert body["matched"] is True
            assert body["wa_status"] == "pending"
            assert body["wa_queued"] is True
            assert len(mock_wa.sent) == 0
            attendance_id = body["attendance_id"]

            # Release background worker and wait for queue drain
            gate_event.set()
            await asyncio.wait_for(wa_queue._queue.join(), timeout=5.0)

            assert len(mock_wa.sent) == 1
            assert mock_wa.sent[0].phone_wa == "6281279990001"
            assert "Citra Lestari" in mock_wa.sent[0].text
            assert wa_queue.stats["sent"] == 1

            async with session_factory() as verify_db:
                att = await verify_db.scalar(
                    select(Attendance).where(Attendance.id == attendance_id)
                )
                assert att is not None
                assert att.wa_status == "sent"
                assert att.wa_notified_at is not None

            # Failure path: provider returns False -> worker marks DB attendance as "failed"
            mock_wa.should_fail = True
            wa_queue.enqueue(
                AttendanceWaJob(
                    attendance_id=attendance_id,
                    phone_wa="6281279990001",
                    message_text="Retry fail test",
                )
            )
            await asyncio.wait_for(wa_queue._queue.join(), timeout=5.0)
            assert wa_queue.stats["failed"] == 1

            async with session_factory() as verify_db:
                att = await verify_db.scalar(
                    select(Attendance).where(Attendance.id == attendance_id)
                )
                assert att is not None
                assert att.wa_status == "failed"
    finally:
        gate_event.set()
        await wa_queue.stop()
        app.dependency_overrides.clear()
        await engine.dispose()
