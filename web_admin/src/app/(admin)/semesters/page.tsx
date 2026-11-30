"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AlertTriangle,
  ArrowRight,
  CalendarRange,
  CheckCircle2,
  Download,
  Edit3,
  FileSpreadsheet,
  GraduationCap,
  Play,
  Plus,
  RefreshCw,
  Upload,
  UserCheck,
  Users,
} from "lucide-react";
import { AdminPageHeader } from "@/components/AdminShell";
import { Modal } from "@/components/Modal";
import { StatusBadge } from "@/components/StatusBadge";
import {
  ApiError,
  activateSemester,
  createSemester,
  executeSemesterPromotion,
  getClasses,
  getSemesters,
  getStudents,
  importStudentsCsv,
  previewSemesterPromotion,
  updateSemester,
  type AcademicSemester,
  type ClassPromotionMappingItem,
  type SchoolClass,
  type SemesterPromotionResult,
  type Student,
  type StudentCsvImportResponse,
} from "@/lib/api";

type ActiveTab = "semesters" | "promotion" | "import";

interface MappingRowState {
  sourceClassId: string;
  action: "promote" | "graduate" | "keep";
  targetClassId: string;
  excludeStudentIds: string[];
}

function buildInitialMappings(classes: SchoolClass[]): MappingRowState[] {
  return classes.map((cls) => {
    if (cls.grade_level === 3) {
      return {
        sourceClassId: cls.id,
        action: "graduate",
        targetClassId: "",
        excludeStudentIds: [],
      };
    }
    if (cls.grade_level === 1 || cls.grade_level === 2) {
      const nextGrade = cls.grade_level + 1;
      const candidates = classes.filter((c) => c.grade_level === nextGrade);
      // Try matching trailing suffix (e.g. "1A" -> "2A", "X IPA 1" -> "XI IPA 1")
      const suffix = cls.name.trim().slice(-1).toLowerCase();
      const matched =
        candidates.find((c) => c.name.trim().slice(-1).toLowerCase() === suffix) ??
        candidates[0];
      return {
        sourceClassId: cls.id,
        action: matched ? "promote" : "keep",
        targetClassId: matched?.id ?? "",
        excludeStudentIds: [],
      };
    }
    return {
      sourceClassId: cls.id,
      action: "keep",
      targetClassId: "",
      excludeStudentIds: [],
    };
  });
}

export default function SemestersPage() {
  const [activeTab, setActiveTab] = useState<ActiveTab>("semesters");
  const [semesters, setSemesters] = useState<AcademicSemester[]>([]);
  const [classes, setClasses] = useState<SchoolClass[]>([]);
  const [students, setStudents] = useState<Student[]>([]);
  const [loading, setLoading] = useState(true);

  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Semester form modal state
  const [semesterModalOpen, setSemesterModalOpen] = useState(false);
  const [editingSemester, setEditingSemester] = useState<AcademicSemester | null>(
    null
  );
  const [semName, setSemName] = useState("");
  const [semYear, setSemYear] = useState("2026/2027");
  const [semTerm, setSemTerm] = useState<"ganjil" | "genap">("ganjil");
  const [semStart, setSemStart] = useState("2026-07-13");
  const [semEnd, setSemEnd] = useState("2026-12-19");
  const [semIsActive, setSemIsActive] = useState(false);
  const [savingSemester, setSavingSemester] = useState(false);

  // Activate modal state
  const [activatingSemester, setActivatingSemester] =
    useState<AcademicSemester | null>(null);
  const [activateResetAlfa, setActivateResetAlfa] = useState(false);
  const [activatingBusy, setActivatingBusy] = useState(false);

  // Promotion state
  const [targetSemesterId, setTargetSemesterId] = useState("");
  const [sourceSemesterId, setSourceSemesterId] = useState("");
  const [promoResetAlfa, setPromoResetAlfa] = useState(true);
  const [mappings, setMappings] = useState<MappingRowState[]>([]);
  const [exclusionModalClassId, setExclusionModalClassId] = useState<
    string | null
  >(null);
  const [exclusionSearch, setExclusionSearch] = useState("");
  const [promoPreview, setPromoPreview] =
    useState<SemesterPromotionResult | null>(null);
  const [promoBusy, setPromoBusy] = useState(false);

  // CSV import state
  const [csvFile, setCsvFile] = useState<File | null>(null);
  const [csvResult, setCsvResult] = useState<StudentCsvImportResponse | null>(
    null
  );
  const [csvBusy, setCsvBusy] = useState(false);

  const fetchData = useCallback(async () => {
    try {
      const [semRes, clsRes, stuRes] = await Promise.all([
        getSemesters(),
        getClasses(),
        getStudents(),
      ]);
      setSemesters(semRes);
      setClasses(clsRes);
      setStudents(stuRes);
      setMappings((prev) =>
        prev.length === clsRes.length &&
        prev.every((m, idx) => m.sourceClassId === clsRes[idx]?.id)
          ? prev
          : buildInitialMappings(clsRes)
      );
      setTargetSemesterId((prev) => {
        if (prev && semRes.some((s) => s.id === prev && s.term === "ganjil")) {
          return prev;
        }
        const firstGanjil = semRes.find((s) => s.term === "ganjil");
        return firstGanjil?.id ?? "";
      });
      setSourceSemesterId((prev) => {
        if (prev && semRes.some((s) => s.id === prev)) return prev;
        const active = semRes.find((s) => s.is_active);
        return active?.id ?? "";
      });
      setErrorMsg(null);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : "Gagal memuat data semester dan kelas."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    await fetchData();
  }, [fetchData]);

  useEffect(() => {
    let active = true;
    void (async () => {
      if (!active) return;
      await fetchData();
    })();
    return () => {
      active = false;
    };
  }, [fetchData]);

  const ganjilSemesters = useMemo(
    () => semesters.filter((s) => s.term === "ganjil"),
    [semesters]
  );

  const activeSemester = useMemo(
    () => semesters.find((s) => s.is_active) ?? null,
    [semesters]
  );

  const activeStudentsByClass = useMemo(() => {
    const map = new Map<string, Student[]>();
    for (const st of students) {
      if (!st.is_active) continue;
      const arr = map.get(st.class_id) ?? [];
      arr.push(st);
      map.set(st.class_id, arr);
    }
    for (const arr of map.values()) {
      arr.sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase()));
    }
    return map;
  }, [students]);

  const classById = useMemo(
    () => new Map(classes.map((c) => [c.id, c])),
    [classes]
  );

  function openCreateSemesterModal() {
    setEditingSemester(null);
    setSemName("");
    setSemYear("2026/2027");
    setSemTerm("ganjil");
    setSemStart("2026-07-13");
    setSemEnd("2026-12-19");
    setSemIsActive(semesters.length === 0);
    setSemesterModalOpen(true);
  }

  function openEditSemesterModal(sem: AcademicSemester) {
    setEditingSemester(sem);
    setSemName(sem.name);
    setSemYear(sem.academic_year);
    setSemTerm(sem.term === "genap" ? "genap" : "ganjil");
    setSemStart(sem.start_date);
    setSemEnd(sem.end_date);
    setSemIsActive(sem.is_active);
    setSemesterModalOpen(true);
  }

  async function handleSaveSemester(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setSuccessMsg(null);
    setSavingSemester(true);
    try {
      if (editingSemester) {
        await updateSemester(editingSemester.id, {
          name: semName.trim(),
          academic_year: semYear.trim(),
          term: semTerm,
          start_date: semStart,
          end_date: semEnd,
          is_active: semIsActive,
        });
        setSuccessMsg(`Semester "${semName.trim()}" berhasil diperbarui.`);
      } else {
        await createSemester({
          name: semName.trim(),
          academic_year: semYear.trim(),
          term: semTerm,
          start_date: semStart,
          end_date: semEnd,
          is_active: semIsActive,
        });
        setSuccessMsg(`Semester "${semName.trim()}" berhasil ditambahkan.`);
      }
      setSemesterModalOpen(false);
      await loadAll();
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.message : "Gagal menyimpan data semester."
      );
    } finally {
      setSavingSemester(false);
    }
  }

  async function handleConfirmActivate() {
    if (!activatingSemester) return;
    setActivatingBusy(true);
    setErrorMsg(null);
    setSuccessMsg(null);
    try {
      await activateSemester(activatingSemester.id, activateResetAlfa);
      setSuccessMsg(
        `Semester "${activatingSemester.name}" sekarang aktif.` +
          (activateResetAlfa ? " Counter SP Alfa siswa aktif telah direset." : "")
      );
      setActivatingSemester(null);
      await loadAll();
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.message : "Gagal mengaktifkan semester."
      );
    } finally {
      setActivatingBusy(false);
    }
  }

  function updateMappingRow(
    sourceClassId: string,
    patch: Partial<MappingRowState>
  ) {
    setPromoPreview(null);
    setMappings((prev) =>
      prev.map((row) =>
        row.sourceClassId === sourceClassId ? { ...row, ...patch } : row
      )
    );
  }

  function toggleExcludedStudent(sourceClassId: string, studentId: string) {
    setPromoPreview(null);
    setMappings((prev) =>
      prev.map((row) => {
        if (row.sourceClassId !== sourceClassId) return row;
        const exists = row.excludeStudentIds.includes(studentId);
        return {
          ...row,
          excludeStudentIds: exists
            ? row.excludeStudentIds.filter((id) => id !== studentId)
            : [...row.excludeStudentIds, studentId],
        };
      })
    );
  }

  function buildPromotionPayload(): ClassPromotionMappingItem[] {
    return mappings.map((m) => ({
      source_class_id: m.sourceClassId,
      action: m.action,
      target_class_id: m.action === "promote" ? m.targetClassId || null : null,
      exclude_student_ids: m.excludeStudentIds,
    }));
  }

  async function handleRunPromotion(execute: boolean) {
    setErrorMsg(null);
    setSuccessMsg(null);
    if (!targetSemesterId) {
      setErrorMsg(
        "Pilih Semester Ganjil tujuan terlebih dahulu (buat di tab Daftar Semester jika belum ada)."
      );
      return;
    }
    const invalidPromote = mappings.find(
      (m) => m.action === "promote" && !m.targetClassId
    );
    if (invalidPromote) {
      const clsName =
        classById.get(invalidPromote.sourceClassId)?.name ?? "kelas";
      setErrorMsg(
        `Kelas tujuan wajib dipilih untuk ${clsName} karena aksinya "Naik Kelas".`
      );
      return;
    }
    if (
      execute &&
      !window.confirm(
        "Jalankan kenaikan kelas & kelulusan sekarang? Siswa tingkat akhir akan ditandai Lulus (nonaktif) sambil tetap menyimpan riwayat absensi & foto wajah."
      )
    ) {
      return;
    }

    setPromoBusy(true);
    try {
      const payload = {
        source_semester_id: sourceSemesterId || null,
        target_semester_id: targetSemesterId,
        reset_alfa_counters: promoResetAlfa,
        mappings: buildPromotionPayload(),
      };
      const res = execute
        ? await executeSemesterPromotion(payload)
        : await previewSemesterPromotion(payload);
      setPromoPreview(res);
      if (execute) {
        setSuccessMsg(
          `Kenaikan kelas ke ${res.target_semester_name} berhasil: ${res.total_promoted} naik kelas, ${res.total_graduated} lulus, ${res.total_retained} tetap.`
        );
        await loadAll();
      }
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? err.message
          : "Gagal memproses kenaikan kelas."
      );
    } finally {
      setPromoBusy(false);
    }
  }

  function handleDownloadTemplateCsv() {
    const template =
      "sep=;\r\n" +
      "nis;nama_siswa;kelas;nama_ortu;no_wa_ortu\r\n" +
      "26001;Alya Putri;Kelas 1A;Ibu Rina;081234567890\r\n" +
      "26002;Bagas Pratama;Kelas 1A;Bapak Hendra;081398765432\r\n";
    const blob = new Blob([template], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = "template-import-siswa-baru.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  async function handleCsvImport(dryRun: boolean) {
    if (!csvFile) {
      setErrorMsg("Pilih file CSV siswa terlebih dahulu.");
      return;
    }
    setErrorMsg(null);
    setSuccessMsg(null);
    setCsvBusy(true);
    try {
      const res = await importStudentsCsv(csvFile, dryRun);
      setCsvResult(res);
      if (!dryRun) {
        setSuccessMsg(
          `Import selesai: ${res.created_students_count} siswa baru ditambahkan (${res.created_parents_count} ortu baru, ${res.reused_parents_count} ortu sudah terdaftar).`
        );
        await loadAll();
      }
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.message : "Gagal memproses file CSV."
      );
    } finally {
      setCsvBusy(false);
    }
  }

  const exclusionClass = exclusionModalClassId
    ? classById.get(exclusionModalClassId) ?? null
    : null;
  const exclusionMapping = exclusionModalClassId
    ? mappings.find((m) => m.sourceClassId === exclusionModalClassId) ?? null
    : null;
  const exclusionRoster = useMemo(() => {
    if (!exclusionModalClassId) return [];
    const roster = activeStudentsByClass.get(exclusionModalClassId) ?? [];
    const q = exclusionSearch.trim().toLowerCase();
    if (!q) return roster;
    return roster.filter(
      (s) => s.name.toLowerCase().includes(q) || s.nis.toLowerCase().includes(q)
    );
  }, [exclusionModalClassId, activeStudentsByClass, exclusionSearch]);

  return (
    <>
      <AdminPageHeader
        title="Semester & Kenaikan Kelas"
        subtitle="Kelola periode semester akademik, kenaikan kelas & kelulusan khusus Semester Ganjil, serta import siswa baru via CSV."
        headerActions={
          <button
            type="button"
            onClick={() => void loadAll()}
            disabled={loading}
            className="inline-flex items-center gap-2 rounded-xl border border-[#E2E8F0] bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RefreshCw
              className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
              aria-hidden="true"
            />
            <span>Muat Ulang</span>
          </button>
        }
      />

      {successMsg ? (
        <div
          role="status"
          className="mb-5 flex items-center justify-between gap-3 rounded-2xl border border-slate-200 bg-slate-50 px-4 py-3 text-sm text-[#1E3A8A]"
        >
          <div className="flex items-center gap-2">
            <CheckCircle2 className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{successMsg}</span>
          </div>
          <button
            type="button"
            onClick={() => setSuccessMsg(null)}
            className="text-xs font-semibold underline"
          >
            Tutup
          </button>
        </div>
      ) : null}

      {errorMsg ? (
        <div
          role="alert"
          className="mb-5 flex items-center justify-between gap-3 rounded-2xl border border-red-200 bg-[#FEF2F2] px-4 py-3 text-sm text-[#B91C1C]"
        >
          <div className="flex items-center gap-2">
            <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
            <span>{errorMsg}</span>
          </div>
          <button
            type="button"
            onClick={() => setErrorMsg(null)}
            className="text-xs font-semibold underline"
          >
            Tutup
          </button>
        </div>
      ) : null}

      {/* Summary Strip */}
      <div className="mb-6 grid grid-cols-1 gap-4 sm:grid-cols-3">
        <div className="rounded-2xl border border-[#E2E8F0] bg-white p-4">
          <p className="text-xs font-semibold text-slate-500">Semester Aktif</p>
          <p className="mt-1.5 text-lg font-bold text-[#0F172A]">
            {activeSemester ? activeSemester.name : "Belum ditentukan"}
          </p>
          <p className="mt-0.5 text-xs text-slate-500">
            {activeSemester
              ? `${activeSemester.start_date} s/d ${activeSemester.end_date}`
              : "Buat & aktifkan semester di tab Daftar Semester."}
          </p>
        </div>
        <div className="rounded-2xl border border-[#E2E8F0] bg-white p-4">
          <p className="text-xs font-semibold text-slate-500">Total Kelas</p>
          <p className="mt-1.5 text-lg font-bold text-[#0F172A] tabular-nums">
            {classes.length} Rombel
          </p>
          <p className="mt-0.5 text-xs text-slate-500">
            {classes.filter((c) => c.grade_level != null).length} kelas sudah
            memiliki Tingkat (1/2/3).
          </p>
        </div>
        <div className="rounded-2xl border border-[#E2E8F0] bg-white p-4">
          <p className="text-xs font-semibold text-slate-500">Siswa Aktif</p>
          <p className="mt-1.5 text-lg font-bold text-[#0F172A] tabular-nums">
            {students.filter((s) => s.is_active).length} Siswa
          </p>
          <p className="mt-0.5 text-xs text-slate-500">
            {students.filter((s) => s.enrollment_status === "graduated").length}{" "}
            alumni/lulus tersimpan.
          </p>
        </div>
      </div>

      {/* Main Tab Card */}
      <div className="rounded-2xl border border-[#E2E8F0] bg-white">
        <div className="flex flex-wrap items-center gap-2 border-b border-[#E2E8F0] px-5 pt-4">
          {[
            {
              id: "semesters" as const,
              label: "Daftar Semester",
              icon: CalendarRange,
            },
            {
              id: "promotion" as const,
              label: "Kenaikan Kelas & Kelulusan (Ganjil)",
              icon: GraduationCap,
            },
            {
              id: "import" as const,
              label: "Import Siswa Baru (CSV)",
              icon: FileSpreadsheet,
            },
          ].map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-2 border-b-2 px-3.5 py-2.5 text-xs font-semibold transition-colors ${
                  active
                    ? "border-[#1E3A8A] text-[#1E3A8A]"
                    : "border-transparent text-slate-500 hover:text-slate-800"
                }`}
              >
                <Icon className="h-4 w-4" aria-hidden="true" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>

        {/* TAB 1: SEMESTERS */}
        {activeTab === "semesters" ? (
          <div className="p-6 space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-base font-bold text-[#0F172A]">
                  Periode Semester Akademik
                </h2>
                <p className="text-xs text-slate-500">
                  Menentukan rentang tanggal rekap absensi 1 semester bagi guru
                  dan penanda tahun ajaran aktif.
                </p>
              </div>
              <button
                type="button"
                onClick={openCreateSemesterModal}
                className="inline-flex items-center gap-1.5 rounded-xl bg-[#1E3A8A] px-4 py-2 text-xs font-semibold text-white hover:bg-[#172554]"
              >
                <Plus className="h-4 w-4" aria-hidden="true" />
                <span>Tambah Semester</span>
              </button>
            </div>

            <div className="overflow-x-auto rounded-xl border border-[#E2E8F0]">
              <table className="w-full text-left text-sm">
                <thead className="border-b border-[#E2E8F0] bg-[#F8FAFC] text-xs font-semibold text-slate-500">
                  <tr>
                    <th className="px-4 py-3">Nama Semester</th>
                    <th className="px-4 py-3">Tahun Ajaran</th>
                    <th className="px-4 py-3">Periode</th>
                    <th className="px-4 py-3">Rentang Tanggal</th>
                    <th className="px-4 py-3">Status</th>
                    <th className="px-4 py-3 text-right">Aksi</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#E2E8F0]">
                  {semesters.length === 0 ? (
                    <tr>
                      <td
                        colSpan={6}
                        className="px-4 py-8 text-center text-xs text-slate-500"
                      >
                        Belum ada data semester. Klik{" "}
                        <strong>Tambah Semester</strong> untuk memulai.
                      </td>
                    </tr>
                  ) : (
                    semesters.map((sem) => (
                      <tr key={sem.id} className="hover:bg-[#F8FAFC]">
                        <td className="px-4 py-3 font-semibold text-[#0F172A]">
                          {sem.name}
                        </td>
                        <td className="px-4 py-3 text-xs text-slate-600">
                          {sem.academic_year}
                        </td>
                        <td className="px-4 py-3">
                          <StatusBadge tone="neutral">
                            {sem.term === "ganjil" ? "Ganjil" : "Genap"}
                          </StatusBadge>
                        </td>
                        <td className="px-4 py-3 font-mono text-xs text-slate-600">
                          {sem.start_date} s/d {sem.end_date}
                        </td>
                        <td className="px-4 py-3">
                          <StatusBadge
                            tone={sem.is_active ? "primary" : "neutral"}
                          >
                            {sem.is_active ? "Aktif" : "Arsip"}
                          </StatusBadge>
                        </td>
                        <td className="px-4 py-3 text-right">
                          <div className="inline-flex items-center gap-2">
                            {!sem.is_active ? (
                              <button
                                type="button"
                                onClick={() => {
                                  setActivatingSemester(sem);
                                  setActivateResetAlfa(false);
                                }}
                                className="rounded-lg border border-[#1E3A8A]/30 bg-[#EFF6FF] px-2.5 py-1 text-xs font-semibold text-[#1E3A8A] hover:bg-blue-100"
                              >
                                Aktifkan
                              </button>
                            ) : null}
                            <button
                              type="button"
                              onClick={() => openEditSemesterModal(sem)}
                              aria-label={`Edit ${sem.name}`}
                              className="rounded-lg border border-[#E2E8F0] p-1.5 text-slate-600 hover:bg-slate-100 hover:text-[#1E3A8A]"
                            >
                              <Edit3 className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </div>
        ) : null}

        {/* TAB 2: ODD-SEMESTER PROMOTION */}
        {activeTab === "promotion" ? (
          <div className="p-6 space-y-5">
            <div>
              <h2 className="text-base font-bold text-[#0F172A]">
                Pemetaan Kenaikan Kelas & Kelulusan (Khusus Semester Ganjil)
              </h2>
              <p className="text-xs text-slate-500">
                Pindahkan siswa dari Kelas Asal ke Kelas Tujuan secara atomik
                (aman untuk rantai 1→2→3), luluskan kelas tingkat akhir tanpa
                menghapus riwayat absensi & foto wajah, serta tandai siswa yang
                tinggal kelas jika ada.
              </p>
            </div>

            <div className="grid grid-cols-1 gap-4 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] p-4 md:grid-cols-3">
              <div className="space-y-1">
                <label
                  htmlFor="promo-target-sem"
                  className="block text-xs font-semibold text-[#0F172A]"
                >
                  Semester Ganjil Tujuan
                </label>
                <select
                  id="promo-target-sem"
                  value={targetSemesterId}
                  onChange={(e) => {
                    setTargetSemesterId(e.target.value);
                    setPromoPreview(null);
                  }}
                  className="w-full rounded-xl border border-[#E2E8F0] bg-white px-3 py-2 text-xs font-semibold text-[#0F172A]"
                >
                  <option value="">-- Pilih Semester Ganjil --</option>
                  {ganjilSemesters.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name} ({s.start_date} s/d {s.end_date})
                    </option>
                  ))}
                </select>
              </div>

              <div className="space-y-1">
                <label
                  htmlFor="promo-source-sem"
                  className="block text-xs font-semibold text-[#0F172A]"
                >
                  Semester Asal (untuk Riwayat)
                </label>
                <select
                  id="promo-source-sem"
                  value={sourceSemesterId}
                  onChange={(e) => {
                    setSourceSemesterId(e.target.value);
                    setPromoPreview(null);
                  }}
                  className="w-full rounded-xl border border-[#E2E8F0] bg-white px-3 py-2 text-xs font-semibold text-[#0F172A]"
                >
                  <option value="">-- Otomatis (Semester Aktif Saat Ini) --</option>
                  {semesters.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex items-end">
                <label className="flex w-full cursor-pointer items-center gap-2 rounded-xl border border-[#E2E8F0] bg-white px-3 py-2 text-xs font-semibold text-[#0F172A]">
                  <input
                    type="checkbox"
                    checked={promoResetAlfa}
                    onChange={(e) => setPromoResetAlfa(e.target.checked)}
                    className="h-4 w-4 rounded border-slate-300 text-[#1E3A8A]"
                  />
                  <span>Reset hitungan SP Alfa siswa aktif</span>
                </label>
              </div>
            </div>

            <div className="overflow-x-auto rounded-xl border border-[#E2E8F0]">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-[#E2E8F0] bg-[#F8FAFC] font-semibold text-slate-500">
                  <tr>
                    <th className="px-4 py-3">Kelas Asal</th>
                    <th className="px-4 py-3">Siswa Aktif</th>
                    <th className="px-4 py-3">Aksi</th>
                    <th className="px-4 py-3">Kelas Tujuan</th>
                    <th className="px-4 py-3">Siswa Tinggal Kelas</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#E2E8F0]">
                  {mappings.map((row) => {
                    const src = classById.get(row.sourceClassId);
                    if (!src) return null;
                    const activeCount =
                      activeStudentsByClass.get(src.id)?.length ?? 0;
                    return (
                      <tr key={row.sourceClassId} className="hover:bg-[#F8FAFC]">
                        <td className="px-4 py-3 font-bold text-[#0F172A]">
                          <div className="flex items-center gap-2">
                            <span>{src.name}</span>
                            {src.grade_level != null ? (
                              <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] font-semibold text-slate-600">
                                Tingkat {src.grade_level}
                              </span>
                            ) : null}
                          </div>
                        </td>
                        <td className="px-4 py-3 tabular-nums text-slate-600">
                          {activeCount} siswa
                        </td>
                        <td className="px-4 py-3">
                          <select
                            aria-label={`Aksi untuk ${src.name}`}
                            value={row.action}
                            onChange={(e) => {
                              const nextAction = e.target.value as
                                | "promote"
                                | "graduate"
                                | "keep";
                              updateMappingRow(row.sourceClassId, {
                                action: nextAction,
                                targetClassId:
                                  nextAction === "promote"
                                    ? row.targetClassId
                                    : "",
                              });
                            }}
                            className="rounded-lg border border-[#E2E8F0] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#0F172A]"
                          >
                            <option value="promote">Naik Kelas</option>
                            <option value="graduate">Luluskan (Alumni)</option>
                            <option value="keep">Tetap di Kelas</option>
                          </select>
                        </td>
                        <td className="px-4 py-3">
                          {row.action === "promote" ? (
                            <div className="flex items-center gap-2">
                              <ArrowRight
                                className="h-3.5 w-3.5 text-slate-400"
                                aria-hidden="true"
                              />
                              <select
                                aria-label={`Kelas tujuan untuk ${src.name}`}
                                value={row.targetClassId}
                                onChange={(e) =>
                                  updateMappingRow(row.sourceClassId, {
                                    targetClassId: e.target.value,
                                  })
                                }
                                className="rounded-lg border border-[#E2E8F0] bg-white px-2.5 py-1.5 text-xs font-semibold text-[#0F172A]"
                              >
                                <option value="">-- Pilih Kelas Tujuan --</option>
                                {classes
                                  .filter((c) => c.id !== src.id)
                                  .map((c) => (
                                    <option key={c.id} value={c.id}>
                                      {c.name}
                                      {c.grade_level != null
                                        ? ` (Tingkat ${c.grade_level})`
                                        : ""}
                                    </option>
                                  ))}
                              </select>
                            </div>
                          ) : row.action === "graduate" ? (
                            <span className="text-slate-500">
                              Status siswa menjadi Lulus (Nonaktif)
                            </span>
                          ) : (
                            <span className="text-slate-400">
                              Tidak dipindahkan
                            </span>
                          )}
                        </td>
                        <td className="px-4 py-3">
                          {row.action !== "keep" && activeCount > 0 ? (
                            <button
                              type="button"
                              onClick={() => {
                                setExclusionSearch("");
                                setExclusionModalClassId(src.id);
                              }}
                              className="inline-flex items-center gap-1.5 rounded-lg border border-[#E2E8F0] bg-white px-2.5 py-1.5 text-xs font-semibold text-slate-700 hover:bg-slate-50"
                            >
                              <Users className="h-3.5 w-3.5" aria-hidden="true" />
                              <span>
                                {row.excludeStudentIds.length > 0
                                  ? `${row.excludeStudentIds.length} dikecualikan`
                                  : "Pilih Pengecualian"}
                              </span>
                            </button>
                          ) : (
                            <span className="text-slate-400">—</span>
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>

            <div className="flex flex-wrap items-center justify-end gap-2.5">
              <button
                type="button"
                disabled={promoBusy || mappings.length === 0}
                onClick={() => void handleRunPromotion(false)}
                className="inline-flex items-center gap-2 rounded-xl border border-[#1E3A8A]/30 bg-[#EFF6FF] px-4 py-2 text-xs font-semibold text-[#1E3A8A] hover:bg-blue-100 disabled:opacity-50"
              >
                <UserCheck className="h-4 w-4" aria-hidden="true" />
                <span>Pratinjau Dampak (Dry-Run)</span>
              </button>
              <button
                type="button"
                disabled={promoBusy || mappings.length === 0 || !promoPreview}
                onClick={() => void handleRunPromotion(true)}
                className="inline-flex items-center gap-2 rounded-xl bg-[#1E3A8A] px-4 py-2 text-xs font-semibold text-white hover:bg-[#172554] disabled:opacity-50"
              >
                <Play className="h-4 w-4" aria-hidden="true" />
                <span>Jalankan Kenaikan Kelas</span>
              </button>
            </div>

            {promoPreview ? (
              <div className="rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] p-4 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <p className="text-xs font-bold text-[#0F172A]">
                    {promoPreview.executed
                      ? `Hasil Eksekusi — ${promoPreview.target_semester_name}`
                      : `Pratinjau Dampak (Belum Disimpan) — ${promoPreview.target_semester_name}`}
                  </p>
                  <div className="flex flex-wrap gap-2 text-xs font-semibold">
                    <StatusBadge tone="primary">
                      Naik Kelas: {promoPreview.total_promoted}
                    </StatusBadge>
                    <StatusBadge tone="neutral">
                      Lulus: {promoPreview.total_graduated}
                    </StatusBadge>
                    <StatusBadge tone="neutral">
                      Tetap: {promoPreview.total_retained}
                    </StatusBadge>
                  </div>
                </div>
                <div className="overflow-x-auto rounded-lg border border-[#E2E8F0] bg-white">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-[#E2E8F0] bg-slate-50 font-semibold text-slate-500">
                      <tr>
                        <th className="px-3 py-2">Kelas Asal</th>
                        <th className="px-3 py-2">Tujuan / Aksi</th>
                        <th className="px-3 py-2 text-right">Naik</th>
                        <th className="px-3 py-2 text-right">Lulus</th>
                        <th className="px-3 py-2 text-right">Tetap</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#E2E8F0]">
                      {promoPreview.class_summaries.map((item) => (
                        <tr key={item.source_class_id}>
                          <td className="px-3 py-2 font-semibold text-[#0F172A]">
                            {item.source_class_name}
                          </td>
                          <td className="px-3 py-2 text-slate-600">
                            {item.action === "promote"
                              ? `→ ${item.target_class_name ?? "-"}`
                              : item.action === "graduate"
                                ? "Luluskan (Alumni)"
                                : "Tetap"}
                          </td>
                          <td className="px-3 py-2 text-right tabular-nums">
                            {item.promoted_count}
                          </td>
                          <td className="px-3 py-2 text-right tabular-nums">
                            {item.graduated_count}
                          </td>
                          <td className="px-3 py-2 text-right tabular-nums">
                            {item.retained_count}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            ) : null}
          </div>
        ) : null}

        {/* TAB 3: BULK CSV STUDENT IMPORT */}
        {activeTab === "import" ? (
          <div className="p-6 space-y-5">
            <div className="flex flex-wrap items-start justify-between gap-3">
              <div>
                <h2 className="text-base font-bold text-[#0F172A]">
                  Import Massal Siswa Baru (CSV)
                </h2>
                <p className="text-xs text-slate-500">
                  Masukkan daftar siswa baru tingkat 1 (atau pindahan) dari Excel
                  CSV pemisah titik koma (<code className="font-mono">;</code>)
                  atau koma (<code className="font-mono">,</code>). Nomor WA
                  orang tua yang sama otomatis ditautkan.
                </p>
              </div>
              <button
                type="button"
                onClick={handleDownloadTemplateCsv}
                className="inline-flex items-center gap-1.5 rounded-xl border border-[#E2E8F0] bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Unduh Template CSV (;)</span>
              </button>
            </div>

            <div className="rounded-xl border border-dashed border-slate-300 bg-[#F8FAFC] p-5 space-y-3">
              <p className="text-xs font-semibold text-[#0F172A]">
                Kolom wajib:{" "}
                <code className="font-mono text-[#1E3A8A]">
                  nis;nama_siswa;kelas;nama_ortu;no_wa_ortu
                </code>
              </p>
              <input
                type="file"
                accept=".csv,text/csv"
                onChange={(e) => {
                  setCsvFile(e.target.files?.[0] ?? null);
                  setCsvResult(null);
                }}
                className="block w-full text-xs text-slate-600 file:mr-3 file:rounded-lg file:border file:border-[#E2E8F0] file:bg-white file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-[#0F172A] hover:file:bg-slate-50"
              />
              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                <button
                  type="button"
                  disabled={!csvFile || csvBusy}
                  onClick={() => void handleCsvImport(true)}
                  className="inline-flex items-center gap-1.5 rounded-xl border border-[#1E3A8A]/30 bg-[#EFF6FF] px-4 py-2 text-xs font-semibold text-[#1E3A8A] hover:bg-blue-100 disabled:opacity-50"
                >
                  <FileSpreadsheet className="h-4 w-4" aria-hidden="true" />
                  <span>Validasi Data (Dry-Run)</span>
                </button>
                <button
                  type="button"
                  disabled={
                    !csvFile ||
                    csvBusy ||
                    !csvResult ||
                    csvResult.valid_count === 0
                  }
                  onClick={() => void handleCsvImport(false)}
                  className="inline-flex items-center gap-1.5 rounded-xl bg-[#1E3A8A] px-4 py-2 text-xs font-semibold text-white hover:bg-[#172554] disabled:opacity-50"
                >
                  <Upload className="h-4 w-4" aria-hidden="true" />
                  <span>Import Siswa Sekarang</span>
                </button>
              </div>
            </div>

            {csvResult ? (
              <div className="rounded-xl border border-[#E2E8F0] bg-white p-4 space-y-3">
                <div className="flex flex-wrap items-center gap-2 text-xs font-semibold">
                  <StatusBadge tone="neutral">
                    Total Baris: {csvResult.total_rows}
                  </StatusBadge>
                  <StatusBadge tone="primary">
                    Baris Valid: {csvResult.valid_count}
                  </StatusBadge>
                  {!csvResult.dry_run ? (
                    <StatusBadge tone="primary">
                      Tersimpan: {csvResult.created_students_count} siswa
                    </StatusBadge>
                  ) : null}
                  {csvResult.errors.length > 0 ? (
                    <StatusBadge tone="danger">
                      Gagal Validasi: {csvResult.errors.length} baris
                    </StatusBadge>
                  ) : null}
                </div>

                {csvResult.errors.length > 0 ? (
                  <div className="overflow-x-auto rounded-lg border border-red-200">
                    <table className="w-full text-left text-xs">
                      <thead className="border-b border-red-200 bg-[#FEF2F2] font-semibold text-[#B91C1C]">
                        <tr>
                          <th className="px-3 py-2">Baris</th>
                          <th className="px-3 py-2">NIS</th>
                          <th className="px-3 py-2">Nama Siswa</th>
                          <th className="px-3 py-2">Keterangan Error</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-red-100">
                        {csvResult.errors.map((err, idx) => (
                          <tr key={`${err.row_number}-${idx}`}>
                            <td className="px-3 py-2 font-mono">
                              #{err.row_number}
                            </td>
                            <td className="px-3 py-2 font-mono">
                              {err.nis ?? "-"}
                            </td>
                            <td className="px-3 py-2">
                              {err.student_name ?? "-"}
                            </td>
                            <td className="px-3 py-2 text-[#B91C1C]">
                              {err.error}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <p className="text-xs text-slate-600">
                    Seluruh baris valid dan siap diimpor ke sistem.
                  </p>
                )}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Create / Edit Semester Modal */}
      <Modal
        open={semesterModalOpen}
        onClose={() => setSemesterModalOpen(false)}
        preventClose={savingSemester}
        title={editingSemester ? "Edit Semester" : "Tambah Semester Baru"}
        subtitle="Tentukan nama semester, periode (Ganjil/Genap), serta rentang tanggal."
      >
        <form onSubmit={handleSaveSemester} className="space-y-4">
          <div className="space-y-1.5">
            <label
              htmlFor="sem-name"
              className="block text-xs font-semibold text-[#0F172A]"
            >
              Nama Semester
            </label>
            <input
              id="sem-name"
              type="text"
              required
              value={semName}
              onChange={(e) => setSemName(e.target.value)}
              placeholder="Contoh: 2026/2027 Ganjil"
              className="w-full rounded-xl border border-[#E2E8F0] px-3.5 py-2 text-sm"
            />
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label
                htmlFor="sem-year"
                className="block text-xs font-semibold text-[#0F172A]"
              >
                Tahun Ajaran
              </label>
              <input
                id="sem-year"
                type="text"
                required
                value={semYear}
                onChange={(e) => setSemYear(e.target.value)}
                placeholder="2026/2027"
                className="w-full rounded-xl border border-[#E2E8F0] px-3.5 py-2 text-sm"
              />
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor="sem-term"
                className="block text-xs font-semibold text-[#0F172A]"
              >
                Periode
              </label>
              <select
                id="sem-term"
                value={semTerm}
                onChange={(e) =>
                  setSemTerm(e.target.value === "genap" ? "genap" : "ganjil")
                }
                className="w-full rounded-xl border border-[#E2E8F0] bg-white px-3.5 py-2 text-sm"
              >
                <option value="ganjil">Ganjil (Tahun Ajaran Baru)</option>
                <option value="genap">Genap</option>
              </select>
            </div>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1.5">
              <label
                htmlFor="sem-start"
                className="block text-xs font-semibold text-[#0F172A]"
              >
                Tanggal Mulai
              </label>
              <input
                id="sem-start"
                type="date"
                required
                value={semStart}
                onChange={(e) => setSemStart(e.target.value)}
                className="w-full rounded-xl border border-[#E2E8F0] px-3.5 py-2 text-sm"
              />
            </div>
            <div className="space-y-1.5">
              <label
                htmlFor="sem-end"
                className="block text-xs font-semibold text-[#0F172A]"
              >
                Tanggal Selesai
              </label>
              <input
                id="sem-end"
                type="date"
                required
                value={semEnd}
                onChange={(e) => setSemEnd(e.target.value)}
                className="w-full rounded-xl border border-[#E2E8F0] px-3.5 py-2 text-sm"
              />
            </div>
          </div>

          <label className="flex cursor-pointer items-center gap-2.5 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] px-3.5 py-2.5 text-xs font-semibold text-[#0F172A]">
            <input
              type="checkbox"
              checked={semIsActive}
              onChange={(e) => setSemIsActive(e.target.checked)}
              className="h-4 w-4 rounded border-slate-300 text-[#1E3A8A]"
            />
            <span>Jadikan sebagai semester aktif saat ini</span>
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              disabled={savingSemester}
              onClick={() => setSemesterModalOpen(false)}
              className="rounded-xl border border-[#E2E8F0] px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              Batal
            </button>
            <button
              type="submit"
              disabled={savingSemester}
              className="rounded-xl bg-[#1E3A8A] px-4 py-2 text-xs font-semibold text-white hover:bg-[#172554] disabled:opacity-50"
            >
              {savingSemester ? "Menyimpan..." : "Simpan Semester"}
            </button>
          </div>
        </form>
      </Modal>

      {/* Activate Semester Modal */}
      <Modal
        open={activatingSemester != null}
        onClose={() => setActivatingSemester(null)}
        preventClose={activatingBusy}
        title="Aktifkan Semester"
        subtitle={
          activatingSemester
            ? `Aktifkan "${activatingSemester.name}" sebagai periode berjalan sekolah.`
            : undefined
        }
      >
        <div className="space-y-4">
          <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-[#E2E8F0] bg-[#F8FAFC] p-3 text-xs text-[#0F172A]">
            <input
              type="checkbox"
              checked={activateResetAlfa}
              onChange={(e) => setActivateResetAlfa(e.target.checked)}
              className="mt-0.5 h-4 w-4 rounded border-slate-300 text-[#1E3A8A]"
            />
            <span>
              <strong>Reset hitungan SP Alfa siswa aktif ke 0</strong> (disarankan
              saat membuka semester baru).
            </span>
          </label>

          <div className="flex justify-end gap-2">
            <button
              type="button"
              disabled={activatingBusy}
              onClick={() => setActivatingSemester(null)}
              className="rounded-xl border border-[#E2E8F0] px-4 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50"
            >
              Batal
            </button>
            <button
              type="button"
              disabled={activatingBusy}
              onClick={() => void handleConfirmActivate()}
              className="rounded-xl bg-[#1E3A8A] px-4 py-2 text-xs font-semibold text-white hover:bg-[#172554] disabled:opacity-50"
            >
              {activatingBusy ? "Mengaktifkan..." : "Konfirmasi Aktifkan"}
            </button>
          </div>
        </div>
      </Modal>

      {/* Retained Student Exclusion Picker Modal */}
      <Modal
        open={exclusionModalClassId != null}
        onClose={() => setExclusionModalClassId(null)}
        title={
          exclusionClass
            ? `Pengecualian Tinggal Kelas — ${exclusionClass.name}`
            : "Pengecualian Siswa"
        }
        subtitle="Centang siswa yang TIDAK ikut naik kelas / lulus (tetap di kelas asal)."
      >
        <div className="space-y-3">
          <input
            type="search"
            value={exclusionSearch}
            onChange={(e) => setExclusionSearch(e.target.value)}
            placeholder="Cari nama atau NIS siswa..."
            className="w-full rounded-xl border border-[#E2E8F0] px-3 py-2 text-xs"
          />
          <div className="max-h-72 overflow-y-auto divide-y divide-[#E2E8F0] rounded-xl border border-[#E2E8F0]">
            {exclusionRoster.length === 0 ? (
              <p className="py-6 text-center text-xs text-slate-500">
                Tidak ada siswa aktif yang cocok.
              </p>
            ) : (
              exclusionRoster.map((st) => {
                const checked =
                  exclusionMapping?.excludeStudentIds.includes(st.id) ?? false;
                return (
                  <label
                    key={st.id}
                    className="flex cursor-pointer items-center justify-between gap-2 px-3 py-2.5 text-xs hover:bg-slate-50"
                  >
                    <div>
                      <p className="font-semibold text-[#0F172A]">{st.name}</p>
                      <p className="font-mono text-[11px] text-slate-500">
                        NIS {st.nis}
                      </p>
                    </div>
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() =>
                        exclusionModalClassId &&
                        toggleExcludedStudent(exclusionModalClassId, st.id)
                      }
                      className="h-4 w-4 rounded border-slate-300 text-[#1E3A8A]"
                    />
                  </label>
                );
              })
            )}
          </div>
          <div className="flex justify-end">
            <button
              type="button"
              onClick={() => setExclusionModalClassId(null)}
              className="rounded-xl bg-[#1E3A8A] px-4 py-2 text-xs font-semibold text-white hover:bg-[#172554]"
            >
              Selesai
            </button>
          </div>
        </div>
      </Modal>
    </>
  );
}
