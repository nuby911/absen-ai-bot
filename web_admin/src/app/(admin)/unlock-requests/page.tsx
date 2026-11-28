"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import {
  AlertCircle,
  CheckCircle2,
  FileClock,
  KeyRound,
  RefreshCw,
  Search,
  ShieldCheck,
  XCircle,
} from "lucide-react";
import { AdminPageHeader } from "@/components/AdminShell";
import { Modal } from "@/components/Modal";
import { StatusBadge, type BadgeTone } from "@/components/StatusBadge";
import {
  ApiError,
  getAdminAuditLogs,
  getAdminUnlockRequests,
  getSchoolRules,
  reviewAdminUnlockRequest,
  type SessionAuditLogItem,
  type SessionUnlockRequestItem,
} from "@/lib/api";
import { formatWibDate, formatWibDateTime } from "@/lib/format";

type TabKey = "requests" | "audit";
type StatusFilter = "all" | "pending" | "approved" | "rejected";

function statusTone(status: string): BadgeTone {
  if (status === "approved") return "success";
  if (status === "rejected") return "danger";
  return "warning";
}

function statusLabel(status: string): string {
  if (status === "approved") return "Disetujui";
  if (status === "rejected") return "Ditolak";
  return "Menunggu";
}

function actionLabel(action: string): { label: string; tone: BadgeTone } {
  switch (action) {
    case "unlock_requested":
      return { label: "Minta Buka Kunci", tone: "warning" };
    case "unlock_approved":
      return { label: "Buka Kunci Disetujui", tone: "success" };
    case "unlock_rejected":
      return { label: "Buka Kunci Ditolak", tone: "danger" };
    case "unlocked_manual_edit":
      return { label: "Edit Presensi (Unlocked)", tone: "primary" };
    case "auto_closed":
      return { label: "Tutup Otomatis", tone: "neutral" };
    default:
      return { label: action, tone: "neutral" };
  }
}

export default function UnlockRequestsPage() {
  const [activeTab, setActiveTab] = useState<TabKey>("requests");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [requests, setRequests] = useState<SessionUnlockRequestItem[]>([]);
  const [auditLogs, setAuditLogs] = useState<SessionAuditLogItem[]>([]);
  const [defaultUnlockMinutes, setDefaultUnlockMinutes] = useState(120);
  const [searchQuery, setSearchQuery] = useState("");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  // Review modal state
  const [reviewTarget, setReviewTarget] = useState<{
    item: SessionUnlockRequestItem;
    decision: "approved" | "rejected";
  } | null>(null);
  const [unlockMinutes, setUnlockMinutes] = useState("120");
  const [adminNote, setAdminNote] = useState("");
  const [submittingReview, setSubmittingReview] = useState(false);

  const fetchAll = useCallback(async () => {
    const [reqRes, logsRes, rulesRes] = await Promise.all([
      getAdminUnlockRequests(),
      getAdminAuditLogs({ limit: 150 }),
      getSchoolRules(),
    ]);
    return { reqRes, logsRes, rulesRes };
  }, []);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const { reqRes, logsRes, rulesRes } = await fetchAll();
      setRequests(reqRes);
      setAuditLogs(logsRes);
      setDefaultUnlockMinutes(rulesRes.unlock_window_minutes);
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Gagal memuat permintaan buka kunci dan audit log."
      );
    } finally {
      setLoading(false);
    }
  }, [fetchAll]);

  useEffect(() => {
    let cancelled = false;
    async function init() {
      try {
        const { reqRes, logsRes, rulesRes } = await fetchAll();
        if (cancelled) return;
        setRequests(reqRes);
        setAuditLogs(logsRes);
        setDefaultUnlockMinutes(rulesRes.unlock_window_minutes);
        setError(null);
      } catch (err) {
        if (cancelled) return;
        setError(
          err instanceof ApiError
            ? err.message
            : "Gagal memuat permintaan buka kunci dan audit log."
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
  }, [fetchAll]);

  const filteredRequests = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return requests.filter((req) => {
      if (statusFilter !== "all" && req.status !== statusFilter) return false;
      if (!q) return true;
      return (
        req.teacher_name.toLowerCase().includes(q) ||
        (req.class_name ?? "").toLowerCase().includes(q) ||
        (req.subject_name ?? "").toLowerCase().includes(q) ||
        req.reason.toLowerCase().includes(q)
      );
    });
  }, [requests, searchQuery, statusFilter]);

  const filteredLogs = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return auditLogs;
    return auditLogs.filter(
      (log) =>
        log.actor_name.toLowerCase().includes(q) ||
        log.action.toLowerCase().includes(q) ||
        (log.class_name ?? "").toLowerCase().includes(q) ||
        (log.subject_name ?? "").toLowerCase().includes(q) ||
        (log.target_student_name ?? "").toLowerCase().includes(q) ||
        (log.reason ?? "").toLowerCase().includes(q)
    );
  }, [auditLogs, searchQuery]);

  const pendingCount = useMemo(
    () => requests.filter((r) => r.status === "pending").length,
    [requests]
  );

  function openReviewModal(
    item: SessionUnlockRequestItem,
    decision: "approved" | "rejected"
  ) {
    setReviewTarget({ item, decision });
    setUnlockMinutes(String(defaultUnlockMinutes));
    setAdminNote("");
  }

  async function handleSubmitReview(e: FormEvent) {
    e.preventDefault();
    if (!reviewTarget) return;
    setError(null);
    setSuccessMsg(null);

    let mins: number | undefined;
    if (reviewTarget.decision === "approved") {
      const parsed = Number.parseInt(unlockMinutes, 10);
      if (!Number.isFinite(parsed) || parsed < 15 || parsed > 1440) {
        setError("Durasi buka kunci harus antara 15 hingga 1440 menit.");
        return;
      }
      mins = parsed;
    }

    setSubmittingReview(true);
    try {
      const updated = await reviewAdminUnlockRequest(reviewTarget.item.id, {
        decision: reviewTarget.decision,
        admin_note: adminNote.trim() || null,
        unlock_minutes: mins,
      });
      setRequests((prev) =>
        prev.map((item) => (item.id === updated.id ? updated : item))
      );
      const freshLogs = await getAdminAuditLogs({ limit: 150 });
      setAuditLogs(freshLogs);
      setReviewTarget(null);
      setSuccessMsg(
        reviewTarget.decision === "approved"
          ? `Permintaan ${updated.teacher_name} disetujui (${mins} menit).`
          : `Permintaan ${updated.teacher_name} ditolak.`
      );
    } catch (err) {
      setError(
        err instanceof ApiError
          ? err.message
          : "Gagal memproses permintaan buka kunci."
      );
    } finally {
      setSubmittingReview(false);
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
        title="Buka Kunci Sesi & Audit Log"
        subtitle="Persetujuan izin edit sesi tertutup dan catatan jejak perubahan presensi oleh guru & admin"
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

      <div className="flex flex-wrap items-center justify-between gap-4">
        <div className="flex gap-2 rounded-2xl border border-slate-200 bg-white p-1.5 shadow-xs">
          <button
            type="button"
            onClick={() => setActiveTab("requests")}
            className={`inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors ${
              activeTab === "requests"
                ? "bg-[#1D4ED8] text-white shadow-xs"
                : "text-slate-600 hover:bg-slate-100"
            }`}
          >
            <KeyRound className="h-4 w-4" />
            Permintaan Buka Kunci
            {pendingCount > 0 ? (
              <span className="rounded-full bg-amber-400 px-2 py-0.5 text-[11px] font-bold text-slate-900">
                {pendingCount}
              </span>
            ) : null}
          </button>
          <button
            type="button"
            onClick={() => setActiveTab("audit")}
            className={`inline-flex items-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-colors ${
              activeTab === "audit"
                ? "bg-[#1D4ED8] text-white shadow-xs"
                : "text-slate-600 hover:bg-slate-100"
            }`}
          >
            <FileClock className="h-4 w-4" />
            Audit Log ({auditLogs.length})
          </button>
        </div>

        <div className="relative w-full sm:w-72">
          <Search className="pointer-events-none absolute top-2.5 left-3 h-4 w-4 text-slate-400" />
          <input
            type="text"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Cari guru, kelas, mapel, alasan..."
            className="w-full rounded-xl border border-slate-200 bg-white py-2 pr-3 pl-9 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
          />
        </div>
      </div>

      {activeTab === "requests" ? (
        <div className="space-y-4">
          <div className="flex flex-wrap gap-2">
            {(
              [
                { key: "all", label: "Semua" },
                { key: "pending", label: "Menunggu" },
                { key: "approved", label: "Disetujui" },
                { key: "rejected", label: "Ditolak" },
              ] as const
            ).map((opt) => (
              <button
                key={opt.key}
                type="button"
                onClick={() => setStatusFilter(opt.key)}
                className={`rounded-xl border px-3 py-1.5 text-xs font-semibold transition-colors ${
                  statusFilter === opt.key
                    ? "border-blue-600 bg-blue-50 text-blue-700"
                    : "border-slate-200 bg-white text-slate-600 hover:bg-slate-50"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>

          <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs">
            {loading ? (
              <div className="p-8 text-center text-sm text-slate-500">
                Memuat permintaan buka kunci...
              </div>
            ) : filteredRequests.length === 0 ? (
              <div className="p-8 text-center text-sm text-slate-500">
                Tidak ada permintaan buka kunci sesi.
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-sm">
                  <thead className="bg-slate-50 text-xs font-semibold uppercase text-slate-500">
                    <tr>
                      <th className="px-5 py-3">Guru & Waktu Ajuan</th>
                      <th className="px-5 py-3">Kelas, Mapel & Tanggal</th>
                      <th className="px-5 py-3">Alasan Guru</th>
                      <th className="px-5 py-3">Status</th>
                      <th className="px-5 py-3 text-right">Aksi</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {filteredRequests.map((req) => (
                      <tr key={req.id} className="hover:bg-slate-50/70">
                        <td className="px-5 py-4">
                          <p className="font-semibold text-slate-900">
                            {req.teacher_name}
                          </p>
                          <p className="text-xs text-slate-500">
                            {formatWibDateTime(req.created_at)}
                          </p>
                        </td>
                        <td className="px-5 py-4">
                          <p className="font-semibold text-slate-900">
                            {req.class_name ?? "Gerbang"} •{" "}
                            {req.subject_name ?? "Presensi"}
                          </p>
                          <p className="text-xs text-slate-500">
                            Sesi tanggal {formatWibDate(req.session_date)}
                          </p>
                        </td>
                        <td className="max-w-xs px-5 py-4 text-xs text-slate-700">
                          <p>{req.reason}</p>
                          {req.admin_note ? (
                            <p className="mt-1 text-slate-500">
                              Catatan Admin: {req.admin_note}
                            </p>
                          ) : null}
                        </td>
                        <td className="px-5 py-4">
                          <StatusBadge tone={statusTone(req.status)}>
                            {statusLabel(req.status)}
                          </StatusBadge>
                          {req.unlock_expires_at ? (
                            <p className="mt-1 text-[11px] text-slate-500">
                              Aktif s/d {formatWibDateTime(req.unlock_expires_at)}
                            </p>
                          ) : null}
                        </td>
                        <td className="px-5 py-4 text-right">
                          {req.status === "pending" ? (
                            <div className="inline-flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => openReviewModal(req, "approved")}
                                className="inline-flex items-center gap-1 rounded-lg bg-emerald-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-emerald-700"
                              >
                                <ShieldCheck className="h-3.5 w-3.5" />
                                Setujui
                              </button>
                              <button
                                type="button"
                                onClick={() => openReviewModal(req, "rejected")}
                                className="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-red-50 px-3 py-1.5 text-xs font-semibold text-red-700 hover:bg-red-100"
                              >
                                <XCircle className="h-3.5 w-3.5" />
                                Tolak
                              </button>
                            </div>
                          ) : (
                            <span className="text-xs text-slate-400">
                              {req.reviewed_by_name ?? "Admin"}
                            </span>
                          )}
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

      {activeTab === "audit" ? (
        <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs">
          {loading ? (
            <div className="p-8 text-center text-sm text-slate-500">
              Memuat audit log perubahan sesi...
            </div>
          ) : filteredLogs.length === 0 ? (
            <div className="p-8 text-center text-sm text-slate-500">
              Belum ada aktivitas audit log yang sesuai.
            </div>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-left text-sm">
                <thead className="bg-slate-50 text-xs font-semibold uppercase text-slate-500">
                  <tr>
                    <th className="px-5 py-3">Waktu (WIB)</th>
                    <th className="px-5 py-3">Aktor</th>
                    <th className="px-5 py-3">Aksi</th>
                    <th className="px-5 py-3">Sesi & Siswa</th>
                    <th className="px-5 py-3">Perubahan & Alasan</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {filteredLogs.map((log) => {
                    const meta = actionLabel(log.action);
                    return (
                      <tr key={log.id} className="hover:bg-slate-50/70">
                        <td className="whitespace-nowrap px-5 py-3.5 text-xs text-slate-600">
                          {formatWibDateTime(log.created_at)}
                        </td>
                        <td className="px-5 py-3.5">
                          <p className="font-semibold text-slate-900">{log.actor_name}</p>
                          <p className="text-[11px] uppercase text-slate-400">
                            {log.actor_role}
                          </p>
                        </td>
                        <td className="px-5 py-3.5">
                          <StatusBadge tone={meta.tone}>{meta.label}</StatusBadge>
                        </td>
                        <td className="px-5 py-3.5 text-xs">
                          <p className="font-semibold text-slate-900">
                            {log.class_name ?? "Gerbang"} •{" "}
                            {log.subject_name ?? "Presensi"}
                          </p>
                          {log.target_student_name ? (
                            <p className="text-slate-500">
                              Siswa: {log.target_student_name}
                            </p>
                          ) : null}
                        </td>
                        <td className="max-w-sm px-5 py-3.5 text-xs text-slate-700">
                          {log.before_status || log.after_status ? (
                            <p className="font-medium text-slate-900">
                              {log.before_status ?? "-"} → {log.after_status ?? "-"}
                            </p>
                          ) : null}
                          {log.reason ? (
                            <p className="text-slate-600">{log.reason}</p>
                          ) : null}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      ) : null}

      <Modal
        open={Boolean(reviewTarget)}
        onClose={() => setReviewTarget(null)}
        preventClose={submittingReview}
        title={
          reviewTarget?.decision === "approved"
            ? "Setujui Buka Kunci Sesi"
            : "Tolak Permintaan Buka Kunci"
        }
        subtitle={
          reviewTarget
            ? `${reviewTarget.item.teacher_name} • ${
                reviewTarget.item.class_name ?? "-"
              } (${reviewTarget.item.subject_name ?? "-"})`
            : undefined
        }
      >
        <form onSubmit={handleSubmitReview} className="space-y-4">
          {reviewTarget ? (
            <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
              <span className="font-semibold">Alasan guru:</span>{" "}
              {reviewTarget.item.reason}
            </div>
          ) : null}

          {reviewTarget?.decision === "approved" ? (
            <div>
              <label className="mb-1.5 block text-xs font-semibold text-slate-700">
                Durasi Buka Kunci (menit)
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
          ) : null}

          <div>
            <label className="mb-1.5 block text-xs font-semibold text-slate-700">
              Catatan Admin (opsional)
            </label>
            <textarea
              rows={2}
              value={adminNote}
              onChange={(e) => setAdminNote(e.target.value)}
              placeholder="Catatan untuk guru dan audit log..."
              className="w-full rounded-xl border border-slate-200 px-3 py-2 text-sm text-slate-900 focus:border-blue-500 focus:outline-none"
            />
          </div>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => setReviewTarget(null)}
              disabled={submittingReview}
              className="rounded-xl border border-slate-200 px-4 py-2 text-sm font-semibold text-slate-700 hover:bg-slate-50"
            >
              Batal
            </button>
            <button
              type="submit"
              disabled={submittingReview}
              className={`rounded-xl px-4 py-2 text-sm font-semibold text-white disabled:opacity-50 ${
                reviewTarget?.decision === "approved"
                  ? "bg-emerald-600 hover:bg-emerald-700"
                  : "bg-red-600 hover:bg-red-700"
              }`}
            >
              {submittingReview
                ? "Menyimpan..."
                : reviewTarget?.decision === "approved"
                  ? "Ya, Setujui & Buka"
                  : "Ya, Tolak"}
            </button>
          </div>
        </form>
      </Modal>
    </div>
  );
}
