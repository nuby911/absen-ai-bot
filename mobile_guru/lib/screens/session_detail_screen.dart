import 'package:flutter/material.dart';

import '../core/api_client.dart';
import '../core/formatters.dart';
import '../core/theme.dart';
import '../models/models.dart';
import '../widgets/kiosk_pin_setup_dialog.dart';
import '../widgets/kiosk_pin_sheet.dart';
import '../widgets/manual_attendance_dialog.dart';
import 'home_screen.dart';
import 'kiosk_scanner_screen.dart';

/// Layar 03 Figma: Detail Sesi Presensi, CTA Mode Kiosk, Daftar Siswa & Aksi Guru.
class SessionDetailScreen extends StatefulWidget {
  const SessionDetailScreen({
    super.key,
    required this.apiClient,
    required this.sessionId,
    this.kioskScannerBuilder,
    this.pinPromptBuilder,
  });

  final ApiClient apiClient;
  final String sessionId;
  final KioskScannerBuilder? kioskScannerBuilder;
  final ManualPinPromptBuilder? pinPromptBuilder;

  @override
  State<SessionDetailScreen> createState() => _SessionDetailScreenState();
}

class _SessionDetailScreenState extends State<SessionDetailScreen> {
  SessionDetail? _detail;
  List<LeaveRequestItem> _pendingLeaves = const [];
  bool _isLoading = true;
  bool _isMutating = false;
  String? _errorMessage;
  String _statusFilter = 'all';
  String _searchQuery = '';
  final Set<String> _resendingIds = {};
  final Set<String> _savingStudentIds = {};

  @override
  void initState() {
    super.initState();
    _loadSessionDetail();
  }

  Future<void> _loadSessionDetail() async {
    setState(() {
      _isLoading = true;
      _errorMessage = null;
    });

    try {
      final detail = await widget.apiClient.getSessionDetail(widget.sessionId);
      List<LeaveRequestItem> scopedLeaves = const [];
      if (detail.classId != null) {
        try {
          scopedLeaves = await widget.apiClient.getLeaveRequests(
            status: 'pending',
            sessionId: widget.sessionId,
          );
        } catch (_) {
          scopedLeaves = const [];
        }
      }
      if (!mounted) return;
      final stillHasWaFailed =
          detail.students.any((student) => student.waStatus == 'failed');
      setState(() {
        _detail = detail;
        _pendingLeaves = scopedLeaves;
        if (_statusFilter == 'wa_failed' && !stillHasWaFailed) {
          _statusFilter = 'all';
        }
        _isLoading = false;
      });
    } on ApiException catch (exc) {
      if (!mounted) return;
      setState(() {
        _errorMessage = exc.message;
        _isLoading = false;
      });
    } catch (exc) {
      if (!mounted) return;
      setState(() {
        _errorMessage = 'Gagal memuat detail sesi: $exc';
        _isLoading = false;
      });
    }
  }

  Future<void> _launchKioskMode() async {
    final detail = _detail;
    if (detail == null) return;

    if (!detail.isOpen) {
      _showSnackBar(
        'Sesi sudah ditutup. Buka sesi baru untuk memindai wajah.',
        isError: true,
      );
      return;
    }

    final hasPin = await KioskPinSetupDialog.ensureKioskPin(
      context,
      widget.apiClient,
    );
    if (!hasPin || !mounted) return;

    await Navigator.of(context).push<void>(
      MaterialPageRoute(
        builder: (ctx) => widget.kioskScannerBuilder != null
            ? widget.kioskScannerBuilder!(ctx, detail, _loadSessionDetail)
            : KioskScannerScreen(
                apiClient: widget.apiClient,
                session: detail,
                onAttendanceRecorded: _loadSessionDetail,
              ),
      ),
    );
    if (mounted) {
      await _loadSessionDetail();
    }
  }

  Future<String?> _defaultPinPrompt(
    BuildContext context, {
    required String title,
    required String subtitle,
    required String confirmLabel,
  }) {
    return KioskPinSheet.show(
      context,
      title: title,
      subtitle: subtitle,
      confirmLabel: confirmLabel,
      cancelLabel: 'Batal',
      onVerify: widget.apiClient.verifyKioskPin,
    );
  }

  Future<void> _openManualAttendanceModal({
    StudentAttendanceItem? presetStudent,
  }) async {
    final detail = _detail;
    if (detail == null || _isMutating) return;

    final requiresPin = detail.sessionType != 'subject';
    if (requiresPin) {
      final hasPin = await KioskPinSetupDialog.ensureKioskPin(
        context,
        widget.apiClient,
      );
      if (!hasPin || !mounted) return;
    }

    List<StudentAttendanceItem> candidates = detail.students;
    if (detail.classId == null) {
      setState(() => _isMutating = true);
      try {
        candidates = await loadManualAttendanceCandidates(
          widget.apiClient,
          detail,
        );
      } on ApiException catch (exc) {
        if (!mounted) return;
        _showSnackBar(exc.message, isError: true);
        return;
      } catch (exc) {
        if (!mounted) return;
        _showSnackBar('Gagal memuat daftar siswa aktif: $exc', isError: true);
        return;
      } finally {
        if (mounted) {
          setState(() => _isMutating = false);
        }
      }
    }

    if (!mounted) return;
    if (candidates.isEmpty) {
      _showSnackBar(
        'Belum ada daftar siswa di sesi ini untuk input manual.',
        isError: true,
      );
      return;
    }

    final selection = await showDialog<ManualAttendanceSelection>(
      context: context,
      builder: (dialogContext) => ManualAttendanceDialog(
        students: candidates,
        presetStudent: presetStudent,
        isGeneralGate: detail.classId == null,
        isSubjectSession: detail.sessionType == 'subject',
      ),
    );

    if (selection == null || !mounted) return;

    String? pin;
    if (requiresPin) {
      final pinPrompt = widget.pinPromptBuilder ?? _defaultPinPrompt;
      pin = await pinPrompt(
        context,
        title: 'Konfirmasi Absen Manual',
        subtitle:
            'Masukkan PIN Guru untuk mencatat status "${AppFormatters.attendanceStatusLabel(selection.status)}" bagi ${selection.studentName}.',
        confirmLabel: 'Konfirmasi Absen Manual',
      );
      if (pin == null || pin.isEmpty || !mounted) return;
    }

    setState(() => _isMutating = true);
    try {
      final result = await widget.apiClient.submitManualAttendance(
        sessionId: detail.id,
        studentId: selection.studentId,
        status: selection.status,
        kioskPin: pin,
        notifyWa: selection.notifyWa,
      );
      if (!mounted) return;
      if (selection.status != 'present') {
        _showSnackBar(result.message);
      }
      await _loadSessionDetail();
    } on ApiException catch (exc) {
      if (!mounted) return;
      _showSnackBar(exc.message, isError: true);
    } catch (exc) {
      if (!mounted) return;
      _showSnackBar('Gagal menyimpan presensi manual: $exc', isError: true);
    } finally {
      if (mounted) {
        setState(() => _isMutating = false);
      }
    }
  }

  SessionSummaryCounters _computeSummary(List<StudentAttendanceItem> students) {
    var present = 0;
    var late = 0;
    var permit = 0;
    var sick = 0;
    var absent = 0;
    var unrecorded = 0;
    for (final s in students) {
      switch (s.status) {
        case 'present':
          present++;
        case 'late':
          late++;
        case 'permit':
          permit++;
        case 'sick':
          sick++;
        case 'absent':
          absent++;
        default:
          unrecorded++;
      }
    }
    return SessionSummaryCounters(
      totalStudents: students.length,
      presentCount: present,
      lateCount: late,
      permitCount: permit,
      sickCount: sick,
      absentCount: absent,
      unrecordedCount: unrecorded,
      recordedCount: students.length - unrecorded,
    );
  }

  void _replaceStudentInDetail(StudentAttendanceItem updated) {
    final current = _detail;
    if (current == null) return;
    final nextStudents = current.students
        .map((s) => s.studentId == updated.studentId ? updated : s)
        .toList();
    _detail = current.copyWith(
      students: nextStudents,
      summary: _computeSummary(nextStudents),
    );
  }

  Future<void> _submitQuickSubjectAttendance(
    StudentAttendanceItem student,
    String status,
  ) async {
    final detail = _detail;
    if (detail == null || !detail.isOpen) return;
    if (_savingStudentIds.contains(student.studentId)) return;

    final previousItem = student;
    final optimisticItem = student.copyWith(
      status: status,
      verificationMethod: 'manual_teacher',
      waStatus: status == 'present' ? 'skipped' : student.waStatus,
    );

    setState(() {
      _savingStudentIds.add(student.studentId);
      _replaceStudentInDetail(optimisticItem);
    });

    try {
      final result = await widget.apiClient.submitManualAttendance(
        sessionId: detail.id,
        studentId: student.studentId,
        status: status,
        kioskPin: null,
        notifyWa: status != 'present',
      );
      if (!mounted) return;
      setState(() {
        _replaceStudentInDetail(
          optimisticItem.copyWith(
            attendanceId: result.attendanceId,
            status: result.status,
            waStatus: result.waStatus,
          ),
        );
      });
      // Poin 14: Tidak menampilkan SnackBar notifikasi untuk presensi Hadir
      // (cukup tanda centang bersih pada siswa). Status non-hadir juga senyap
      // agar guru cepat mengabsen; hanya galat yang memunculkan SnackBar.
    } on ApiException catch (exc) {
      if (!mounted) return;
      setState(() => _replaceStudentInDetail(previousItem));
      _showSnackBar(exc.message, isError: true);
    } catch (exc) {
      if (!mounted) return;
      setState(() => _replaceStudentInDetail(previousItem));
      _showSnackBar('Gagal menyimpan presensi: $exc', isError: true);
    } finally {
      if (mounted) {
        setState(() => _savingStudentIds.remove(student.studentId));
      }
    }
  }

  Future<void> _handleVerifyLeave(
    LeaveRequestItem leave,
    String decision,
  ) async {
    if (_isMutating) return;
    final isApprove = decision == 'approved';

    final resultDialog = await showDialog<({bool confirmed, String note})>(
      context: context,
      builder: (dialogContext) => _ReasonPromptDialog(
        title: isApprove ? 'Setujui Izin / Sakit' : 'Tolak Izin / Sakit',
        headerText:
            '${leave.studentName} (${leave.className}) — ${leave.requestType == 'sick' ? 'Sakit' : 'Izin'}',
        subtitleText: leave.reason,
        fieldLabel: 'Catatan Guru (opsional)',
        fieldHint: 'Misal: Surat dokter sudah diterima',
        confirmLabel: isApprove ? 'Setujui & Sinkronkan' : 'Tolak',
        confirmColor: isApprove ? AppColors.success : AppColors.danger,
        requireMinLength: false,
      ),
    );

    if (resultDialog == null || !resultDialog.confirmed || !mounted) return;

    setState(() => _isMutating = true);
    try {
      final result = await widget.apiClient.verifyLeaveRequest(
        leaveId: leave.id,
        decision: decision,
        note: resultDialog.note.isEmpty ? null : resultDialog.note,
      );
      if (!mounted) return;
      _showSnackBar(result.message);
      await _loadSessionDetail();
    } on ApiException catch (exc) {
      if (!mounted) return;
      _showSnackBar(exc.message, isError: true);
    } catch (exc) {
      if (!mounted) return;
      _showSnackBar('Gagal memverifikasi izin: $exc', isError: true);
    } finally {
      if (mounted) {
        setState(() => _isMutating = false);
      }
    }
  }

  Future<void> _openUnlockRequestDialog(SessionDetail detail) async {
    final resultDialog = await showDialog<({bool confirmed, String note})>(
      context: context,
      builder: (dialogContext) => _ReasonPromptDialog(
        title: 'Ajukan Buka Kunci Sesi',
        subtitleText:
            'Sesi "${detail.displayTitle}" sudah tertutup. Kirim permintaan izin edit/presensi ke Admin.',
        fieldLabel: 'Alasan buka kunci',
        fieldHint: 'Contoh: Gangguan sinyal di kelas saat jam mulai',
        confirmLabel: 'Kirim Permintaan',
        requireMinLength: true,
      ),
    );

    if (resultDialog == null || !resultDialog.confirmed || !mounted) return;

    setState(() => _isMutating = true);
    try {
      await widget.apiClient.submitUnlockRequest(
        sessionId: detail.id,
        reason: resultDialog.note,
      );
      if (!mounted) return;
      _showSnackBar('Permintaan buka kunci berhasil dikirim ke Admin.');
    } on ApiException catch (exc) {
      if (!mounted) return;
      _showSnackBar(exc.message, isError: true);
    } catch (exc) {
      if (!mounted) return;
      _showSnackBar('Gagal mengirim permintaan buka kunci: $exc', isError: true);
    } finally {
      if (mounted) {
        setState(() => _isMutating = false);
      }
    }
  }

  Future<void> _confirmCloseSession() async {
    final detail = _detail;
    if (detail == null || !detail.isOpen) return;

    final unrecorded = detail.summary.unrecordedCount;
    final isGeneralGate = detail.classId == null;
    final isGateOut = detail.sessionType == 'gate_out';

    final dialogTitle = isGeneralGate ? 'Tutup Sesi Gerbang?' : 'Tutup Sesi Kelas?';
    final String dialogContent;
    if (isGateOut) {
      dialogContent =
          'Menutup sesi Gerbang Pulang akan menghentikan pemindaian wajah. Siswa yang tidak memindai pulang tidak akan ditandai ALFA.';
    } else if (isGeneralGate) {
      dialogContent = unrecorded > 0
          ? 'Masih ada $unrecorded siswa aktif di seluruh sekolah yang belum tercatat. Menutup sesi Gerbang Umum akan otomatis menandai mereka sebagai ALFA (kecuali yang memiliki izin disetujui) dan menghentikan pemindaian wajah.'
          : 'Semua siswa aktif telah tercatat. Menutup sesi akan mengunci presensi Gerbang Umum ini.';
    } else {
      dialogContent = unrecorded > 0
          ? 'Masih ada $unrecorded siswa yang belum tercatat. Menutup sesi akan otomatis menandai mereka sebagai ALFA dan menghentikan pemindaian wajah.'
          : 'Semua siswa telah tercatat. Menutup sesi akan mengunci presensi kelas ini.';
    }

    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) {
        return AlertDialog(
          title: Text(dialogTitle),
          content: Text(dialogContent),
          actions: [
            TextButton(
              onPressed: () => Navigator.of(dialogContext).pop(false),
              child: const Text('Batal'),
            ),
            ElevatedButton(
              style: ElevatedButton.styleFrom(backgroundColor: AppColors.danger),
              onPressed: () => Navigator.of(dialogContext).pop(true),
              child: const Text('Ya, Tutup Sesi'),
            ),
          ],
        );
      },
    );

    if (confirmed != true || !mounted) return;

    setState(() => _isMutating = true);
    try {
      final updated = await widget.apiClient.closeSession(detail.id);
      if (!mounted) return;
      setState(() => _detail = updated);
      _showSnackBar('Sesi presensi berhasil ditutup.');
    } on ApiException catch (exc) {
      if (!mounted) return;
      _showSnackBar(exc.message, isError: true);
    } catch (exc) {
      if (!mounted) return;
      _showSnackBar('Gagal menutup sesi presensi: $exc', isError: true);
    } finally {
      if (mounted) {
        setState(() => _isMutating = false);
      }
    }
  }

  Future<void> _resendWa(StudentAttendanceItem item) async {
    final attendanceId = item.attendanceId;
    if (attendanceId == null || _resendingIds.contains(attendanceId)) return;

    setState(() => _resendingIds.add(attendanceId));
    try {
      final res = await widget.apiClient.resendWa(attendanceId);
      if (!mounted) return;
      _showSnackBar(res.message, isError: !res.waSent);
      await _loadSessionDetail();
    } on ApiException catch (exc) {
      if (!mounted) return;
      _showSnackBar(exc.message, isError: true);
    } catch (exc) {
      if (!mounted) return;
      _showSnackBar('Gagal mengirim ulang WA: $exc', isError: true);
    } finally {
      if (mounted) {
        setState(() => _resendingIds.remove(attendanceId));
      }
    }
  }

  void _showSnackBar(String message, {bool isError = false}) {
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(message),
        backgroundColor: isError ? AppColors.danger : AppColors.success,
      ),
    );
  }

  List<StudentAttendanceItem> _filteredStudents(SessionDetail detail) {
    final query = _searchQuery.trim().toLowerCase();
    final filtered = detail.students.where((student) {
      if (_statusFilter == 'permit_sick') {
        if (student.status != 'permit' && student.status != 'sick') return false;
      } else if (_statusFilter == 'wa_failed') {
        if (student.waStatus != 'failed') return false;
      } else if (_statusFilter != 'all' && student.status != _statusFilter) {
        return false;
      }

      if (query.isEmpty) return true;
      return student.studentName.toLowerCase().contains(query) ||
          student.nis.toLowerCase().contains(query) ||
          student.className.toLowerCase().contains(query);
    }).toList();
    filtered.sort((a, b) {
      final cmp = a.studentName.toLowerCase().compareTo(
            b.studentName.toLowerCase(),
          );
      if (cmp != 0) return cmp;
      return a.nis.compareTo(b.nis);
    });
    return filtered;
  }

  @override
  Widget build(BuildContext context) {
    final detail = _detail;

    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        title: Text(detail?.displayTitle ?? 'Detail Sesi Presensi'),
        actions: [
          IconButton(
            tooltip: 'Muat Ulang',
            onPressed: _isLoading ? null : _loadSessionDetail,
            icon: const Icon(Icons.refresh_rounded),
          ),
        ],
      ),
      body: _isLoading && detail == null
          ? const Center(child: CircularProgressIndicator())
          : detail == null
              ? _buildErrorState()
              : RefreshIndicator(
                  onRefresh: _loadSessionDetail,
                  child: ListView(
                    padding: const EdgeInsets.fromLTRB(16, 16, 16, 24),
                    children: [
                      _buildSessionHeaderCard(detail),
                      const SizedBox(height: 14),
                      if (detail.sessionType != 'subject')
                        _buildKioskCtaButton(detail)
                      else
                        _buildSubjectModeBanner(detail),
                      if (_pendingLeaves.isNotEmpty) ...[
                        const SizedBox(height: 14),
                        _buildScopedLeavesSection(),
                      ],
                      const SizedBox(height: 14),
                      _buildSummaryStrip(detail.summary),
                      const SizedBox(height: 14),
                      _buildSearchAndFilterBar(detail),
                      const SizedBox(height: 12),
                      ..._buildStudentList(detail),
                    ],
                  ),
                ),
      bottomNavigationBar: detail == null
          ? null
          : SafeArea(
              child: Container(
                padding: const EdgeInsets.fromLTRB(16, 10, 16, 12),
                decoration: const BoxDecoration(
                  color: AppColors.card,
                  border: Border(top: BorderSide(color: AppColors.border)),
                ),
                child: detail.isOpen
                    ? Row(
                        children: [
                          Expanded(
                            child: OutlinedButton.icon(
                              onPressed: _isMutating
                                  ? null
                                  : () => _openManualAttendanceModal(),
                              icon: const Icon(Icons.edit_note_rounded, size: 20),
                              label: Text(
                                detail.sessionType == 'subject'
                                    ? 'Input Manual'
                                    : 'Input Manual (PIN)',
                              ),
                            ),
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: ElevatedButton.icon(
                              style: ElevatedButton.styleFrom(
                                backgroundColor: AppColors.danger,
                              ),
                              onPressed:
                                  _isMutating ? null : _confirmCloseSession,
                              icon: const Icon(
                                Icons.lock_clock_outlined,
                                size: 18,
                              ),
                              label: Text(
                                detail.classId == null
                                    ? 'Tutup Sesi Gerbang'
                                    : 'Tutup Sesi Kelas',
                              ),
                            ),
                          ),
                        ],
                      )
                    : SizedBox(
                        width: double.infinity,
                        child: ElevatedButton.icon(
                          style: ElevatedButton.styleFrom(
                            backgroundColor: AppColors.warning,
                          ),
                          onPressed: _isMutating
                              ? null
                              : () => _openUnlockRequestDialog(detail),
                          icon: const Icon(Icons.lock_open_rounded, size: 18),
                          label: const Text('Ajukan Buka Kunci ke Admin'),
                        ),
                      ),
              ),
            ),
    );
  }

  Widget _buildErrorState() {
    return Center(
      child: Padding(
        padding: const EdgeInsets.all(24),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            const Icon(Icons.error_outline, size: 42, color: AppColors.danger),
            const SizedBox(height: 12),
            Text(
              _errorMessage ?? 'Sesi tidak ditemukan.',
              textAlign: TextAlign.center,
              style: const TextStyle(color: AppColors.textPrimary),
            ),
            const SizedBox(height: 14),
            ElevatedButton(
              onPressed: _loadSessionDetail,
              child: const Text('Muat Ulang'),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildSessionHeaderCard(SessionDetail detail) {
    final isOpen = detail.isOpen;
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Expanded(
                child: Text(
                  detail.displayClassName,
                  style: const TextStyle(
                    fontSize: 17,
                    fontWeight: FontWeight.w800,
                    color: AppColors.textPrimary,
                  ),
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                decoration: BoxDecoration(
                  color: isOpen ? AppColors.successTint : const Color(0xFFF1F5F9),
                  borderRadius: BorderRadius.circular(999),
                ),
                child: Text(
                  isOpen ? 'SESI AKTIF' : 'SESI DITUTUP',
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w800,
                    color: isOpen ? AppColors.success : AppColors.textSecondary,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 6),
          Text(
            '${AppFormatters.sessionTypeLabel(detail.sessionType)} • ${AppFormatters.formatIndonesianDate(detail.sessionDate)}',
            style: const TextStyle(fontSize: 13, color: AppColors.textSecondary),
          ),
          const SizedBox(height: 10),
          Wrap(
            spacing: 10,
            runSpacing: 6,
            children: [
              _InfoPill(
                icon: Icons.schedule_rounded,
                label: detail.expectedStartTime != null
                    ? 'Mulai ${AppFormatters.formatTimeShort(detail.expectedStartTime)} WIB'
                    : 'Dibuka ${AppFormatters.formatWibTime(detail.openedAt)}',
              ),
              _InfoPill(
                icon: Icons.timer_outlined,
                label: 'Toleransi telat ${detail.lateToleranceMinutes} mnt',
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildKioskCtaButton(SessionDetail detail) {
    return SizedBox(
      width: double.infinity,
      height: 54,
      child: ElevatedButton.icon(
        style: ElevatedButton.styleFrom(
          backgroundColor: detail.isOpen ? AppColors.primary : AppColors.textMuted,
          shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
        ),
        onPressed: detail.isOpen ? _launchKioskMode : null,
        icon: const Icon(Icons.face_retouching_natural_rounded, size: 22),
        label: const Text(
          'Mulai Scan Wajah →',
          style: TextStyle(fontSize: 15.5, fontWeight: FontWeight.w700),
        ),
      ),
    );
  }

  Widget _buildSubjectModeBanner(SessionDetail detail) {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.primaryTint,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.primary.withValues(alpha: 0.25)),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Icon(
            Icons.fact_check_outlined,
            size: 20,
            color: AppColors.primary,
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              detail.isOpen
                  ? 'Presensi Mata Pelajaran: ketuk status kehadiran langsung tanpa PIN. WA orang tua hanya terkirim untuk status Terlambat, Izin, Sakit, atau Alfa (Hadir tidak mengirim WA).'
                  : 'Sesi Mata Pelajaran sudah ditutup dan tidak dapat diubah tanpa izin buka kunci dari Admin.',
              style: const TextStyle(
                fontSize: 12.5,
                color: AppColors.primary,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildScopedLeavesSection() {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.warningTint,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppColors.warning.withValues(alpha: 0.35)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              const Icon(
                Icons.mark_email_unread_outlined,
                size: 18,
                color: AppColors.warning,
              ),
              const SizedBox(width: 8),
              Expanded(
                child: Text(
                  'Verifikasi Izin / Sakit Kelas Ini (${_pendingLeaves.length})',
                  style: const TextStyle(
                    fontSize: 13.5,
                    fontWeight: FontWeight.w700,
                    color: AppColors.textPrimary,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          ..._pendingLeaves.map(
            (leave) => Container(
              margin: const EdgeInsets.only(bottom: 8),
              padding: const EdgeInsets.all(12),
              decoration: BoxDecoration(
                color: AppColors.card,
                borderRadius: BorderRadius.circular(12),
                border: Border.all(color: AppColors.border),
              ),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Row(
                    children: [
                      Expanded(
                        child: Text(
                          '${leave.studentName} (${leave.requestType == 'sick' ? 'Sakit' : 'Izin'})',
                          style: const TextStyle(
                            fontSize: 13.5,
                            fontWeight: FontWeight.w700,
                            color: AppColors.textPrimary,
                          ),
                        ),
                      ),
                      Text(
                        '${leave.startDate} s/d ${leave.endDate}',
                        style: const TextStyle(
                          fontSize: 11,
                          color: AppColors.textMuted,
                        ),
                      ),
                    ],
                  ),
                  const SizedBox(height: 4),
                  Text(
                    leave.reason,
                    style: const TextStyle(
                      fontSize: 12,
                      color: AppColors.textSecondary,
                    ),
                  ),
                  const SizedBox(height: 10),
                  Row(
                    mainAxisAlignment: MainAxisAlignment.end,
                    children: [
                      OutlinedButton(
                        onPressed: _isMutating
                            ? null
                            : () => _handleVerifyLeave(leave, 'rejected'),
                        style: OutlinedButton.styleFrom(
                          foregroundColor: AppColors.danger,
                          side: const BorderSide(color: AppColors.danger),
                          padding: const EdgeInsets.symmetric(
                            horizontal: 12,
                            vertical: 6,
                          ),
                          minimumSize: Size.zero,
                        ),
                        child: const Text('Tolak'),
                      ),
                      const SizedBox(width: 8),
                      ElevatedButton(
                        onPressed: _isMutating
                            ? null
                            : () => _handleVerifyLeave(leave, 'approved'),
                        style: ElevatedButton.styleFrom(
                          backgroundColor: AppColors.success,
                          padding: const EdgeInsets.symmetric(
                            horizontal: 12,
                            vertical: 6,
                          ),
                          minimumSize: Size.zero,
                        ),
                        child: const Text('Setujui'),
                      ),
                    ],
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildSummaryStrip(SessionSummaryCounters summary) {
    return SingleChildScrollView(
      scrollDirection: Axis.horizontal,
      child: Row(
        children: [
          _SummaryCounterChip(
            label: 'Hadir',
            count: summary.presentCount,
            fg: AppColors.primary,
            bg: AppColors.primaryTint,
            borderColor: AppColors.primary.withValues(alpha: 0.2),
          ),
          const SizedBox(width: 8),
          _SummaryCounterChip(
            label: 'Telat',
            count: summary.lateCount,
            fg: AppColors.textPrimary,
            bg: AppColors.surfaceSubtle,
            borderColor: AppColors.border,
          ),
          const SizedBox(width: 8),
          _SummaryCounterChip(
            label: 'Izin/Sakit',
            count: summary.permitOrSickCount,
            fg: AppColors.textPrimary,
            bg: AppColors.surfaceSubtle,
            borderColor: AppColors.border,
          ),
          const SizedBox(width: 8),
          _SummaryCounterChip(
            label: 'Alfa',
            count: summary.absentCount,
            fg: AppColors.danger,
            bg: AppColors.dangerTint,
            borderColor: AppColors.dangerBorder,
          ),
          const SizedBox(width: 8),
          _SummaryCounterChip(
            label: 'Belum',
            count: summary.unrecordedCount,
            fg: AppColors.textSecondary,
            bg: AppColors.card,
            borderColor: AppColors.border,
          ),
        ],
      ),
    );
  }

  Widget _buildSearchAndFilterBar(SessionDetail detail) {
    final failedWaCount =
        detail.students.where((student) => student.waStatus == 'failed').length;
    final filters = [
      (key: 'all', label: 'Semua'),
      (key: 'present', label: 'Hadir'),
      (key: 'late', label: 'Telat'),
      (key: 'permit_sick', label: 'Izin/Sakit'),
      (key: 'unrecorded', label: 'Belum'),
      (key: 'absent', label: 'Alfa'),
      if (failedWaCount > 0) (key: 'wa_failed', label: 'WA Gagal ($failedWaCount)'),
    ];

    return Column(
      children: [
        TextField(
          onChanged: (value) => setState(() => _searchQuery = value),
          decoration: const InputDecoration(
            hintText: 'Cari nama siswa atau NIS...',
            prefixIcon: Icon(Icons.search_rounded),
          ),
        ),
        const SizedBox(height: 10),
        SingleChildScrollView(
          scrollDirection: Axis.horizontal,
          child: Row(
            children: filters.map((f) {
              final selected = _statusFilter == f.key;
              final isWaFailedChip = f.key == 'wa_failed';
              return Padding(
                padding: const EdgeInsets.only(right: 8),
                child: ChoiceChip(
                  label: Text(f.label),
                  selected: selected,
                  selectedColor:
                      isWaFailedChip ? AppColors.dangerTint : AppColors.primaryTint,
                  labelStyle: TextStyle(
                    fontSize: 12.5,
                    fontWeight: FontWeight.w600,
                    color: selected
                        ? (isWaFailedChip ? AppColors.danger : AppColors.primary)
                        : (isWaFailedChip
                            ? AppColors.danger
                            : AppColors.textSecondary),
                  ),
                  onSelected: (_) => setState(() => _statusFilter = f.key),
                ),
              );
            }).toList(),
          ),
        ),
      ],
    );
  }

  List<Widget> _buildStudentList(SessionDetail detail) {
    final students = _filteredStudents(detail);
    if (students.isEmpty) {
      return [
        Container(
          padding: const EdgeInsets.all(24),
          decoration: BoxDecoration(
            color: AppColors.card,
            borderRadius: BorderRadius.circular(16),
            border: Border.all(color: AppColors.border),
          ),
          child: const Text(
            'Belum ada data siswa yang sesuai dengan filter.',
            textAlign: TextAlign.center,
            style: TextStyle(color: AppColors.textSecondary),
          ),
        ),
      ];
    }

    return students
        .map(
          (student) => Padding(
            padding: const EdgeInsets.only(bottom: 10),
            child: _StudentAttendanceTile(
              item: student,
              showClassName: detail.classId == null,
              isSessionOpen: detail.isOpen,
              isMutating: _isMutating,
              isSaving: _savingStudentIds.contains(student.studentId),
              showQuickStatusPills:
                  detail.isOpen && detail.sessionType == 'subject',
              isResending: student.attendanceId != null &&
                  _resendingIds.contains(student.attendanceId),
              onResendWa: () => _resendWa(student),
              onQuickStatusTap: detail.isOpen && detail.sessionType == 'subject'
                  ? (status) => _submitQuickSubjectAttendance(student, status)
                  : null,
              onTapManual: detail.isOpen
                  ? () => _openManualAttendanceModal(presetStudent: student)
                  : null,
            ),
          ),
        )
        .toList();
  }
}

class _InfoPill extends StatelessWidget {
  const _InfoPill({required this.icon, required this.label});

  final IconData icon;
  final String label;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
      decoration: BoxDecoration(
        color: AppColors.background,
        borderRadius: BorderRadius.circular(999),
        border: Border.all(color: AppColors.border),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Icon(icon, size: 14, color: AppColors.textSecondary),
          const SizedBox(width: 5),
          Text(
            label,
            style: const TextStyle(
              fontSize: 12,
              fontWeight: FontWeight.w600,
              color: AppColors.textSecondary,
            ),
          ),
        ],
      ),
    );
  }
}

class _SummaryCounterChip extends StatelessWidget {
  const _SummaryCounterChip({
    required this.label,
    required this.count,
    required this.fg,
    required this.bg,
    this.borderColor = AppColors.border,
  });

  final String label;
  final int count;
  final Color fg;
  final Color bg;
  final Color borderColor;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(12),
        border: Border.all(color: borderColor),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Text(
            '$count',
            style: TextStyle(fontSize: 15, fontWeight: FontWeight.w800, color: fg),
          ),
          const SizedBox(width: 5),
          Text(
            label,
            style: TextStyle(fontSize: 12, fontWeight: FontWeight.w600, color: fg),
          ),
        ],
      ),
    );
  }
}

class _StudentAttendanceTile extends StatelessWidget {
  const _StudentAttendanceTile({
    required this.item,
    required this.showClassName,
    required this.isSessionOpen,
    required this.isResending,
    required this.onResendWa,
    this.isMutating = false,
    this.isSaving = false,
    this.showQuickStatusPills = false,
    this.onQuickStatusTap,
    this.onTapManual,
  });

  final StudentAttendanceItem item;
  final bool showClassName;
  final bool isSessionOpen;
  final bool isResending;
  final bool isMutating;
  final bool isSaving;
  final bool showQuickStatusPills;
  final ValueChanged<String>? onQuickStatusTap;
  final VoidCallback onResendWa;
  final VoidCallback? onTapManual;

  String _buildMetadataLine() {
    final parts = <String>[
      if (showClassName) item.className,
      'NIS ${item.nis}',
    ];
    if (item.scannedAt != null) {
      parts.add(AppFormatters.formatWibTime(item.scannedAt));
    }
    if (item.verificationMethod != null && item.verificationMethod!.isNotEmpty) {
      parts.add(AppFormatters.verificationMethodLabel(item.verificationMethod));
    } else if (item.status == 'unrecorded') {
      parts.add('Belum tercatat');
    }
    return parts.join(' • ');
  }

  @override
  Widget build(BuildContext context) {
    final statusColors = AppFormatters.attendanceStatusColors(item.status);
    final statusLabel = AppFormatters.attendanceStatusLabel(item.status);
    final canRetryWa =
        (item.waStatus == 'failed' || item.waStatus == 'pending') &&
        item.attendanceId != null;

    return InkWell(
      onTap: onTapManual,
      borderRadius: BorderRadius.circular(16),
      child: Container(
        padding: const EdgeInsets.all(14),
        decoration: BoxDecoration(
          color: AppColors.card,
          borderRadius: BorderRadius.circular(16),
          border: Border.all(color: AppColors.border),
        ),
        child: Column(
          children: [
            Row(
              children: [
                CircleAvatar(
                  radius: 20,
                  backgroundColor: statusColors.bg,
                  child: Text(
                    AppFormatters.initials(item.studentName),
                    style: TextStyle(
                      fontSize: 13,
                      fontWeight: FontWeight.w700,
                      color: statusColors.fg,
                    ),
                  ),
                ),
                const SizedBox(width: 12),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        item.studentName,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 14.5,
                          fontWeight: FontWeight.w700,
                          color: AppColors.textPrimary,
                        ),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        _buildMetadataLine(),
                        maxLines: 2,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          fontSize: 12,
                          color: AppColors.textSecondary,
                        ),
                      ),
                    ],
                  ),
                ),
                const SizedBox(width: 8),
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                  decoration: BoxDecoration(
                    color: statusColors.bg,
                    borderRadius: BorderRadius.circular(999),
                    border: Border.all(
                      color: item.status == 'absent'
                          ? AppColors.dangerBorder
                          : item.status == 'present'
                              ? AppColors.primary.withValues(alpha: 0.25)
                              : AppColors.border,
                    ),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: [
                      if (item.status == 'present') ...[
                        Icon(
                          Icons.check_rounded,
                          size: 13,
                          color: statusColors.fg,
                        ),
                        const SizedBox(width: 3),
                      ],
                      Text(
                        statusLabel,
                        style: TextStyle(
                          fontSize: 11.5,
                          fontWeight: FontWeight.w700,
                          color: statusColors.fg,
                        ),
                      ),
                    ],
                  ),
                ),
              ],
            ),
            if (showQuickStatusPills && onQuickStatusTap != null) ...[
              const SizedBox(height: 10),
              Wrap(
                spacing: 6,
                runSpacing: 6,
                children: [
                  for (final opt in const [
                    (key: 'present', label: 'Hadir'),
                    (key: 'late', label: 'Telat'),
                    (key: 'permit', label: 'Izin'),
                    (key: 'sick', label: 'Sakit'),
                    (key: 'absent', label: 'Alfa'),
                  ])
                    Builder(
                      builder: (_) {
                        final isSelected = item.status == opt.key;
                        final isAlfa = opt.key == 'absent';
                        final selectedBg = isAlfa
                            ? AppColors.dangerTint
                            : AppColors.primaryTint;
                        final selectedFg =
                            isAlfa ? AppColors.danger : AppColors.primary;
                        final borderCol = isSelected
                            ? (isAlfa
                                ? AppColors.dangerBorder
                                : AppColors.primary.withValues(alpha: 0.35))
                            : AppColors.border;

                        return ChoiceChip(
                          showCheckmark: opt.key == 'present',
                          checkmarkColor: AppColors.primary,
                          label: Text(opt.label),
                          selected: isSelected,
                          visualDensity: VisualDensity.compact,
                          materialTapTargetSize:
                              MaterialTapTargetSize.shrinkWrap,
                          backgroundColor: AppColors.card,
                          side: BorderSide(color: borderCol),
                          labelStyle: TextStyle(
                            fontSize: 11.5,
                            fontWeight: FontWeight.w700,
                            color: isSelected
                                ? selectedFg
                                : AppColors.textSecondary,
                          ),
                          selectedColor: selectedBg,
                          onSelected: (isMutating || isSaving)
                              ? null
                              : (_) => onQuickStatusTap!(opt.key),
                        );
                      },
                    ),
                ],
              ),
            ],
            if (item.waStatus != null) ...[
              const SizedBox(height: 10),
              Row(
                mainAxisAlignment: MainAxisAlignment.spaceBetween,
                children: [
                  _buildWaBadge(),
                  if (canRetryWa)
                    TextButton.icon(
                      style: TextButton.styleFrom(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 10,
                          vertical: 4,
                        ),
                        minimumSize: Size.zero,
                        tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                      ),
                      onPressed: isResending ? null : onResendWa,
                      icon: isResending
                          ? const SizedBox(
                              width: 14,
                              height: 14,
                              child: CircularProgressIndicator(strokeWidth: 2),
                            )
                          : const Icon(Icons.refresh_rounded, size: 15),
                      label: const Text(
                        'Kirim Ulang WA',
                        style: TextStyle(
                          fontSize: 12,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ),
                ],
              ),
            ],
          ],
        ),
      ),
    );
  }

  Widget _buildWaBadge() {
    switch (item.waStatus) {
      case 'sent':
        return Container(
          padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
          decoration: BoxDecoration(
            color: AppColors.successTint,
            borderRadius: BorderRadius.circular(999),
          ),
          child: const Text(
            'WA Ortu ✓',
            style: TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w700,
              color: AppColors.success,
            ),
          ),
        );
      case 'failed':
        return Container(
          padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
          decoration: BoxDecoration(
            color: AppColors.dangerTint,
            borderRadius: BorderRadius.circular(999),
          ),
          child: const Text(
            'WA Gagal Terkirim',
            style: TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w700,
              color: AppColors.danger,
            ),
          ),
        );
      case 'pending':
        return Container(
          padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 3),
          decoration: BoxDecoration(
            color: AppColors.warningTint,
            borderRadius: BorderRadius.circular(999),
          ),
          child: const Text(
            'WA Menunggu',
            style: TextStyle(
              fontSize: 11,
              fontWeight: FontWeight.w700,
              color: AppColors.warning,
            ),
          ),
        );
      default:
        return const Text(
          'Tanpa Notifikasi WA',
          style: TextStyle(fontSize: 11, color: AppColors.textMuted),
        );
    }
  }
}

class _ReasonPromptDialog extends StatefulWidget {
  const _ReasonPromptDialog({
    required this.title,
    this.headerText,
    required this.subtitleText,
    required this.fieldLabel,
    required this.fieldHint,
    required this.confirmLabel,
    this.confirmColor,
    required this.requireMinLength,
  });

  final String title;
  final String? headerText;
  final String subtitleText;
  final String fieldLabel;
  final String fieldHint;
  final String confirmLabel;
  final Color? confirmColor;
  final bool requireMinLength;

  @override
  State<_ReasonPromptDialog> createState() => _ReasonPromptDialogState();
}

class _ReasonPromptDialogState extends State<_ReasonPromptDialog> {
  final _controller = TextEditingController();
  String? _validationError;

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return AlertDialog(
      title: Text(widget.title),
      content: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (widget.headerText != null) ...[
            Text(
              widget.headerText!,
              style: const TextStyle(fontWeight: FontWeight.w700),
            ),
            const SizedBox(height: 6),
          ],
          Text(
            widget.subtitleText,
            style: const TextStyle(fontSize: 12.5, color: AppColors.textSecondary),
          ),
          const SizedBox(height: 12),
          TextField(
            controller: _controller,
            maxLines: widget.requireMinLength ? 3 : 2,
            decoration: InputDecoration(
              labelText: widget.fieldLabel,
              hintText: widget.fieldHint,
              errorText: _validationError,
            ),
          ),
        ],
      ),
      actions: [
        TextButton(
          onPressed: () => Navigator.of(context).pop(),
          child: const Text('Batal'),
        ),
        ElevatedButton(
          style: widget.confirmColor != null
              ? ElevatedButton.styleFrom(backgroundColor: widget.confirmColor)
              : null,
          onPressed: () {
            final text = _controller.text.trim();
            if (widget.requireMinLength && text.length < 3) {
              setState(() => _validationError = 'Alasan minimal 3 karakter.');
              return;
            }
            Navigator.of(context).pop((confirmed: true, note: text));
          },
          child: Text(widget.confirmLabel),
        ),
      ],
    );
  }
}
