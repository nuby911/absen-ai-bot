import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
import time
import uuid

from fastapi import Request
import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models import FaceEmbedding, Student, SystemSetting
from app.providers.face_engine import EMBEDDING_DIM

FACE_INDEX_VERSION_KEY = "face_index_version"


@dataclass(frozen=True, slots=True)
class _FaceIndexSnapshot:
    """Immutable L2-normalized float32 face embedding matrix for fast vectorized matching."""

    matrix: np.ndarray
    student_ids: tuple[str, ...]
    class_ids: tuple[str, ...]
    class_row_indices: dict[str, np.ndarray]
    built_at: float
    db_version: str | None


class FaceIndexCache:
    """In-memory NumPy matrix cache for active student face embeddings.

    Reduces face matching across 1,500+ students (up to ~7,500 vectors, ~15 MB RAM)
    from full DB joins + Python loops to a single BLAS matrix-vector product.
    Synchronizes across multiple Uvicorn workers via a lightweight PK lookup
    against `system_settings[face_index_version]` plus a bounded TTL.
    """

    def __init__(self, ttl_seconds: float = 30.0) -> None:
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._snapshot: _FaceIndexSnapshot | None = None
        self._lock = asyncio.Lock()
        self.reload_count: int = 0

    def invalidate(self) -> None:
        """Drop the cached matrix so the next scan reloads fresh embeddings from DB."""
        self._snapshot = None

    def _is_snapshot_fresh(
        self,
        snapshot: _FaceIndexSnapshot | None,
        db_version: str | None,
    ) -> bool:
        if snapshot is None:
            return False
        if snapshot.matrix.shape[0] == 0:
            # Never serve a cached empty index so freshly seeded rows are seen immediately.
            return False
        if self.ttl_seconds <= 0.0:
            return False
        if snapshot.db_version != db_version:
            return False
        return (time.monotonic() - snapshot.built_at) < self.ttl_seconds

    async def _fetch_db_version(self, db: AsyncSession) -> str | None:
        return await db.scalar(
            select(SystemSetting.value).where(SystemSetting.key == FACE_INDEX_VERSION_KEY)
        )

    async def _reload(
        self,
        db: AsyncSession,
        db_version: str | None,
    ) -> _FaceIndexSnapshot:
        rows = (
            await db.execute(
                select(
                    FaceEmbedding.student_id,
                    FaceEmbedding.embedding,
                    Student.class_id,
                )
                .join(Student, FaceEmbedding.student_id == Student.id)
                .where(Student.is_active.is_(True))
            )
        ).all()

        vectors: list[np.ndarray] = []
        student_ids: list[str] = []
        class_ids: list[str] = []
        per_class_rows: dict[str, list[int]] = {}

        for student_id, raw_embedding, class_id in rows:
            if not isinstance(raw_embedding, (list, tuple)) or len(raw_embedding) != EMBEDDING_DIM:
                continue
            vec = np.asarray(raw_embedding, dtype=np.float32)
            if vec.shape != (EMBEDDING_DIM,) or not np.all(np.isfinite(vec)):
                continue
            norm = float(np.linalg.norm(vec))
            if not np.isfinite(norm) or norm <= 1e-12:
                continue
            row_idx = len(vectors)
            vectors.append(vec / norm)
            student_ids.append(student_id)
            class_ids.append(class_id)
            per_class_rows.setdefault(class_id, []).append(row_idx)

        if vectors:
            matrix = np.vstack(vectors).astype(np.float32, copy=False)
        else:
            matrix = np.empty((0, EMBEDDING_DIM), dtype=np.float32)

        class_row_indices = {
            cid: np.asarray(indices, dtype=np.int32)
            for cid, indices in per_class_rows.items()
        }
        self.reload_count += 1
        return _FaceIndexSnapshot(
            matrix=matrix,
            student_ids=tuple(student_ids),
            class_ids=tuple(class_ids),
            class_row_indices=class_row_indices,
            built_at=time.monotonic(),
            db_version=db_version,
        )

    async def ensure_snapshot(self, db: AsyncSession) -> _FaceIndexSnapshot:
        """Return a fresh embedding snapshot, rebuilding under lock if stale."""
        db_version = await self._fetch_db_version(db)
        snap = self._snapshot
        if self._is_snapshot_fresh(snap, db_version):
            assert snap is not None
            return snap

        async with self._lock:
            snap = self._snapshot
            if self._is_snapshot_fresh(snap, db_version):
                assert snap is not None
                return snap
            rebuilt = await self._reload(db, db_version)
            self._snapshot = rebuilt
            return rebuilt

    async def match_best(
        self,
        db: AsyncSession,
        query_embedding: Sequence[float],
        class_id: str | None,
    ) -> tuple[str | None, float, int]:
        """Return `(best_student_id, top_score, valid_candidate_count)` via vectorized dot product."""
        snapshot = await self.ensure_snapshot(db)

        row_indices: np.ndarray | None = None
        if class_id is None:
            candidate_count = int(snapshot.matrix.shape[0])
            if candidate_count == 0:
                return None, 0.0, 0
            matrix = snapshot.matrix
        else:
            row_indices = snapshot.class_row_indices.get(class_id)
            if row_indices is None or row_indices.size == 0:
                return None, 0.0, 0
            candidate_count = int(row_indices.size)
            matrix = snapshot.matrix[row_indices]

        query_vec = np.asarray(query_embedding, dtype=np.float32)
        if query_vec.shape != (EMBEDDING_DIM,) or not np.all(np.isfinite(query_vec)):
            return None, 0.0, candidate_count
        query_norm = float(np.linalg.norm(query_vec))
        if not np.isfinite(query_norm) or query_norm <= 1e-12:
            return None, 0.0, candidate_count
        query_unit = query_vec / query_norm

        scores = matrix @ query_unit
        scores = np.nan_to_num(scores, nan=0.0, posinf=0.0, neginf=0.0)
        best_local = int(np.argmax(scores))
        top_score = float(np.clip(scores[best_local], 0.0, 1.0))

        global_idx = int(row_indices[best_local]) if row_indices is not None else best_local
        return snapshot.student_ids[global_idx], top_score, candidate_count


async def bump_face_index_version(
    db: AsyncSession,
    face_index: FaceIndexCache | None = None,
) -> str:
    """Update DB face-index version token and invalidate the local worker cache."""
    version = str(uuid.uuid4())
    existing = await db.get(SystemSetting, FACE_INDEX_VERSION_KEY)
    if existing is not None:
        existing.value = version
    else:
        db.add(SystemSetting(key=FACE_INDEX_VERSION_KEY, value=version))
    if face_index is not None:
        face_index.invalidate()
    return version


def get_face_index_cache(request: Request) -> FaceIndexCache:
    """FastAPI dependency returning the app-level FaceIndexCache instance."""
    cache = getattr(request.app.state, "face_index_cache", None)
    if cache is None:
        cache = FaceIndexCache(ttl_seconds=get_settings().face_index_cache_ttl_seconds)
        request.app.state.face_index_cache = cache
    return cache
