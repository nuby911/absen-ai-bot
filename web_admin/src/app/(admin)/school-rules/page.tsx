"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AlertCircle,
  BellRing,
  CalendarOff,
  CheckCircle2,
  Clock,
  Play,
  Plus,
  RefreshCw,
  Save,
  ShieldAlert,
  Trash2,
  UserCheck,
} from "lucide-react";
import { AdminPageHeader } from "@/components/AdminShell";
import { StatusBadge } from "@/components/StatusBadge";
import {
  ApiError,
  createHoliday,
  createSubstitution,
  deleteHoliday,
  deleteSubstitution,
  getHolidays,
  getSchedules,
  getSchoolRules,
  getSubstitutions,
  getTeachers,
  triggerDailyReconcile,
  updateSchoolRules,
  type DailyReconcileResult,
  type Schedule,
  type ScheduleSubstitution,
  type SchoolHoliday,
  type UserProfile,
} from "@/lib/api";
import {
  DAY_NAMES_ID,
  formatTimeShort,
  formatTodayWibIso,
  formatWibDate,
} from "@/lib/format";

type TabKey = "rules" | "holidays" | "substitutions";

const HOURS_24 = Array.from({ length: 24 }, (_, i) =>
  String(i).padStart(2, "0")
);
const MINUTES_60 = Array.from({ length: 60 }, (_, i) =>
  String(i).padStart(2, "0")
);

function parseHhMm(value: string): [string, string] {
  const match = /^(\d{2}):(\d{2})/.exec(value.trim());
  if (!match) return ["00", "00"];
  const hh = Number.parseInt(match[1], 10);
  const mm = Number.parseInt(match[2], 10);
  const safeH = Number.isFinite(hh) && hh >= 0 && hh <= 23 ? match[1] : "00";
  const safeM = Number.isFinite(mm) && mm >= 0 && mm <= 59 ? match[2] : "00";
  return [safeH, safeM];
}

function Time24Select({
  id,
  label,
  value,
  onChange,
}: {
  id: string;
  label: string;
  value: string;
  onChange: (next: string) => void;
}) {
  const [hour, minute] = parseHhMm(value);
  return (
    <div>
      <label
        htmlFor={`${id}-hour`}
        className="mb-1.5 block text-xs font-semibold text-slate-700"
      >
        {label}
      </label>
      <div className="flex items-center gap-2">
        <select
          id={`${id}-hour`}
          aria-label={`${label} (Jam)`}
          value={hour}
          onChange={(e) => onChange(`${e.target.value}:${minute}`)}
          className="flex-1 rounded-xl border border-slate-200 bg-white px-3 py-2 font-mono text-sm font-semibold text-slate-900 focus:border-blue-500 focus:outline-none"
        >
          {HOURS_24.map((h) => (
            <option key={h} value={h}>
              {h}
            </option>
          ))}
        </select>
        <span className="font-mono text-sm font-bold text-slate-400">:</span>
        <select
          id={`${id}-minute`}
          aria-label={`${label} (Menit)`}
          value={minute}
          onChange={(e) => onChange(`${hour}:${e.target.value}`)}
          className="flex-1 rounded-xl border border-slate-200 bg-white px-3 py-2 font-mono text-sm font-semibold text-slate-900 focus:border-blue-500 focus:outline-none"
        >
          {MINUTES_60.map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <span className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-2 text-xs font-semibold text-slate-600">
          WIB
        </span>
      </div>
    </div>
  );
}

function isoWeekdayFromDateStr(isoDate: string): number | null {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(isoDate)) return null;
  const parsed = new Date(`${isoDate}T00:00:00Z`);
  if (Number.isNaN(parsed.getTime())) return null;
  const jsDay = parsed.getUTCDay(); // 0=Sun..6=Sat
  return jsDay === 0 ? 7 : jsDay;
}

export default function SchoolRulesPage() {
  const [activeTab, setActiveTab] = useState<TabKey>("rules");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // School rules state
  const [activeDays, setActiveDays] = useState<number[]>([1, 2, 3, 4, 5, 6]);
  const [gateStartTime, setGateStartTime] = useState("05:00");
  const [gateEndTime, setGateEndTime] = useState("08:00");
  const [enableGateOut, setEnableGateOut] = useState(false);
  const [enforceWindow, setEnforceWindow] = useState(true);
  const [unlockMinutes, setUnlockMinutes] = useState("120");
  const [alfaCountMode, setAlfaCountMode] = useState<"daily" | "subject">("daily");
  const [thresholdsInput, setThresholdsInput] = useState("3, 5");
  const [reconcileTime, setReconcileTime] = useState("15:00");
  const [savingRules, setSavingRules] = useState(false);

  // Manual reconcile trigger state
  const [reconcileDate, setReconcileDate] = useState(() => formatTodayWibIso());
  const [reconciling, setReconciling] = useState(false);
  const [reconcileResult, setReconcileResult] = useState<DailyReconcileResult | null>(
    null
  );

  // Holidays state
  const [holidays, setHolidays] = useState<SchoolHoliday[]>([]);
  const [holidayDate, setHolidayDate] = useState(() => formatTodayWibIso());
  const [holidayTitle, setHolidayTitle] = useState("");
  const [holidayDesc, setHolidayDesc] = useState("");
  const [savingHoliday, setSavingHoliday] = useState(false);

  // Substitutions (Inval) state
  const [substitutions, setSubstitutions] = useState<ScheduleSubstitution[]>([]);
  const [schedules, setSchedules] = useState<Schedule[]>([]);
  const [teachers, setTeachers] = useState<UserProfile[]>([]);
  const [subDate, setSubDate] = useState(() => formatTodayWibIso());
  const [selectedScheduleId, setSelectedScheduleId] = useState("");
  const [subTeacherId, setSubTeacherId] = useState("");
  const [subNote, setSubNote] = useState("");
  const [savingSub, setSavingSub] = useState(false);

  const fetchAll = useCallback(async () => {
    const [rulesRes, holidaysRes, subsRes, schedulesRes, teachersRes] =
      await Promise.all([
        getSchoolRules(),
        getHolidays(),
        getSubstitutions(),
        getSchedules(),
        getTeachers(),
      ]);
    return { rulesRes, holidaysRes, subsRes, schedulesRes, teachersRes };
  }, []);

  const applyLoadedData = useCallback(
    (data: Awaited<ReturnType<typeof fetchAll>>) => {
      setActiveDays(data.rulesRes.school_active_days);
      setGateStartTime(data.rulesRes.gate_in_start_time);
      setGateEndTime(data.rulesRes.gate_in_end_time);
      setEnableGateOut(data.rulesRes.enable_gate_out);
      setEnforceWindow(data.rulesRes.enforce_schedule_time_window);
      setUnlockMinutes(String(data.rulesRes.unlock_window_minutes));
      setAlfaCountMode(data.rulesRes.alfa_count_mode);
      setThresholdsInput(data.rulesRes.alfa_warning_thresholds.join(", "));
      setReconcileTime(data.rulesRes.daily_reconcile_time);
      setHolidays(data.holidaysRes);
      setSubstitutions(data.subsRes);
      setSchedules(data.schedulesRes);
      setTeachers(data.teachersRes);
    },
    []
  );

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await fetchAll();
      applyLoadedData(data);
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Gagal memuat pengaturan sekolah."
      );
    } finally {
      setLoading(false);
    }
  }, [applyLoadedData, fetchAll]);

  useEffect(() => {
    let cancelled = false;
    async function init() {
      try {
        const data = await fetchAll();
        if (cancelled) return;
        applyLoadedData(data);
        setError(null);
      } catch (err) {
        if (cancelled) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "Gagal memuat pengaturan sekolah."
        );
      } finally {
        if (!cancelled) {
          setLoading(false);
        }
      }
    }
    void init();
    return () => {
      cancelled = true;
    };
  }, [applyLoadedData, fetchAll]);

  const toggleDay = (day: number) => {
    setActiveDays((prev) => {
      if (prev.includes(day)) {
        if (prev.length === 1) return prev;
        return prev.filter((d) => d !== day);
      }
      return [...prev, day].sort((a, b) => a - b);
    });
  };

  async function handleSaveRules(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);

    const parsedThresholds = thresholdsInput
      .split(/[,;\s]+/)
      .map((s) => Number.parseInt(s.trim(), 10))
      .filter((n) => Number.isFinite(n) && n >= 1);

    if (parsedThresholds.length === 0) {
      setError("Ambang batas SP Alfa minimal berisi satu angka >= 1 (contoh: 3, 5).");
      return;
    }

    const parsedUnlockMins = Number.parseInt(unlockMinutes, 10);
    if (!Number.isFinite(parsedUnlockMins) || parsedUnlockMins < 15 || parsedUnlockMins > 1440) {
      setError("Durasi buka kunci harus antara 15 hingga 1440 menit.");
      return;
    }

    if (gateEndTime <= gateStartTime) {
      setError(
        `Jam tutup gerbang (${gateEndTime} WIB) harus lebih lambat dari jam buka gerbang (${gateStartTime} WIB).`
      );
      return;
    }

    setSavingRules(true);
    try {
      const updated = await updateSchoolRules({
        school_active_days: activeDays,
        gate_in_start_time: gateStartTime,
        gate_in_end_time: gateEndTime,
        enable_gate_out: enableGateOut,
        enforce_schedule_time_window: enforceWindow,
        unlock_window_minutes: parsedUnlockMins,
        alfa_count_mode: alfaCountMode,
        alfa_warning_thresholds: parsedThresholds,
        daily_reconcile_time: reconcileTime,
      });
      setActiveDays(updated.school_active_days);
      setGateStartTime(updated.gate_in_start_time);
      setGateEndTime(updated.gate_in_end_time);
      setReconcileTime(updated.daily_reconcile_time);
      setThresholdsInput(updated.alfa_warning_thresholds.join(", "));
      setSuccessMsg("Aturan operasional sekolah dan peringatan alfa berhasil disimpan.");
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Gagal menyimpan aturan sekolah."
      );
    } finally {
      setSavingRules(false);
    }
  }

  async function handleRunReconcile() {
    setError(null);
    setSuccessMsg(null);
    setReconciling(true);
    try {
      const res = await triggerDailyReconcile({
        target_date: reconcileDate,
        force: true,
      });
      setReconcileResult(res);
      setSuccessMsg("Evaluasi akhir hari dan pengecekan peringatan alfa selesai dijalankan.");
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Gagal menjalankan evaluasi harian."
      );
    } finally {
      setReconciling(false);
    }
  }

  async function handleAddHoliday(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);
    if (!holidayDate || !holidayTitle.trim()) {
      setError("Tanggal dan nama hari libur wajib diisi.");
      return;
    }
    setSavingHoliday(true);
    try {
      const created = await createHoliday({
        holiday_date: holidayDate,
        title: holidayTitle.trim(),
        description: holidayDesc.trim() || null,
      });
      setHolidays((prev) =>
        [...prev, created].sort((a, b) => a.holiday_date.localeCompare(b.holiday_date))
      );
      setHolidayTitle("");
      setHolidayDesc("");
      setSuccessMsg(`Tanggal merah "${created.title}" berhasil ditambahkan.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Gagal menambah hari libur.");
    } finally {
      setSavingHoliday(false);
    }
  }

  async function handleDeleteHoliday(holiday: SchoolHoliday) {
    setError(null);
    setSuccessMsg(null);
    try {
      await deleteHoliday(holiday.id);
      setHolidays((prev) => prev.filter((item) => item.id !== holiday.id));
      setSuccessMsg(`Hari libur "${holiday.title}" dihapus.`);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Gagal menghapus hari libur.");
    }
  }

  const subWeekday = useMemo(() => isoWeekdayFromDateStr(subDate), [subDate]);

  const matchingSchedules = useMemo(() => {
    if (!subWeekday) return [];
    return schedules
      .filter((s) => s.day_of_week === subWeekday)
      .sort((a, b) => a.start_time.localeCompare(b.start_time));
  }, [schedules, subWeekday]);

  const selectedSchedule = useMemo(
    () => matchingSchedules.find((s) => s.id === selectedScheduleId) ?? null,
    [matchingSchedules, selectedScheduleId]
  );

  const eligibleSubTeachers = useMemo(() => {
    if (!selectedSchedule) return teachers;
    return teachers.filter((t) => t.id !== selectedSchedule.teacher_id);
  }, [teachers, selectedSchedule]);

  async function handleAddSubstitution(e: FormEvent) {
    e.preventDefault();
    setError(null);
    setSuccessMsg(null);
    if (!subDate || !selectedScheduleId || !subTeacherId) {
      setError("Pilih tanggal, jadwal mapel, dan guru pengganti.");
      return;
    }
    setSavingSub(true);
    try {
      const created = await createSubstitution({
        schedule_id: selectedScheduleId,
        substitute_teacher_id: subTeacherId,
        sub_date: subDate,
        note: subNote.trim() || null,
      });
      setSubstitutions((prev) => [created, ...prev]);
      setSelectedScheduleId("");
      setSubTeacherId("");
      setSubNote("");
      setSuccessMsg(
        `Guru pengganti ${created.substitute_teacher_name} ditugaskan untuk ${created.class_name} (${created.subject_name}).`
      );
    } catch (err) {
      setError(
        err instanceof ApiError ? err.message : "Gagal menugaskan guru pengganti."
      );
    } finally {
      setSavingSub(false);
    }
  }

  async function handleDeleteSubstitution(sub: ScheduleSubstitution) {
    setError(null);
    setSuccessMsg(null);
    try {
      await deleteSubstitution(sub.id);
      setSubstitutions((prev) => prev.filter((item) => item.id !== sub.id));
      setSuccessMsg("Penugasan guru pengganti dibatalkan.");
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Gagal membatalkan guru pengganti."
      );
    }
  }

  const headerActions = (
    <button
      type="button"
      onClick={loadAll}
      disabled={loading}
      className="inline-flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3.5 py-2 text-xs font-semibold text-slate-700 shadow-xs transition-colors hover:bg-slate-50 disabled:opacity-50"
    >
      <RefreshCw className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`} />
      Muat Ulang
    </button>
  );

  return (
    <div className="space-y-6">
      <AdminPageHeader
        title="Aturan, Libur & Guru Pengganti"
        subtitle="Kelola hari efektif sekolah, jam gerbang pagi, kalender libur, guru inval, dan aturan SP Alfa"
        headerActions={headerActions}
      />

      {error ? (
        <div className="flex items-start gap-2.5 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          <AlertCircle className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{error}</span>
        </div>
      ) : null}

      {successMsg ? (
        <div className="flex items-start gap-2.5 rounded-xl border border-emerald-200 bg-emerald-50 px-4 py-3 text-sm text-emerald-700">
          <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" />
          <span>{successMsg}</span>
        </div>
      ) : null}

      {/* Tabs */}
      <div className="flex flex-wrap gap-2 rounded-2xl border border-slate-200 bg-white p-1.5 shadow-xs">
        <button
          type="button"
          onClick={() => setActiveTab("rules")}
          className={`inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors ${
            activeTab === "rules"
              ? "bg-[#1D4ED8] text-white shadow-xs"
              : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          <Clock className="h-4 w-4" />
          Aturan Sekolah & SP Alfa
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("holidays")}
          className={`inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors ${
            activeTab === "holidays"
              ? "bg-[#1D4ED8] text-white shadow-xs"
              : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          <CalendarOff className="h-4 w-4" />
          Kalender Libur ({holidays.length})
        </button>
        <button
          type="button"
          onClick={() => setActiveTab("substitutions")}
          className={`inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors ${
            activeTab === "substitutions"
              ? "bg-[#1D4ED8] text-white shadow-xs"
              : "text-slate-600 hover:bg-slate-100"
          }`}
        >
          <UserCheck className="h-4 w-4" />
          Guru Pengganti / Inval ({substitutions.length})
        </button>
      </div>

      {loading ? (
        <div className="rounded-2xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500">
          Memuat konfigurasi sekolah...
        </div>
      ) : null}

      {!loading && activeTab === "rules" ? (
        <div className="grid gap-6 lg:grid-cols-3">
          <form
            onSubmit={handleSaveRules}
            className="space-y-6 rounded-2xl border border-slate-200 bg-white p-6 shadow-xs lg:col-span-2"
          >
            <div>
              <h2 className="text-base font-bold text-slate-900">
                Hari Efektif & Gerbang Pagi
              </h2>
              <p className="mt-1 text-xs text-slate-500">
                Presensi wajah hanya berlaku di sesi gerbang pagi. Sesi mata pelajaran
                dilakukan manual oleh guru tanpa PIN.
              </p>

              <div className="mt-4">
                <label className="mb-2 block text-xs font-semibold text-slate-700">
                  Hari Sekolah Aktif
                </label>
                <div className="flex flex-wrap gap-2">
                  {[1, 2, 3, 4, 5, 6, 7].map((day) => {
                    const checked = activeDays.includes(day);
                    return (
                      <button
                        key={day}
                        type="button"
                        onClick={() => toggleDay(day)}
                        className={`rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors ${
                          checked
                            ? "border-blue-600 bg-blue-50 text-blue-700"
                            : "border-slate-200 bg-slate-50 text-slate-500 hover:bg-slate-100"
                        }`}
                      >
                        {DAY_NAMES_ID[day]}
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="mt-4 grid gap-4 sm:grid-cols-2">
                <Time24Select
                  id="gate-start"
                  label="Jam Buka Gerbang Masuk (Format 24 Jam)"
                  value={gateStartTime}
                  onChange={setGateStartTime}
                />
                <Time24Select
                  id="gate-end"
                  label="Jam Tutup Otomatis Gerbang (Format 24 Jam)"
                  value={gateEndTime}
                  onChange={setGateEndTime}
                />
              </div>

              <div className="mt-4 space-y-3 rounded-xl border border-slate-100 bg-slate-50/70 p-4">
                <label className="flex items-start gap-3 text-sm text-slate-800">
                  <input
                    type="checkbox"
                    checked={enforceWindow}
                    onChange={(e) => setEnforceWindow(e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-300 text-blue-600"
                  />
                  <span>
                    <span className="font-semibold">
                      Kunci Sesi Sesuai Jam Jadwal
                    </span>
                    <span className="mt-0.5 block text-xs text-slate-500">
                      Guru tidak dapat membuka sesi sebelum jam mulai atau setelah jam selesai
                      (kecuali dengan persetujuan buka kunci Admin).
                    </span>
                  </span>
                </label>

                <label className="flex items-start gap-3 text-sm text-slate-800">
                  <input
                    type="checkbox"
                    checked={enableGateOut}
                    onChange={(e) => setEnableGateOut(e.target.checked)}
                    className="mt-0.5 h-4 w-4 rounded border-slate-300 text-blue-600"
                  />
                  <span>
                    <span className="font-semibold">Aktifkan Sesi Gerbang Pulang</span>
                    <span className="mt-0.5 block text-xs text-slate-500">
                      Secara default dinonaktifkan agar guru hanya membuka Gerbang Masuk pagi.
                    </span>
                  </span>
                </label>
              </div>
            </div>

            <div className="border-t border-slate-200 pt-5">
              <h2 className="text-base font-bold text-slate-900">
                Aturan Peringatan Alfa (SP) & Evaluasi Harian
              </h2>
              <div className="mt-4 grid gap-4 sm:grid-cols-2">
                <div>
                  <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                    Metode Hitung Alfa
                  </label>
                  <select
                    value={alfaCountMode}
                    onChange={(e) =>
                      setAlfaCountMode(e.target.value as "daily" | "subject")
                    }
                    className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                  >
                    <option value="daily">Per Hari Tidak Masuk Sekolah</option>
                    <option value="subject">Per Sesi Mata Pelajaran</option>
                  </select>
                </div>

                <div>
                  <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                    Batas Peringatan WA (pisahkan koma)
                  </label>
                  <input
                    type="text"
                    value={thresholdsInput}
                    onChange={(e) => setThresholdsInput(e.target.value)}
                    placeholder="3, 5"
                    className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                    required
                  />
                  <p className="mt-1 text-[11px] text-slate-500">
                    Contoh: 3, 5 (SP1 saat alfa ke-3, SP2 saat alfa ke-5, hanya terkirim sekali).
                  </p>
                </div>

                <div>
                  <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                    Durasi Default Buka Kunci (menit)
                  </label>
                  <input
                    type="number"
                    min={15}
                    max={1440}
                    value={unlockMinutes}
                    onChange={(e) => setUnlockMinutes(e.target.value)}
                    className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                    required
                  />
                </div>

                <Time24Select
                  id="reconcile-time"
                  label="Jam Evaluasi & Notifikasi Akhir Hari (Format 24 Jam)"
                  value={reconcileTime}
                  onChange={setReconcileTime}
                />
              </div>
            </div>

            <div className="flex justify-end border-t border-slate-200 pt-4">
              <button
                type="submit"
                disabled={savingRules}
                className="inline-flex items-center gap-2 rounded-xl bg-[#1D4ED8] px-5 py-2.5 text-sm font-semibold text-white shadow-xs transition-colors hover:bg-blue-700 disabled:opacity-50"
              >
                <Save className="h-4 w-4" />
                {savingRules ? "Menyimpan..." : "Simpan Aturan Sekolah"}
              </button>
            </div>
          </form>

          {/* Daily reconciliation runner */}
          <div className="space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-xs">
            <div className="flex items-center gap-2.5">
              <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-50 text-amber-600">
                <BellRing className="h-4 w-4" />
              </div>
              <div>
                <h3 className="text-sm font-bold text-slate-900">
                  Evaluasi Akhir Hari & Notif WA
                </h3>
                <p className="text-xs text-slate-500">
                  Otomatis berjalan setelah jam {reconcileTime} WIB
                </p>
              </div>
            </div>

            <p className="text-xs leading-relaxed text-slate-600">
              Menutup sesi yang lewat jam selesai, mengirim pesan WA ke orang tua jika
              siswa tidak hadir sama sekali atau masuk kelas tanpa scan gerbang pagi, serta
              mengirim peringatan SP Alfa bila mencapai batas.
            </p>

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Tanggal Evaluasi
              </label>
              <input
                type="date"
                value={reconcileDate}
                onChange={(e) => setReconcileDate(e.target.value)}
                className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
              />
            </div>

            <button
              type="button"
              onClick={handleRunReconcile}
              disabled={reconciling}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-amber-600 px-4 py-2.5 text-sm font-semibold text-white transition-colors hover:bg-amber-700 disabled:opacity-50"
            >
              <Play className="h-4 w-4" />
              {reconciling ? "Memproses..." : "Jalankan Evaluasi Harian Sekarang"}
            </button>

            {reconcileResult ? (
              <div className="space-y-1.5 rounded-xl border border-slate-200 bg-slate-50 p-3.5 text-xs text-slate-700">
                <p className="font-semibold text-slate-900">
                  Hasil Tanggal {formatWibDate(reconcileResult.target_date)}
                </p>
                {reconcileResult.skipped_reason ? (
                  <p className="text-amber-700">
                    Dilewati: {reconcileResult.skipped_reason}
                  </p>
                ) : (
                  <>
                    <p>Sesi ditutup otomatis: {reconcileResult.auto_closed_sessions}</p>
                    <p>WA Tidak Masuk Sekolah: {reconcileResult.absent_alerts_sent}</p>
                    <p>WA Masuk Tanpa Gerbang: {reconcileResult.missed_gate_alerts_sent}</p>
                    <p>WA Peringatan SP Alfa: {reconcileResult.alfa_warning_alerts_sent}</p>
                  </>
                )}
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      {!loading && activeTab === "holidays" ? (
        <div className="grid gap-6 lg:grid-cols-3">
          <form
            onSubmit={handleAddHoliday}
            className="space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-xs"
          >
            <h2 className="text-base font-bold text-slate-900">
              Tambah Tanggal Merah / Libur
            </h2>
            <p className="text-xs text-slate-500">
              Pada tanggal libur, jadwal presensi dinonaktifkan dan notifikasi akhir hari
              otomatis tidak dijalankan.
            </p>
            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Tanggal Libur
              </label>
              <input
                type="date"
                value={holidayDate}
                onChange={(e) => setHolidayDate(e.target.value)}
                className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                required
              />
            </div>
            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Nama Hari Libur
              </label>
              <input
                type="text"
                value={holidayTitle}
                onChange={(e) => setHolidayTitle(e.target.value)}
                placeholder="Contoh: Hari Raya Idul Fitri"
                className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                required
              />
            </div>
            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Keterangan (opsional)
              </label>
              <textarea
                rows={2}
                value={holidayDesc}
                onChange={(e) => setHolidayDesc(e.target.value)}
                placeholder="Cuti bersama / kegiatan internal sekolah"
                className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
              />
            </div>
            <button
              type="submit"
              disabled={savingHoliday}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-[#1D4ED8] px-4 py-2.5 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
            >
              <Plus className="h-4 w-4" />
              {savingHoliday ? "Menambahkan..." : "Tambah Hari Libur"}
            </button>
          </form>

          <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs lg:col-span-2">
            <div className="border-b border-slate-200 px-6 py-4">
              <h3 className="text-sm font-bold text-slate-900">
                Daftar Hari Libur Terdaftar
              </h3>
            </div>
            {holidays.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-500">
                Belum ada tanggal merah atau hari libur terdaftar.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-50 text-xs font-semibold uppercase text-slate-500">
                    <tr>
                      <th className="px-6 py-3">Tanggal</th>
                      <th className="px-6 py-3">Keterangan</th>
                      <th className="px-6 py-3 text-right">Aksi</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {holidays.map((item) => (
                      <tr key={item.id} className="hover:bg-slate-50/70">
                        <td className="whitespace-nowrap px-6 py-3.5 font-medium text-slate-900">
                          {formatWibDate(item.holiday_date)}
                        </td>
                        <td className="px-6 py-3.5">
                          <p className="font-semibold text-slate-900">{item.title}</p>
                          {item.description ? (
                            <p className="text-xs text-slate-500">{item.description}</p>
                          ) : null}
                        </td>
                        <td className="px-6 py-3.5 text-right">
                          <button
                            type="button"
                            onClick={() => handleDeleteHoliday(item)}
                            className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-700 hover:bg-red-100"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            Hapus
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      ) : null}

      {!loading && activeTab === "substitutions" ? (
        <div className="grid gap-6 lg:grid-cols-3">
          <form
            onSubmit={handleAddSubstitution}
            className="space-y-4 rounded-2xl border border-slate-200 bg-white p-6 shadow-xs"
          >
            <h2 className="text-base font-bold text-slate-900">
              Assign Guru Pengganti (Inval)
            </h2>
            <p className="text-xs text-slate-500">
              Jadwal kelas pada tanggal tersebut otomatis berpindah ke aplikasi guru
              pengganti dan tersembunyi dari guru asli.
            </p>
            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Tanggal Inval
              </label>
              <input
                type="date"
                value={subDate}
                onChange={(e) => {
                  setSubDate(e.target.value);
                  setSelectedScheduleId("");
                }}
                className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                required
              />
              {subWeekday ? (
                <p className="mt-1 text-[11px] text-slate-500">
                  Hari: {DAY_NAMES_ID[subWeekday]}
                </p>
              ) : null}
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Jadwal Pelajaran di Tanggal Tersebut
              </label>
              <select
                value={selectedScheduleId}
                onChange={(e) => {
                  setSelectedScheduleId(e.target.value);
                  setSubTeacherId("");
                }}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                required
              >
                <option value="">-- Pilih Jadwal --</option>
                {matchingSchedules.map((sched) => (
                  <option key={sched.id} value={sched.id}>
                    {sched.class_name} • {sched.subject_name} (
                    {formatTimeShort(sched.start_time)}–{formatTimeShort(sched.end_time)}) -{" "}
                    {sched.teacher_name}
                  </option>
                ))}
              </select>
              {matchingSchedules.length === 0 ? (
                <p className="mt-1 text-[11px] text-amber-600">
                  Tidak ada jadwal di hari {subWeekday ? DAY_NAMES_ID[subWeekday] : "ini"}.
                </p>
              ) : null}
            </div>

            {selectedSchedule ? (
              <div className="rounded-xl border border-blue-100 bg-blue-50/70 px-3 py-2 text-xs text-blue-900">
                Guru asli:{" "}
                <span className="font-semibold">{selectedSchedule.teacher_name}</span>
              </div>
            ) : null}

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Guru Pengganti (Inval)
              </label>
              <select
                value={subTeacherId}
                onChange={(e) => setSubTeacherId(e.target.value)}
                className="w-full rounded-xl border border-slate-200 bg-white px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
                required
              >
                <option value="">-- Pilih Guru Pengganti --</option>
                {eligibleSubTeachers.map((teacher) => (
                  <option key={teacher.id} value={teacher.id}>
                    {teacher.name} ({teacher.nip ?? teacher.email})
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Catatan (opsional)
              </label>
              <input
                type="text"
                value={subNote}
                onChange={(e) => setSubNote(e.target.value)}
                placeholder="Misal: Guru asli dinas luar"
                className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
              />
            </div>

            <button
              type="submit"
              disabled={savingSub}
              className="inline-flex w-full items-center justify-center gap-2 rounded-xl bg-[#1D4ED8] px-4 py-2.5 text-sm font-semibold text-white hover:bg-blue-700 disabled:opacity-50"
            >
              <ShieldAlert className="h-4 w-4" />
              {savingSub ? "Menyimpan..." : "Tugaskan Guru Pengganti"}
            </button>
          </form>

          <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs lg:col-span-2">
            <div className="border-b border-slate-200 px-6 py-4">
              <h3 className="text-sm font-bold text-slate-900">
                Riwayat & Jadwal Guru Pengganti (Inval)
              </h3>
            </div>
            {substitutions.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-500">
                Belum ada penugasan guru pengganti harian.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-50 text-xs font-semibold uppercase text-slate-500">
                    <tr>
                      <th className="px-5 py-3">Tanggal & Jam</th>
                      <th className="px-5 py-3">Kelas & Mapel</th>
                      <th className="px-5 py-3">Guru Asli → Pengganti</th>
                      <th className="px-5 py-3 text-right">Aksi</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {substitutions.map((sub) => (
                      <tr key={sub.id} className="hover:bg-slate-50/70">
                        <td className="whitespace-nowrap px-5 py-3.5">
                          <p className="font-semibold text-slate-900">
                            {formatWibDate(sub.sub_date)}
                          </p>
                          <p className="text-xs text-slate-500">
                            {formatTimeShort(sub.start_time)}–{formatTimeShort(sub.end_time)}
                          </p>
                        </td>
                        <td className="px-5 py-3.5">
                          <p className="font-semibold text-slate-900">{sub.class_name}</p>
                          <p className="text-xs text-slate-500">{sub.subject_name}</p>
                        </td>
                        <td className="px-5 py-3.5">
                          <p className="text-xs text-slate-500 line-through">
                            {sub.original_teacher_name}
                          </p>
                          <div className="mt-0.5 flex items-center gap-1.5">
                            <StatusBadge tone="primary">
                              {sub.substitute_teacher_name}
                            </StatusBadge>
                          </div>
                          {sub.note ? (
                            <p className="mt-1 text-xs text-slate-500">{sub.note}</p>
                          ) : null}
                        </td>
                        <td className="px-5 py-3.5 text-right">
                          <button
                            type="button"
                            onClick={() => handleDeleteSubstitution(sub)}
                            className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-2.5 py-1 text-xs font-semibold text-red-700 hover:bg-red-100"
                          >
                            <Trash2 className="h-3.5 w-3.5" />
                            Batalkan
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </div>
      ) : null}
    </div>
  );
}
