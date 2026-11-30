# Desain Pengembangan Poin 11–15: Maintenance Semester, Rekap Matriks CSV Guru, Urutan A–Z, Presensi Senyap, & Penyelarasan UI

**Tanggal:** 2026-12-01  
**Proyek:** SmartSchool AI (`smart-school-attendance`)  
**Cakupan:** Backend (`backend/`), Web Admin (`web_admin/`), Mobile Guru (`mobile_guru/`)

---

## 1. Ringkasan Tujuan & Keputusan Disepakati

Pengembangan ini melengkapi operasional siklus akademik sekolah dan meningkatkan kenyamanan guru saat melakukan presensi harian:

1. **Poin 11 — Maintenance Per Semester & Kenaikan Kelas (Khusus Semester Ganjil):**
   - Menggunakan **Pendekatan A (Kelas Tetap + Pemetaan Promosi + Riwayat Semester)**.
   - Jenjang tingkat kelas memakai **Tingkat 1, 2, 3** (`grade_level: 1 | 2 | 3`) dengan pemetaan eksplisit **Kelas Asal → Kelas Tujuan / Lulus / Tetap** oleh Admin.
   - Mendukung kelulusan kelas tingkat akhir (arsip non-aktif tanpa menghapus histori presensi & foto wajah), kenaikan kelas massal dengan pengecualian siswa tinggal kelas, reset counter SP Alfa, serta import massal siswa baru via CSV.
2. **Poin 12 — Rekap Absen 1 Semester & Ekspor CSV Matriks per Guru:**
   - Setiap guru memiliki halaman **Rekap** untuk memilih **Semester**, **Kelas**, dan **Mata Pelajaran** yang diajarnya.
   - Pertemuan yang diisi oleh **Guru Pengganti (Inval)** tetap dihitung masuk ke rekap kelas & mata pelajaran guru asli agar rekap 1 semester utuh.
   - Format ekspor **CSV UTF-8 BOM** dengan pemisah **titik koma (`;`)** agar langsung terpisah rapi di Microsoft Excel Indonesia, dibagi menjadi **3 kelompok kolom**: Identitas Peserta, Daftar Pertemuan/Tanggal, dan Rekapitulasi Kehadiran.
3. **Poin 13 — Urutan Nama Siswa Selalu A–Z:**
   - Daftar siswa di seluruh layar aplikasi guru (Detail Sesi, Input Manual, dan Rekap/CSV Semester) selalu terurut **A–Z (*case-insensitive*)** secara konsisten di backend maupun frontend.
4. **Poin 14 — Tap `Hadir` Cukup Centang Tanpa Pop-up Notifikasi:**
   - Ketukan cepat status `Hadir` langsung mengubah status kartu siswa menjadi tercentang (`✓`) secara instan (*optimistic UI*) **tanpa memunculkan SnackBar/toast notifikasi**.
   - Notifikasi kesalahan hanya muncul bila penyimpanan ke server gagal (disertai *rollback* status di UI).
5. **Poin 15 — Penyelarasan Warna UI & Tanpa Gradien:**
   - Menghapus seluruh `LinearGradient` pada layar aplikasi Mobile Guru (Beranda & Login) dan menggunakan tampilan **flat minimalis**.
   - Menggunakan palet **Putih + Abu Slate Netral + 1 Aksen Biru Navy** yang tenang (tanpa warna khusus tambahan), dengan **aksen merah tipis** khusus untuk status `Alfa` agar tetap cepat dikenali guru.

---

## 2. Arsitektur Data & Perubahan Skema Database

### 2.1 Tabel Baru (`backend/app/models.py`)

#### a. `academic_semesters`
Menyimpan daftar periode semester dan tahun ajaran sekolah.

| Kolom | Tipe | Keterangan |
| :--- | :--- | :--- |
| `id` | `String(36)` PK | UUID |
| `name` | `String(120)` NOT NULL | Label tampilan, mis. `"2026/2027 Ganjil"` |
| `academic_year` | `String(20)` NOT NULL | Mis. `"2026/2027"` |
| `term` | `String(16)` NOT NULL | `"ganjil"` atau `"genap"` |
| `start_date` | `Date` NOT NULL | Tanggal mulai semester |
| `end_date` | `Date` NOT NULL | Tanggal selesai semester (`end_date >= start_date`) |
| `is_active` | `Boolean` NOT NULL | Hanya 1 semester aktif pada satu waktu (`default=False`) |
| `created_at` | `DateTime(tz)` NOT NULL | Timestamp pembuatan (UTC) |

#### b. `student_enrollment_histories`
Menyimpan snapshot kelas siswa per semester agar rekap semester lampau tetap akurat meski siswa sudah naik kelas atau lulus.

| Kolom | Tipe | Keterangan |
| :--- | :--- | :--- |
| `id` | `String(36)` PK | UUID |
| `semester_id` | `String(36)` FK → `academic_semesters.id` | Semester referensi (index) |
| `student_id` | `String(36)` FK → `students.id` | Siswa referensi (index) |
| `class_id` | `String(36)` FK → `classes.id` | Kelas siswa pada semester tersebut (index) |
| `status` | `String(20)` NOT NULL | `"active"`, `"promoted"`, `"retained"`, atau `"graduated"` |
| `note` | `Text` nullable | Catatan opsional (mis. `"Naik dari Kelas 1A ke 2A"`) |
| `created_at` | `DateTime(tz)` NOT NULL | Timestamp pencatatan (UTC) |

- Constraint: `UniqueConstraint("semester_id", "student_id", name="uq_enrollment_semester_student")`.

### 2.2 Penambahan Kolom pada Tabel Eksisting
Semua kolom baru bersifat *nullable* atau memiliki *scalar default* agar otomatis termigrasi aman oleh `sync_schema_columns()` di [database.py](file:///D:/Project/smart-school-attendance/backend/app/database.py) tanpa merusak data lokal di `smart_school.db`:

- **`classes` (`SchoolClass`):**
  - `grade_level: Mapped[int | None]` (`SmallInteger`, nullable — nilai `1`, `2`, atau `3`).
- **`students` (`Student`):**
  - `enrollment_status: Mapped[str]` (`String(20)`, default `"active"` — nilai `"active"`, `"graduated"`, `"inactive"`).
  - `graduated_at: Mapped[datetime | None]` (`DateTime(timezone=True)`, nullable).

---

## 3. Desain Backend API & Logika Bisnis

### 3.1 Maintenance Semester, Kenaikan Kelas & Import Siswa Baru (`backend/app/services/semester_maintenance.py` & `backend/app/routers/admin.py`)

1. **CRUD & Aktivasi Semester:**
   - `GET /api/v1/semesters` *(akses: Admin & Guru)* — daftar seluruh semester diurutkan terbaru (`is_active DESC, start_date DESC`).
   - `POST /api/v1/admin/semesters` *(Admin)* — membuat semester baru (`name`, `academic_year`, `term`, `start_date`, `end_date`, `is_active`). Bila `is_active=True`, otomatis menonaktifkan semester aktif sebelumnya dalam satu transaksi.
   - `PUT /api/v1/admin/semesters/{semester_id}` *(Admin)* — mengubah detail semester.
   - `POST /api/v1/admin/semesters/{semester_id}/activate` *(Admin)* — mengaktifkan semester terpilih dengan opsi payload `{"reset_alfa_counters": true}` untuk me-reset `Student.last_notified_alfa_count = 0` bagi seluruh siswa aktif dan mencatat log di `SessionAuditLog`.

2. **Pratinjau & Eksekusi Kenaikan Kelas (Khusus Semester Ganjil):**
   - `POST /api/v1/admin/semesters/promote/preview` *(Admin)*
   - `POST /api/v1/admin/semesters/promote/execute` *(Admin)*
   - Payload:
     ```json
     {
       "source_semester_id": "uuid-semester-lama-opsional",
       "target_semester_id": "uuid-semester-ganjil-baru",
       "reset_alfa_counters": true,
       "mappings": [
         {
           "source_class_id": "uuid-kelas-3a",
           "action": "graduate",
           "target_class_id": null,
           "exclude_student_ids": []
         },
         {
           "source_class_id": "uuid-kelas-2a",
           "action": "promote",
           "target_class_id": "uuid-kelas-3a",
           "exclude_student_ids": ["uuid-siswa-tinggal-kelas"]
         },
         {
           "source_class_id": "uuid-kelas-1a",
           "action": "promote",
           "target_class_id": "uuid-kelas-2a",
           "exclude_student_ids": []
         }
       ]
     }
     ```
   - **Jaminan Integritas & Bebas Tabrakan (*Cycle-Safe*):**
     - Validasi bahwa `target_semester.term == "ganjil"` (mengembalikan HTTP `400` jika semester tujuan bukan semester ganjil agar aman dari salah klik).
     - Validasi tidak ada duplikasi `source_class_id` dalam `mappings`, dan bila `action == "promote"`, `target_class_id` wajib valid serta berbeda dari `source_class_id`.
     - Sebelum melakukan mutasi apa pun, sistem membekukan (*snapshot*) daftar ID siswa aktif per `source_class_id` di memori, sehingga pemetaan berantai `Kelas 1 → Kelas 2` dan `Kelas 2 → Kelas 3` dalam 1 transaksi **tidak pernah menyebabkan promosi ganda**.
     - Untuk setiap siswa:
       - Jika masuk `exclude_student_ids` atau `action == "keep"` → tetap di `source_class_id`, dicatat pada `student_enrollment_histories` dengan `status = "retained"`.
       - Jika `action == "graduate"` → `is_active = False`, `enrollment_status = "graduated"`, `graduated_at = now_utc`; foto wajah & riwayat absensi tetap utuh.
       - Jika `action == "promote"` → `class_id = target_class_id`, `is_active = True`, `enrollment_status = "active"`.
     - Seluruh perubahan + aktivasi `target_semester_id` + reset `last_notified_alfa_count = 0` (bila dicentang) + pencatatan `SessionAuditLog(action="semester_promotion")` dijalankan secara **atomik dalam satu transaksi DB**.

3. **Import Massal Siswa Baru (CSV):**
   - `POST /api/v1/admin/students/import-csv` *(Admin)*
   - Menerima `file` CSV (UTF-8 / UTF-8 BOM, auto-deteksi pemisah `;` atau `,`) dan parameter query `dry_run: bool = False`.
   - Kolom CSV: `nis;nama_siswa;kelas;nama_ortu;no_wa_ortu` (case-insensitive header).
   - Validasi per baris: format nomor WA lewat `normalize_wa_phone`, kecocokan nama `kelas` di tabel `classes`, deteksi duplikasi `nis` di file maupun database.
   - Jika `dry_run=True`: mengembalikan ringkasan baris valid & daftar error per baris tanpa mengubah DB.
   - Jika `dry_run=False`: jika orang tua dengan `phone_wa` sama sudah ada, otomatis memakai ulang `Parent` tersebut; jika belum ada, otomatis membuat `Parent` baru lalu menyimpan `Student` aktif.

### 3.2 Rekap Absen 1 Semester & Ekspor CSV Matriks `;` (`backend/app/services/semester_recap.py` & `backend/app/routers/attendance.py`)

1. **Daftar Kelas & Mapel yang Diajar Guru:**
   - `GET /api/v1/teacher/recap/courses` *(Guru & Admin)*
   - Mengembalikan daftar unik `(class_id, class_name, subject_name)` milik guru yang sedang login dari tabel `schedules` (dan jadwal historis terkait), terurut berdasarkan `class_name ASC, subject_name ASC`.

2. **Data Rekap Matriks 1 Semester:**
   - `GET /api/v1/teacher/recap/semester` *(Guru & Admin)*
   - Query params: `class_id` (wajib), `subject_name` (wajib), `semester_id` (opsional; default memakai semester aktif, atau rentang `start_date` & `end_date` bila belum ada semester aktif).
   - **Otorisasi Guru:** Guru hanya boleh mengakses pasangan `(class_id, subject_name)` yang memang ada pada `Schedule` miliknya (`Schedule.teacher_id == current_user.id`); selain itu ditolak dengan `403`. Admin boleh mengakses semua kelas & mapel.
   - **Penggabungan Sesi Inval:** Mengambil seluruh `AttendanceSession` bertipe `subject` pada rentang `[start_date, end_date]` yang cocok dengan `class_id` dan `Schedule.subject_name == subject_name` (baik yang dibuka oleh guru asli maupun oleh guru pengganti/inval via `ScheduleSubstitution`!), diurutkan kronologis `session_date ASC, opened_at ASC`.
   - **Penentuan Daftar Siswa (Urut A–Z):** Gabungan dari:
     1. Siswa di `student_enrollment_histories` untuk `(semester_id, class_id)` (bila ada),
     2. Siswa aktif saat ini di `class_id` (jika semester terpilih adalah semester aktif),
     3. Siswa yang memiliki record `Attendance` pada sesi-sesi pertemuan tersebut.
     Seluruh siswa dideduplikasi dan diurutkan strictly **`(student.name.casefold(), student.nis)`**.
   - **Pemetaan Kode Status Pertemuan:**
     - `present` → `H`
     - `late` → `T`
     - `permit` → `I`
     - `sick` → `S`
     - `absent` → `A`
     - tidak ada record → `-`
   - **Rumus Persentase Kehadiran:** `round(((H + T) / total_meetings) * 100, 1)` jika `total_meetings > 0`, selain itu `0.0`.

3. **Ekspor CSV Matriks 1 Semester (`delimiter = ;`):**
   - `GET /api/v1/teacher/recap/semester.csv` *(Guru & Admin)*
   - Menggunakan parameter dan logika otorisasi yang sama persis dengan `/teacher/recap/semester`.
   - Encoding: **UTF-8 with BOM (`\ufeff`)**, `delimiter=";"`, setiap sel disanitasi anti formula-injection (`_sanitize_csv_cell`).
   - **Struktur 3 Kelompok Kolom:**
     - Baris header kolom:
       `No;NIS;Nama Siswa;Kelas;<Tgl Pertemuan 1>;<Tgl Pertemuan 2>;...;Total Pertemuan;Hadir (H);Telat (T);Izin (I);Sakit (S);Alfa (A);Kehadiran (%)`
     - Format label kolom tanggal pertemuan: `DD/MM/YYYY` (jika ada >1 sesi di hari yang sama, diberi penanda `DD/MM/YYYY (2)`).
     - Nama file unduhan (`Content-Disposition`): `rekap-<kelas>-<mapel>-<semester>.csv` (disanitasi aman untuk nama file).

### 3.3 Pengurutan Nama Siswa A–Z Konsisten (Poin 13)
- Di `_build_session_detail` ([attendance.py](file:///D:/Project/smart-school-attendance/backend/app/routers/attendance.py)), `GET /students` ([admin.py](file:///D:/Project/smart-school-attendance/backend/app/routers/admin.py)), dan `semester_recap.py`:
  - Query SQL memakai `order_by(func.lower(Student.name).asc(), Student.nis.asc())`.
  - Setelah menggabungkan siswa tercatat historis/non-aktif pada `_build_session_detail`, lakukan sort akhir `items.sort(key=lambda item: (item.student_name.casefold(), item.nis))`.
- Di Mobile Guru (`SessionDetailScreen`, `ManualAttendanceDialog`, `RecapScreen`):
  - Terapkan sort eksplisit berdasarkan `a.studentName.toLowerCase().compareTo(b.studentName.toLowerCase())` lalu `nis`.

---

## 4. Desain Antarmuka Web Admin (`web_admin/`)

1. **Menu Navigasi Baru di `Sidebar.tsx`:**
   - Route `/semesters` — Label: **"Semester & Kenaikan Kelas"**, deskripsi: `"Tahun ajaran, naik kelas & import siswa"`.
2. **Halaman `/semesters` (`web_admin/src/app/(admin)/semesters/page.tsx`):**
   - **Tab 1 — Daftar Semester:** Form tambah semester (`Tahun Ajaran`, `Ganjil/Genap`, `Tanggal Mulai`, `Tanggal Selesai`), daftar semester dengan badge `Aktif`, tombol **Aktifkan** (dengan pilihan centang *Reset hitungan SP Alfa semua siswa*).
   - **Tab 2 — Kenaikan Kelas & Kelulusan (Khusus Ganjil):**
     - Pilih Semester Asal (opsional) dan Semester Ganjil Tujuan.
     - Daftar seluruh kelas (menampilkan nama kelas, tingkat `1/2/3`, dan jumlah siswa aktif).
     - Per kelas tersedia dropdown aksi: **Luluskan**, **Naikkan ke Kelas…** (dropdown kelas tujuan), atau **Tetap**.
     - Tombol **Pengecualian Siswa** per kelas untuk mencentang siswa tertentu yang tinggal kelas.
     - Tombol **Pratinjau Dampak** → menampilkan ringkasan angka (Lulus / Naik Kelas / Tetap) sebelum menekan **Eksekusi Kenaikan Kelas**.
   - **Tab 3 — Import Siswa Baru (CSV):**
     - Tombol **Unduh Template CSV** (`nis;nama_siswa;kelas;nama_ortu;no_wa_ortu`), input upload file `.csv`, tombol **Validasi Pratinjau** (`dry_run=true`), tabel hasil pratinjau (baris valid vs error), dan tombol **Import Siswa Sekarang**.
3. **Pembaruan Master Kelas (`MasterDataModals.tsx`):**
   - Menambahkan input dropdown opsional **Tingkat Kelas** (`Tingkat 1`, `Tingkat 2`, `Tingkat 3`, atau kosong) di `ClassFormModal` agar admin mudah membedakan tingkat saat promosi.
4. **Tombol Ekspor Rekap Matriks Semester di `/evaluation`:**
   - Menambahkan kartu ringkas di halaman Laporan & Akurasi agar Admin juga bisa mengunduh CSV matriks 1 semester (`;`) untuk kombinasi Semester + Kelas + Mapel mana pun.

---

## 5. Desain Aplikasi Mobile Guru (`mobile_guru/`)

### 5.1 Tab Rekap Semester & Ekspor CSV (Poin 12)
- Navigasi bawah diperbarui menjadi **3 tab ringkas**:
  1. `Beranda`
  2. `Rekap` (`RecapScreen` baru di `mobile_guru/lib/screens/recap_screen.dart`)
  3. `Profil & PIN`
- **Alur di `RecapScreen`:**
  - Dropdown **Semester** (terisi dari `GET /semesters`, default semester aktif).
  - Dropdown **Kelas & Mata Pelajaran** (terisi dari `GET /teacher/recap/courses`).
  - Ringkasan metrik kelas (Total Pertemuan, Total Siswa, Rata-rata Kehadiran %).
  - Tombol utama **`Ekspor CSV Semester`** → mengunduh byte CSV dari `GET /teacher/recap/semester.csv`, menyimpannya ke direktori sementara melalui `path_provider`, lalu membuka Android Share Sheet lewat `share_plus` (guru bisa langsung buka di Excel/WPS, simpan ke Drive/File, atau kirim ke WhatsApp).
  - Daftar siswa urut **A–Z** menampilkan ringkasan per siswa (`No`, `Nama`, `NIS`, `H`, `T`, `I`, `S`, `A`, dan `% Kehadiran`).
  - Menyediakan callback opsional `csvExporter` pada `RecapScreen` agar widget test berjalan cepat & deterministik tanpa platform channel.

### 5.2 Presensi Cepat `Hadir` Tanpa Pop-up (Poin 14)
- Pada `SessionDetailScreen` ([session_detail_screen.dart](file:///D:/Project/smart-school-attendance/mobile_guru/lib/screens/session_detail_screen.dart)):
  - Mengganti kunci mutasi global saat tap cepat menjadi pelacakan per siswa (`final Set<String> _savingStudentIds = {}`), sehingga guru dapat mengetuk siswa A → B → C secara beruntun tanpa layar terasa terkunci penuh.
  - Saat guru mengetuk chip **`Hadir`** pada kartu siswa:
    - Langsung memperbarui state lokal siswa menjadi `present` (*optimistic update*) dan menampilkan ikon centang **`✓ Hadir`** pada chip/status kartu.
    - **Tidak memanggil `_showSnackBar(...)`** saat sukses.
  - Untuk status non-`present` (`Telat`, `Izin`, `Sakit`, `Alfa`) pada ketukan cepat di kartu siswa: juga tidak menampilkan SnackBar berisik saat sukses — cukup memperbarui tampilan chip & badge kartu secara langsung.
  - Jika panggilan API gagal (`ApiException` / error jaringan): status siswa dikembalikan ke nilai sebelumnya (*rollback*) dan barulah menampilkan SnackBar error berwarna merah agar guru segera mengetahuinya.

### 5.3 Penyelarasan Palet Warna & Menghilangkan Gradien (Poin 15)
- **Penghapusan Gradien (`LinearGradient`):**
  - `HomeScreen._buildHeader`: ganti `LinearGradient` dengan latar solid bersih **`AppColors.primaryDark` (`#1E3A8A`)** atau permukaan flat putih `#FFFFFF` dengan border bawah tipis `#E2E8F0` (dipilih: **surface putih bersih `#FFFFFF` + border bawah `#E2E8F0`** pada `HomeScreen` dan header flat rapi pada `LoginScreen`, sehingga seluruh layar terasa lapang, tenang, dan profesional).
- **Palet Warna Baru di `theme.dart` & `formatters.dart`:**
  - **Warna Dasar:** Latar `#F8FAFC`, Kartu `#FFFFFF`, Garis tepi `#E2E8F0`, Teks Utama `#0F172A`, Teks Sekunder `#475569`, Teks Redup `#94A3B8`.
  - **1 Warna Aksen Utama:** Biru Navy (`primary = #1E3A8A`, `primarySoft = #EFF6FF`, `primaryBorder = #BFDBFE`).
  - **Aksen Alfa (Tipis):** Merah lembut (`danger = #B91C1C`, `dangerTint = #FEF2F2`, `dangerBorder = #FECACA`).
  - **Pemetaan Warna Status (`AppFormatters.attendanceStatusColors`):**
    - `present` (`Hadir`): `fg: #1E3A8A`, `bg: #EFF6FF` (plus ikon centang `✓` yang bersih — tidak lagi hijau neon).
    - `late` (`Terlambat`), `permit` (`Izin`), `sick` (`Sakit`): `fg: #334155`, `bg: #F1F5F9` (slate netral yang seragam & tenang — tidak lagi kuning/hijau/biru berbeda-beda).
    - `absent` (`Alfa`): `fg: #B91C1C`, `bg: #FEF2F2` (aksen merah tipis sesuai persetujuan).
    - `unrecorded` (`Belum`): `fg: #64748B`, `bg: #F8FAFC`.
  - **Badge & KPI Card:**
    - Kartu KPI Beranda, Strip Ringkasan Sesi, Chip Filter, Badge `AKTIF`/`SELESAI`/`BELUM`/`TERKUNCI`, serta badge `WA Ortu ✓` diselaraskan memakai kombinasi Slate Netral + Biru Navy (dan merah tipis hanya untuk `Alfa` atau `WA Gagal`).

---

## 6. Strategi Pengujian & Kriteria Keberhasilan

1. **Backend (`pytest`):**
   - Test baru `backend/tests/test_semester_and_recap.py`:
     - CRUD & aktivasi semester + reset `last_notified_alfa_count`.
     - Kenaikan kelas berantai (`Kelas 1 → 2`, `Kelas 2 → 3`, `Kelas 3 → Lulus`) dalam 1 transaksi + verifikasi pengecualian tinggal kelas + foto wajah & histori absen siswa lulus tetap utuh + tidak terjadi promosi ganda.
     - Import CSV siswa baru (`dry_run=True` dan eksekusi nyata, mendukung `;` dan `,`, menolak duplikat NIS & WA invalid).
     - Rekap 1 semester guru mencakup sesi yang diisi guru **Inval**, urutan siswa strictly **A–Z case-insensitive**, serta format CSV UTF-8 BOM dengan delimiter `;` dan 3 kelompok kolom lengkap.
   - Seluruh 72 test backend eksisting tetap lolos.
2. **Web Admin (`npx tsc --noEmit`, `npm run lint`, `npm run build`):**
   - Route `/semesters` dan pembaruan `/students` & `/evaluation` ter-build tanpa error maupun warning.
3. **Mobile Guru (`flutter analyze`, `flutter test`):**
   - Widget test baru:
     - Verifikasi daftar siswa urut A–Z (termasuk campuran huruf kapital/kecil).
     - Verifikasi ketuk cepat `Hadir` langsung menampilkan centang **tanpa SnackBar**, dan gagal jaringan menampilkan error + rollback.
     - Verifikasi `RecapScreen` memuat semester, kelas/mapel, daftar siswa A–Z, dan memanggil ekspor CSV.
     - Verifikasi `HomeScreen` dan `LoginScreen` tidak lagi menggunakan `LinearGradient`.
   - Seluruh 42+ test Flutter lolos dan `flutter analyze` bebas isu.
