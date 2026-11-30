# Semester Maintenance, Matrix CSV Recap & Flat UI Polish Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement user requirements Poin 11–15 from [2026-12-01-semester-recap-and-ui-polish-design.md](file:///D:/Project/smart-school-attendance/docs/superpowers/specs/2026-12-01-semester-recap-and-ui-polish-design.md) across Backend (`backend/`), Web Admin (`web_admin/`), and Mobile Guru (`mobile_guru/`).

**Architecture:**
- **Backend:** Add `AcademicSemester` & `StudentEnrollmentHistory` ORM models, `SchoolClass.grade_level`, `Student.enrollment_status` / `graduated_at`; implement atomic cycle-safe promotion & CSV student import in `backend/app/services/semester_maintenance.py`, and teacher 1-semester matrix recap (including Inval sessions + UTF-8 BOM `;` CSV) in `backend/app/services/semester_recap.py`; enforce case-insensitive A–Z ordering everywhere.
- **Web Admin:** Add `/semesters` page (Semester CRUD/Activation, Promotion Wizard with class mapping & student retention exclusions, CSV Student Bulk Import), add `grade_level` (`1`/`2`/`3`) to `ClassFormModal`, and add matrix CSV export card to `/evaluation`.
- **Mobile Guru:** Add `share_plus` & `path_provider`, add `RecapScreen` as Tab 1 (`Rekap`) in `HomeScreen`, enforce A–Z sorting, implement silent per-student optimistic checkmark for quick attendance (no SnackBar on success), remove all `LinearGradient` headers, and unify colors to Slate Neutral + Navy Blue with subtle red accent for `Alfa`.

**Tech Stack:** FastAPI, SQLAlchemy Async, Pydantic v2, Pytest, Next.js 16 (TypeScript), Flutter 3 (Dart), `share_plus`, `path_provider`.

---

### Task 1: Backend Schema, Models & A–Z Roster Ordering
- [ ] Update `backend/app/models.py`: add `SchoolClass.grade_level`, `Student.enrollment_status`, `Student.graduated_at`, `AcademicSemester`, `StudentEnrollmentHistory`.
- [ ] Update `backend/app/schemas.py`: extend `SchoolClass*`, `StudentResponse`, and add Pydantic schemas for semesters, promotion preview/execute, CSV student import, and teacher semester matrix recap.
- [ ] Enforce case-insensitive A–Z student sorting (`func.lower(Student.name).asc(), Student.nis.asc()` + final Python sort) in `backend/app/routers/attendance.py` and `backend/app/routers/admin.py`.

### Task 2: Backend Services & API Endpoints (Poin 11 & 12)
- [ ] Create `backend/app/services/semester_maintenance.py`: semester CRUD/activation (+ alfa counter reset), cycle-safe atomic promotion preview & execution (`promote`/`graduate`/`keep` + `exclude_student_ids` + `StudentEnrollmentHistory` + `SessionAuditLog`), and CSV student bulk import (`dry_run` + upsert Parent).
- [ ] Create `backend/app/services/semester_recap.py`: teacher course discovery, 1-semester matrix aggregation (including Inval sessions on original teacher's schedule, A–Z roster from history + active + attendances), and UTF-8 BOM `;` CSV generator with 3 column groups (Identitas, Pertemuan/Tanggal, Rekapitulasi).
- [ ] Wire endpoints in `backend/app/routers/admin.py` (`/semesters`, `/admin/semesters*`, `/admin/students/import-csv`) and `backend/app/routers/attendance.py` (`/teacher/recap/courses`, `/teacher/recap/semester`, `/teacher/recap/semester.csv`).
- [ ] Write & run `backend/tests/test_semester_and_recap.py` + full `pytest` suite (`100% pass`).

### Task 3: Web Admin — Semester Maintenance, Promotion Wizard, CSV Import & Matrix Export
- [ ] Extend `web_admin/src/lib/api.ts` with types & API helpers for semesters, promotion preview/execute, CSV student import, and semester matrix CSV download.
- [ ] Add `grade_level` (`1`/`2`/`3`) field to `ClassFormModal` in `web_admin/src/components/students/MasterDataModals.tsx` and display in `students/page.tsx`.
- [ ] Add `/semesters` navigation link in `web_admin/src/components/Sidebar.tsx` and build `web_admin/src/app/(admin)/semesters/page.tsx` (3 tabs: Daftar Semester, Kenaikan Kelas & Kelulusan, Import Siswa Baru CSV).
- [ ] Add Semester Matrix CSV export card to `web_admin/src/app/(admin)/evaluation/page.tsx`.
- [ ] Verify `npx tsc --noEmit`, `npm run lint`, and `npm run build`.

### Task 4: Mobile Guru — Tab Rekap CSV, A–Z Ordering, Silent Checkmark & Flat Harmonized UI
- [ ] Add `share_plus` & `path_provider` to `mobile_guru/pubspec.yaml` and run `flutter pub get`.
- [ ] Extend `mobile_guru/lib/models/models.dart` and `mobile_guru/lib/core/api_client.dart` for `AcademicSemesterItem`, `TeacherCourseItem`, `SemesterRecapData`, and `downloadSemesterRecapCsvBytes`.
- [ ] Update `mobile_guru/lib/core/theme.dart`, `formatters.dart`, `login_screen.dart`, and `home_screen.dart`: remove all `LinearGradient`, unify palette to White + Slate + Navy Blue (`#1E3A8A`) with subtle red accent for `Alfa`, and wire 3 bottom tabs (`Beranda`, `Rekap`, `Profil & PIN`).
- [ ] Build `mobile_guru/lib/screens/recap_screen.dart` (Semester selector, Course selector, A–Z student recap list, CSV export/share button).
- [ ] Update `mobile_guru/lib/screens/session_detail_screen.dart` & `manual_attendance_dialog.dart`: deterministic A–Z student sorting, per-student silent optimistic checkmark (`✓ Hadir` without SnackBar; rollback + error SnackBar on failure), harmonized status colors.
- [ ] Add & update Flutter widget tests (`widget_test.dart`, `recap_screen_test.dart`), verify `flutter analyze` & `flutter test`.

### Task 5: Final Verification & Commit
- [ ] Re-verify `backend` (`pytest`), `web_admin` (`tsc`, `lint`, `build`), and `mobile_guru` (`flutter analyze`, `flutter test`).
- [ ] Commit & push cleanly to `main`.
