import 'dart:io';

import 'package:flutter/material.dart';
import 'package:path_provider/path_provider.dart';
import 'package:share_plus/share_plus.dart';

import '../core/api_client.dart';
import '../core/theme.dart';
import '../models/models.dart';

/// Callback opsional untuk menangani penyimpanan / share CSV (memudahkan testing).
typedef CsvExportHandler = Future<void> Function(
  String filename,
  List<int> bytes,
  String subjectTitle,
);

/// Tab Rekap Absensi 1 Semester per Kelas & Mata Pelajaran + Ekspor CSV `;`.
class RecapScreen extends StatefulWidget {
  const RecapScreen({
    super.key,
    required this.apiClient,
    this.csvExporter,
  });

  final ApiClient apiClient;
  final CsvExportHandler? csvExporter;

  @override
  State<RecapScreen> createState() => _RecapScreenState();
}

class _RecapScreenState extends State<RecapScreen> {
  List<AcademicSemesterItem> _semesters = const [];
  List<TeacherRecapCourseItem> _courses = const [];
  String? _selectedSemesterId;
  TeacherRecapCourseItem? _selectedCourse;
  SemesterRecapData? _recap;

  bool _isLoadingMeta = true;
  bool _isLoadingRecap = false;
  bool _isExporting = false;
  String? _errorMessage;

  @override
  void initState() {
    super.initState();
    _loadInitial();
  }

  Future<void> _loadInitial() async {
    setState(() {
      _isLoadingMeta = true;
      _errorMessage = null;
    });

    try {
      final results = await Future.wait<dynamic>([
        widget.apiClient.getSemesters(),
        widget.apiClient.getTeacherRecapCourses(),
      ]);
      if (!mounted) return;

      final semesters = results[0] as List<AcademicSemesterItem>;
      final courses = results[1] as List<TeacherRecapCourseItem>;

      String? nextSemesterId = _selectedSemesterId;
      if (nextSemesterId == null ||
          !semesters.any((s) => s.id == nextSemesterId)) {
        final active = semesters.where((s) => s.isActive).toList();
        nextSemesterId = active.isNotEmpty
            ? active.first.id
            : (semesters.isNotEmpty ? semesters.first.id : null);
      }

      TeacherRecapCourseItem? nextCourse = _selectedCourse;
      if (nextCourse == null ||
          !courses.any((c) => c.key == nextCourse!.key)) {
        nextCourse = courses.isNotEmpty ? courses.first : null;
      }

      setState(() {
        _semesters = semesters;
        _courses = courses;
        _selectedSemesterId = nextSemesterId;
        _selectedCourse = nextCourse;
        _isLoadingMeta = false;
      });

      if (nextCourse != null) {
        await _loadRecap();
      } else {
        setState(() => _recap = null);
      }
    } on ApiException catch (exc) {
      if (!mounted) return;
      setState(() {
        _errorMessage = exc.message;
        _isLoadingMeta = false;
      });
    } catch (exc) {
      if (!mounted) return;
      setState(() {
        _errorMessage = 'Gagal memuat data rekap: $exc';
        _isLoadingMeta = false;
      });
    }
  }

  Future<void> _loadRecap() async {
    final course = _selectedCourse;
    if (course == null) return;

    setState(() {
      _isLoadingRecap = true;
      _errorMessage = null;
    });

    try {
      final recap = await widget.apiClient.getSemesterRecap(
        classId: course.classId,
        subjectName: course.subjectName,
        semesterId: _selectedSemesterId,
      );
      if (!mounted) return;
      setState(() {
        _recap = recap;
        _isLoadingRecap = false;
      });
    } on ApiException catch (exc) {
      if (!mounted) return;
      setState(() {
        _errorMessage = exc.message;
        _isLoadingRecap = false;
      });
    } catch (exc) {
      if (!mounted) return;
      setState(() {
        _errorMessage = 'Gagal memuat rekap semester: $exc';
        _isLoadingRecap = false;
      });
    }
  }

  Future<void> _exportCsv() async {
    final course = _selectedCourse;
    if (course == null || _isExporting) return;

    setState(() => _isExporting = true);
    try {
      final downloaded = await widget.apiClient.downloadSemesterRecapCsv(
        classId: course.classId,
        subjectName: course.subjectName,
        semesterId: _selectedSemesterId,
      );
      final title = 'Rekap ${course.className} - ${course.subjectName}';
      if (widget.csvExporter != null) {
        await widget.csvExporter!(downloaded.filename, downloaded.bytes, title);
      } else {
        final dir = await getTemporaryDirectory();
        final file = File('${dir.path}/${downloaded.filename}');
        await file.writeAsBytes(downloaded.bytes, flush: true);
        await SharePlus.instance.share(
          ShareParams(
            files: [
              XFile(
                file.path,
                mimeType: 'text/csv',
                name: downloaded.filename,
              ),
            ],
            subject: title,
            text: '$title (Format Excel CSV pemisah titik koma)',
          ),
        );
      }
    } on ApiException catch (exc) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(exc.message), backgroundColor: AppColors.danger),
      );
    } catch (exc) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text('Gagal mengekspor CSV: $exc'),
          backgroundColor: AppColors.danger,
        ),
      );
    } finally {
      if (mounted) {
        setState(() => _isExporting = false);
      }
    }
  }

  List<SemesterRecapStudentRow> _sortedRows(SemesterRecapData recap) {
    final sorted = List<SemesterRecapStudentRow>.from(recap.rows)
      ..sort((a, b) {
        final cmp = a.studentName.toLowerCase().compareTo(
              b.studentName.toLowerCase(),
            );
        if (cmp != 0) return cmp;
        return a.nis.compareTo(b.nis);
      });
    return sorted;
  }

  @override
  Widget build(BuildContext context) {
    final topInset = MediaQuery.of(context).padding.top;
    final recap = _recap;
    final rows = recap != null ? _sortedRows(recap) : const <SemesterRecapStudentRow>[];
    final avgRate = rows.isEmpty
        ? 0.0
        : rows.fold<double>(0.0, (acc, r) => acc + r.attendanceRate) /
            rows.length;

    return RefreshIndicator(
      onRefresh: _loadInitial,
      child: CustomScrollView(
        physics: const AlwaysScrollableScrollPhysics(),
        slivers: [
          SliverToBoxAdapter(
            child: Container(
              width: double.infinity,
              padding: EdgeInsets.fromLTRB(20, topInset + 16, 12, 16),
              decoration: const BoxDecoration(
                color: AppColors.card,
                border: Border(bottom: BorderSide(color: AppColors.border)),
              ),
              child: Row(
                children: [
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        const Text(
                          'Rekap Absensi Semester',
                          style: TextStyle(
                            fontSize: 18,
                            fontWeight: FontWeight.w800,
                            color: AppColors.textPrimary,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          recap != null
                              ? '${recap.semesterName} • Urut A–Z'
                              : 'Pilih kelas & mapel untuk rekap 1 semester',
                          style: const TextStyle(
                            fontSize: 12.5,
                            color: AppColors.textSecondary,
                          ),
                        ),
                      ],
                    ),
                  ),
                  IconButton(
                    tooltip: 'Muat Ulang',
                    onPressed: _isLoadingMeta || _isLoadingRecap
                        ? null
                        : _loadInitial,
                    icon: const Icon(
                      Icons.refresh_rounded,
                      color: AppColors.primary,
                    ),
                  ),
                ],
              ),
            ),
          ),
          SliverPadding(
            padding: const EdgeInsets.fromLTRB(16, 16, 16, 28),
            sliver: SliverList(
              delegate: SliverChildListDelegate([
                if (_errorMessage != null) ...[
                  Container(
                    padding: const EdgeInsets.all(14),
                    decoration: BoxDecoration(
                      color: AppColors.dangerTint,
                      borderRadius: BorderRadius.circular(14),
                      border: Border.all(color: AppColors.dangerBorder),
                    ),
                    child: Text(
                      _errorMessage!,
                      style: const TextStyle(
                        fontSize: 13,
                        color: AppColors.danger,
                      ),
                    ),
                  ),
                  const SizedBox(height: 12),
                ],
                if (_isLoadingMeta)
                  const Padding(
                    padding: EdgeInsets.symmetric(vertical: 40),
                    child: Center(child: CircularProgressIndicator()),
                  )
                else if (_courses.isEmpty)
                  Container(
                    padding: const EdgeInsets.all(24),
                    decoration: BoxDecoration(
                      color: AppColors.card,
                      borderRadius: BorderRadius.circular(16),
                      border: Border.all(color: AppColors.border),
                    ),
                    child: const Column(
                      children: [
                        Icon(
                          Icons.table_chart_outlined,
                          size: 38,
                          color: AppColors.textMuted,
                        ),
                        SizedBox(height: 10),
                        Text(
                          'Belum ada jadwal kelas & mata pelajaran',
                          textAlign: TextAlign.center,
                          style: TextStyle(
                            fontSize: 14.5,
                            fontWeight: FontWeight.w700,
                            color: AppColors.textPrimary,
                          ),
                        ),
                        SizedBox(height: 4),
                        Text(
                          'Jadwal mengajar Anda dari Admin akan otomatis muncul di sini.',
                          textAlign: TextAlign.center,
                          style: TextStyle(
                            fontSize: 12.5,
                            color: AppColors.textSecondary,
                          ),
                        ),
                      ],
                    ),
                  )
                else ...[
                  _buildFilterCard(),
                  const SizedBox(height: 12),
                  SizedBox(
                    width: double.infinity,
                    child: ElevatedButton.icon(
                      key: const Key('export_semester_csv_btn'),
                      onPressed:
                          _isExporting || _selectedCourse == null ? null : _exportCsv,
                      icon: _isExporting
                          ? const SizedBox(
                              width: 16,
                              height: 16,
                              child: CircularProgressIndicator(
                                strokeWidth: 2,
                                color: Colors.white,
                              ),
                            )
                          : const Icon(Icons.download_rounded, size: 20),
                      label: Text(
                        _isExporting
                            ? 'Menyiapkan CSV...'
                            : 'Ekspor CSV 1 Semester (Excel ;)',
                      ),
                    ),
                  ),
                  const SizedBox(height: 14),
                  if (_isLoadingRecap)
                    const Padding(
                      padding: EdgeInsets.symmetric(vertical: 32),
                      child: Center(child: CircularProgressIndicator()),
                    )
                  else if (recap != null) ...[
                    Row(
                      children: [
                        Expanded(
                          child: _RecapMetricTile(
                            label: 'Pertemuan',
                            value: '${recap.meetings.length}',
                          ),
                        ),
                        const SizedBox(width: 8),
                        Expanded(
                          child: _RecapMetricTile(
                            label: 'Siswa',
                            value: '${rows.length}',
                          ),
                        ),
                        const SizedBox(width: 8),
                        Expanded(
                          child: _RecapMetricTile(
                            label: 'Rata-rata',
                            value: '${avgRate.toStringAsFixed(0)}%',
                            highlight: true,
                          ),
                        ),
                      ],
                    ),
                    const SizedBox(height: 14),
                    if (rows.isEmpty)
                      Container(
                        padding: const EdgeInsets.all(20),
                        decoration: BoxDecoration(
                          color: AppColors.card,
                          borderRadius: BorderRadius.circular(14),
                          border: Border.all(color: AppColors.border),
                        ),
                        child: const Text(
                          'Belum ada data siswa pada kelas ini.',
                          textAlign: TextAlign.center,
                          style: TextStyle(
                            fontSize: 13,
                            color: AppColors.textSecondary,
                          ),
                        ),
                      )
                    else
                      ...List.generate(rows.length, (index) {
                        final row = rows[index];
                        return Padding(
                          padding: const EdgeInsets.only(bottom: 10),
                          child: _RecapStudentCard(
                            orderNumber: index + 1,
                            row: row,
                          ),
                        );
                      }),
                  ],
                ],
              ]),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildFilterCard() {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          if (_semesters.isNotEmpty) ...[
            const Text(
              'Periode Semester',
              style: TextStyle(
                fontSize: 12,
                fontWeight: FontWeight.w700,
                color: AppColors.textSecondary,
              ),
            ),
            const SizedBox(height: 6),
            DropdownButtonFormField<String>(
              initialValue: _selectedSemesterId,
              isExpanded: true,
              decoration: const InputDecoration(
                isDense: true,
                contentPadding: EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              ),
              items: _semesters
                  .map(
                    (s) => DropdownMenuItem<String>(
                      value: s.id,
                      child: Text(
                        s.isActive ? '${s.name} (Aktif)' : s.name,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(fontSize: 13.5),
                      ),
                    ),
                  )
                  .toList(),
              onChanged: (val) {
                if (val == null || val == _selectedSemesterId) return;
                setState(() => _selectedSemesterId = val);
                _loadRecap();
              },
            ),
            const SizedBox(height: 12),
          ],
          const Text(
            'Kelas & Mata Pelajaran',
            style: TextStyle(
              fontSize: 12,
              fontWeight: FontWeight.w700,
              color: AppColors.textSecondary,
            ),
          ),
          const SizedBox(height: 6),
          DropdownButtonFormField<String>(
            initialValue: _selectedCourse?.key,
            isExpanded: true,
            decoration: const InputDecoration(
              isDense: true,
              contentPadding: EdgeInsets.symmetric(horizontal: 12, vertical: 10),
            ),
            items: _courses
                .map(
                  (c) => DropdownMenuItem<String>(
                    value: c.key,
                    child: Text(
                      c.label,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(fontSize: 13.5),
                    ),
                  ),
                )
                .toList(),
            onChanged: (val) {
              if (val == null) return;
              final found = _courses.firstWhere(
                (c) => c.key == val,
                orElse: () => _courses.first,
              );
              setState(() => _selectedCourse = found);
              _loadRecap();
            },
          ),
        ],
      ),
    );
  }
}

class _RecapMetricTile extends StatelessWidget {
  const _RecapMetricTile({
    required this.label,
    required this.value,
    this.highlight = false,
  });

  final String label;
  final String value;
  final bool highlight;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
      decoration: BoxDecoration(
        color: highlight ? AppColors.primaryTint : AppColors.card,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(
          color: highlight
              ? AppColors.primary.withValues(alpha: 0.25)
              : AppColors.border,
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            label,
            style: const TextStyle(
              fontSize: 11.5,
              fontWeight: FontWeight.w600,
              color: AppColors.textSecondary,
            ),
          ),
          const SizedBox(height: 2),
          Text(
            value,
            style: TextStyle(
              fontSize: 18,
              fontWeight: FontWeight.w800,
              color: highlight ? AppColors.primary : AppColors.textPrimary,
            ),
          ),
        ],
      ),
    );
  }
}

class _RecapStudentCard extends StatelessWidget {
  const _RecapStudentCard({
    required this.orderNumber,
    required this.row,
  });

  final int orderNumber;
  final SemesterRecapStudentRow row;

  @override
  Widget build(BuildContext context) {
    final hasAlfa = row.absentCount > 0;
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.card,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.border),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Container(
                width: 28,
                height: 28,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                  color: AppColors.surfaceSubtle,
                  borderRadius: BorderRadius.circular(8),
                ),
                child: Text(
                  '$orderNumber',
                  style: const TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w700,
                    color: AppColors.textSecondary,
                  ),
                ),
              ),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      row.studentName,
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: const TextStyle(
                        fontSize: 14,
                        fontWeight: FontWeight.w700,
                        color: AppColors.textPrimary,
                      ),
                    ),
                    Text(
                      'NIS ${row.nis}',
                      style: const TextStyle(
                        fontSize: 11.5,
                        color: AppColors.textSecondary,
                      ),
                    ),
                  ],
                ),
              ),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
                decoration: BoxDecoration(
                  color: AppColors.primaryTint,
                  borderRadius: BorderRadius.circular(999),
                ),
                child: Text(
                  '${row.attendanceRate.toStringAsFixed(0)}%',
                  style: const TextStyle(
                    fontSize: 12,
                    fontWeight: FontWeight.w800,
                    color: AppColors.primary,
                  ),
                ),
              ),
            ],
          ),
          const SizedBox(height: 10),
          Wrap(
            spacing: 6,
            runSpacing: 6,
            children: [
              _CountPill(label: 'H', count: row.presentCount, isPrimary: true),
              _CountPill(label: 'T', count: row.lateCount),
              _CountPill(label: 'I', count: row.permitCount),
              _CountPill(label: 'S', count: row.sickCount),
              _CountPill(label: 'A', count: row.absentCount, isDanger: hasAlfa),
            ],
          ),
        ],
      ),
    );
  }
}

class _CountPill extends StatelessWidget {
  const _CountPill({
    required this.label,
    required this.count,
    this.isPrimary = false,
    this.isDanger = false,
  });

  final String label;
  final int count;
  final bool isPrimary;
  final bool isDanger;

  @override
  Widget build(BuildContext context) {
    final bg = isDanger
        ? AppColors.dangerTint
        : isPrimary
            ? AppColors.primaryTint
            : AppColors.surfaceSubtle;
    final fg = isDanger
        ? AppColors.danger
        : isPrimary
            ? AppColors.primary
            : AppColors.textSecondary;
    final border = isDanger
        ? AppColors.dangerBorder
        : isPrimary
            ? AppColors.primary.withValues(alpha: 0.2)
            : AppColors.border;

    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
      decoration: BoxDecoration(
        color: bg,
        borderRadius: BorderRadius.circular(8),
        border: Border.all(color: border),
      ),
      child: Text(
        '$label $count',
        style: TextStyle(
          fontSize: 11.5,
          fontWeight: FontWeight.w700,
          color: fg,
        ),
      ),
    );
  }
}
