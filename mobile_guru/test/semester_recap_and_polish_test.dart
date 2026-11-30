import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:smart_school_guru/core/api_client.dart';
import 'package:smart_school_guru/core/formatters.dart';
import 'package:smart_school_guru/core/theme.dart';
import 'package:smart_school_guru/models/models.dart';
import 'package:smart_school_guru/screens/home_screen.dart';
import 'package:smart_school_guru/screens/login_screen.dart';
import 'package:smart_school_guru/screens/recap_screen.dart';
import 'package:smart_school_guru/screens/session_detail_screen.dart';

class _DynamicStubAdapter implements HttpClientAdapter {
  _DynamicStubAdapter(this.handler);

  final ResponseBody Function(RequestOptions options) handler;

  @override
  void close({bool force = false}) {}

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    return handler(options);
  }
}

ResponseBody _jsonResponse(dynamic payload, {int statusCode = 200}) {
  return ResponseBody.fromBytes(
    utf8.encode(jsonEncode(payload)),
    statusCode,
    headers: {
      Headers.contentTypeHeader: [Headers.jsonContentType],
    },
  );
}

ApiClient _buildStubClient(
  ResponseBody Function(RequestOptions options) handler,
) {
  final dio = Dio(BaseOptions(baseUrl: 'http://localhost:8000/api/v1'));
  dio.httpClientAdapter = _DynamicStubAdapter(handler);
  return ApiClient(
    baseUrl: 'http://localhost:8000/api/v1',
    dio: dio,
    storage: MemoryKeyValueStorage(),
  );
}

bool _hasAnyLinearGradient(WidgetTester tester) {
  for (final widget in tester.allWidgets) {
    if (widget is Container && widget.decoration is BoxDecoration) {
      final box = widget.decoration! as BoxDecoration;
      if (box.gradient is LinearGradient) return true;
    }
    if (widget is DecoratedBox && widget.decoration is BoxDecoration) {
      final box = widget.decoration as BoxDecoration;
      if (box.gradient is LinearGradient) return true;
    }
  }
  return false;
}

void main() {
  test('Poin 15: attendanceStatusColors uses harmonized Navy/Slate and thin red only for Alfa', () {
    final present = AppFormatters.attendanceStatusColors('present');
    final late = AppFormatters.attendanceStatusColors('late');
    final permit = AppFormatters.attendanceStatusColors('permit');
    final sick = AppFormatters.attendanceStatusColors('sick');
    final absent = AppFormatters.attendanceStatusColors('absent');

    expect(present.fg, AppColors.primary);
    expect(present.bg, AppColors.primaryTint);
    expect(late.bg, AppColors.surfaceSubtle);
    expect(permit.bg, AppColors.surfaceSubtle);
    expect(sick.bg, AppColors.surfaceSubtle);
    expect(absent.fg, AppColors.danger);
    expect(absent.bg, AppColors.dangerTint);
  });

  testWidgets('Poin 15: LoginScreen and HomeScreen contain zero LinearGradients', (
    WidgetTester tester,
  ) async {
    final apiClient = _buildStubClient((options) {
      if (options.path == '/teacher/dashboard') {
        return _jsonResponse({
          'teacher_name': 'Pak Budi',
          'today_date': '2026-12-01',
          'stats': {
            'present_rate': 90.0,
            'present_count': 18,
            'late_count': 1,
            'pending_leaves_count': 0,
          },
          'sessions': const <dynamic>[],
          'today_schedules': const <dynamic>[],
        });
      }
      if (options.path == '/semesters' || options.path == '/teacher/recap/courses') {
        return _jsonResponse(const <dynamic>[]);
      }
      return _jsonResponse(<String, dynamic>{});
    });

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: LoginScreen(apiClient: apiClient),
      ),
    );
    await tester.pumpAndSettle();
    expect(_hasAnyLinearGradient(tester), isFalse);

    const teacher = UserProfile(
      id: 'tch-1',
      name: 'Pak Budi',
      email: 'budi@sekolah.sch.id',
      role: 'teacher',
      nip: '12345',
      hasKioskPin: true,
    );

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: HomeScreen(apiClient: apiClient, initialUser: teacher),
      ),
    );
    await tester.pumpAndSettle();
    expect(_hasAnyLinearGradient(tester), isFalse);
    expect(find.text('Beranda'), findsOneWidget);
    expect(find.text('Rekap'), findsOneWidget);
    expect(find.text('Profil & PIN'), findsOneWidget);
  });

  testWidgets(
    'Poin 13 & 14: SessionDetailScreen sorts A-Z and marks Hadir silently with checkmark (no SnackBar) + rolls back on error',
    (WidgetTester tester) async {
      tester.view.physicalSize = const Size(430, 1280);
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      var failManualCall = false;

      final apiClient = _buildStubClient((options) {
        if (options.path == '/sessions/sess-1') {
          return _jsonResponse({
            'id': 'sess-1',
            'class_id': 'cls-1',
            'class_name': 'Kelas 1A',
            'teacher_id': 'tch-1',
            'teacher_name': 'Pak Budi',
            'schedule_id': 'sch-1',
            'subject_name': 'Matematika',
            'session_type': 'subject',
            'session_date': '2026-12-01',
            'expected_start_time': '08:00:00',
            'late_tolerance_minutes': 15,
            'opened_at': '2026-12-01T01:00:00Z',
            'closed_at': null,
            'status': 'open',
            'summary': {
              'total_students': 3,
              'present_count': 0,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'unrecorded_count': 3,
              'recorded_count': 0,
            },
            'students': [
              {
                'student_id': 's-z',
                'nis': '003',
                'student_name': 'zaki',
                'class_id': 'cls-1',
                'class_name': 'Kelas 1A',
                'parent_phone_wa': '628111111113',
                'attendance_id': null,
                'status': 'unrecorded',
                'verification_method': null,
                'scanned_at': null,
                'similarity_score': null,
                'wa_status': null,
                'wa_notified_at': null,
              },
              {
                'student_id': 's-a',
                'nis': '001',
                'student_name': 'Andi',
                'class_id': 'cls-1',
                'class_name': 'Kelas 1A',
                'parent_phone_wa': '628111111111',
                'attendance_id': null,
                'status': 'unrecorded',
                'verification_method': null,
                'scanned_at': null,
                'similarity_score': null,
                'wa_status': null,
                'wa_notified_at': null,
              },
              {
                'student_id': 's-b',
                'nis': '002',
                'student_name': 'budi',
                'class_id': 'cls-1',
                'class_name': 'Kelas 1A',
                'parent_phone_wa': '628111111112',
                'attendance_id': null,
                'status': 'unrecorded',
                'verification_method': null,
                'scanned_at': null,
                'similarity_score': null,
                'wa_status': null,
                'wa_notified_at': null,
              },
            ],
          });
        }
        if (options.path == '/leave-requests') {
          return _jsonResponse(const <dynamic>[]);
        }
        if (options.path == '/attendance/manual') {
          if (failManualCall) {
            return _jsonResponse({'detail': 'Simulasi gagal server'}, statusCode: 500);
          }
          final body = options.data as Map<String, dynamic>;
          return _jsonResponse({
            'attendance_id': 'att-${body['student_id']}',
            'session_id': 'sess-1',
            'student_id': body['student_id'],
            'student_name': 'Andi',
            'nis': '001',
            'class_name': 'Kelas 1A',
            'status': body['status'],
            'verification_method': 'manual_teacher',
            'scanned_at': '2026-12-01T01:05:00Z',
            'wa_status': 'skipped',
            'wa_notified_at': null,
            'message': 'Presensi Hadir berhasil dicatat.',
          });
        }
        return _jsonResponse(<String, dynamic>{});
      });

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.light(),
          home: SessionDetailScreen(apiClient: apiClient, sessionId: 'sess-1'),
        ),
      );
      await tester.pumpAndSettle();

      // Verify strict case-insensitive A-Z ordering on screen: Andi < budi < zaki
      final yAndi = tester.getTopLeft(find.text('Andi')).dy;
      final yBudi = tester.getTopLeft(find.text('budi')).dy;
      final yZaki = tester.getTopLeft(find.text('zaki')).dy;
      expect(yAndi, lessThan(yBudi));
      expect(yBudi, lessThan(yZaki));

      // Tap quick 'Hadir' chip on first student (Andi)
      final hadirChips = find.widgetWithText(ChoiceChip, 'Hadir');
      // Index 0 in ChoiceChip('Hadir') is the filter chip, index 1 is Andi's quick chip
      await tester.ensureVisible(hadirChips.at(1));
      await tester.tap(hadirChips.at(1));
      await tester.pumpAndSettle();

      // Silent checkmark success: ZERO SnackBar, checkmark icon visible!
      expect(find.byType(SnackBar), findsNothing);
      expect(find.byIcon(Icons.check_rounded), findsAtLeastNWidgets(1));

      // Now simulate failure on second student (budi) -> should rollback & show error SnackBar
      failManualCall = true;
      await tester.ensureVisible(hadirChips.at(2));
      await tester.tap(hadirChips.at(2));
      await tester.pumpAndSettle();

      expect(find.byType(SnackBar), findsOneWidget);
      expect(find.textContaining('Simulasi gagal server'), findsOneWidget);
    },
  );

  testWidgets('Poin 12: RecapScreen displays A-Z recap and exports semicolon CSV', (
    WidgetTester tester,
  ) async {
    String? exportedFilename;
    String? exportedCsvText;

    final apiClient = _buildStubClient((options) {
      if (options.path == '/semesters') {
        return _jsonResponse([
          {
            'id': 'sem-1',
            'name': '2026/2027 Ganjil',
            'academic_year': '2026/2027',
            'term': 'ganjil',
            'start_date': '2026-07-13',
            'end_date': '2026-12-19',
            'is_active': true,
          },
        ]);
      }
      if (options.path == '/teacher/recap/courses') {
        return _jsonResponse([
          {
            'class_id': 'cls-1',
            'class_name': 'Kelas 1A',
            'subject_name': 'Matematika',
          },
        ]);
      }
      if (options.path == '/teacher/recap/semester') {
        return _jsonResponse({
          'semester_id': 'sem-1',
          'semester_name': '2026/2027 Ganjil',
          'start_date': '2026-07-13',
          'end_date': '2026-12-19',
          'class_id': 'cls-1',
          'class_name': 'Kelas 1A',
          'subject_name': 'Matematika',
          'teacher_name': 'Pak Budi',
          'meetings': [
            {
              'session_id': 's1',
              'session_date': '2026-08-03',
              'label': '03/08/2026',
              'teacher_name': 'Pak Budi',
            },
          ],
          'rows': [
            {
              'no': 1,
              'student_id': 'st-z',
              'nis': '002',
              'student_name': 'Zaki',
              'class_name': 'Kelas 1A',
              'statuses': ['A'],
              'total_meetings': 1,
              'present_count': 0,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 1,
              'attendance_rate': 0.0,
            },
            {
              'no': 2,
              'student_id': 'st-a',
              'nis': '001',
              'student_name': 'Andi',
              'class_name': 'Kelas 1A',
              'statuses': ['H'],
              'total_meetings': 1,
              'present_count': 1,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'attendance_rate': 100.0,
            },
          ],
        });
      }
      if (options.path == '/teacher/recap/semester.csv') {
        const csvContent =
            '\ufeffNo;NIS;Nama Siswa;Kelas;03/08/2026;Total Pertemuan;Hadir (H);Telat (T);Izin (I);Sakit (S);Alfa (A);Kehadiran (%)\n'
            '1;001;Andi;Kelas 1A;H;1;1;0;0;0;0;100.0%\n';
        return ResponseBody.fromBytes(
          utf8.encode(csvContent),
          200,
          headers: {
            Headers.contentTypeHeader: ['text/csv; charset=utf-8'],
            'content-disposition': [
              'attachment; filename="rekap-kelas-1a-matematika.csv"',
            ],
          },
        );
      }
      return _jsonResponse(<String, dynamic>{});
    });

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: Scaffold(
          body: RecapScreen(
            apiClient: apiClient,
            csvExporter: (filename, bytes, _) async {
              exportedFilename = filename;
              exportedCsvText = utf8.decode(bytes);
            },
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    // Verify A-Z ordering on recap cards
    expect(
      tester.getTopLeft(find.text('Andi')).dy,
      lessThan(tester.getTopLeft(find.text('Zaki')).dy),
    );

    // Tap Export CSV button
    await tester.tap(find.byKey(const Key('export_semester_csv_btn')));
    await tester.pumpAndSettle();

    expect(exportedFilename, 'rekap-kelas-1a-matematika.csv');
    expect(exportedCsvText, isNotNull);
    expect(exportedCsvText!.contains('No;NIS;Nama Siswa;Kelas;03/08/2026'), isTrue);
  });
}
