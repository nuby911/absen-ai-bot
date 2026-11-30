import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:smart_school_guru/core/api_client.dart';
import 'package:smart_school_guru/core/formatters.dart';
import 'package:smart_school_guru/core/theme.dart';
import 'package:smart_school_guru/main.dart';
import 'package:smart_school_guru/models/models.dart';
import 'package:smart_school_guru/screens/home_screen.dart';
import 'package:smart_school_guru/screens/session_detail_screen.dart';

class _StubHttpAdapter implements HttpClientAdapter {
  _StubHttpAdapter(this.handler);

  final dynamic Function(RequestOptions options) handler;

  @override
  void close({bool force = false}) {}

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    final payload = handler(options);
    final bytes = utf8.encode(jsonEncode(payload));
    return ResponseBody.fromBytes(
      bytes,
      200,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );
  }
}

ApiClient _createStubApiClient(
  dynamic Function(RequestOptions options) handler,
) {
  final dio = Dio(BaseOptions(baseUrl: 'http://localhost:8000/api/v1'));
  dio.httpClientAdapter = _StubHttpAdapter(handler);
  return ApiClient(
    baseUrl: 'http://localhost:8000/api/v1',
    dio: dio,
    storage: MemoryKeyValueStorage(),
  );
}

void main() {
  testWidgets('SmartSchoolGuruApp boots to LoginScreen when unauthenticated', (
    WidgetTester tester,
  ) async {
    final apiClient = ApiClient(storage: MemoryKeyValueStorage());

    await tester.pumpWidget(SmartSchoolGuruApp(apiClient: apiClient));
    await tester.pumpAndSettle();

    expect(find.text('Absensi Guru'), findsOneWidget);
    expect(find.text('Masuk ke Beranda Guru'), findsOneWidget);
    expect(find.text('Sistem Presensi Sekolah'), findsOneWidget);
  });

  testWidgets('HomeScreen parses dashboard JSON and displays KPIs and session badges', (
    WidgetTester tester,
  ) async {
    final apiClient = _createStubApiClient((options) {
      if (options.path == '/teacher/dashboard') {
        return {
          'teacher_name': 'Ibu Sari Wulandari, S.Pd',
          'today_date': '2026-11-23',
          'stats': {
            'present_rate': 87.5,
            'present_count': 28,
            'late_count': 2,
            'pending_leaves_count': 3,
          },
          'sessions': [
            {
              'id': 'sess-1',
              'class_id': 'cls-1',
              'class_name': 'XI IPA 1',
              'teacher_id': 'tch-1',
              'teacher_name': 'Ibu Sari Wulandari, S.Pd',
              'schedule_id': 'sch-1',
              'subject_name': 'Pemrograman Mobile',
              'session_type': 'subject',
              'session_date': '2026-11-23',
              'expected_start_time': '07:30:00',
              'late_tolerance_minutes': 15,
              'opened_at': '2026-11-23T00:25:00Z',
              'closed_at': null,
              'status': 'open',
              'total_students': 32,
              'present_count': 28,
              'late_count': 2,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'unrecorded_count': 2,
              'recorded_count': 30,
            },
          ],
          'today_schedules': [
            {
              'id': 'sch-2',
              'class_id': 'cls-2',
              'class_name': 'XI IPA 2',
              'teacher_id': 'tch-1',
              'teacher_name': 'Ibu Sari Wulandari, S.Pd',
              'subject_name': 'Basis Data Lanjut',
              'day_of_week': 1,
              'start_time': '09:45:00',
              'end_time': '11:15:00',
              'late_tolerance_minutes': 15,
            },
          ],
        };
      }
      if (options.path == '/leave-requests') {
        return const <dynamic>[];
      }
      return <String, dynamic>{};
    });

    const teacher = UserProfile(
      id: 'tch-1',
      name: 'Ibu Sari Wulandari, S.Pd',
      email: 'sari.wulandari@sekolah.sch.id',
      role: 'teacher',
      nip: '198901012015032001',
      hasKioskPin: true,
    );

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: HomeScreen(apiClient: apiClient, initialUser: teacher),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Ibu Sari Wulandari, S.Pd'), findsOneWidget);
    expect(find.text('88%'), findsOneWidget);
    expect(find.text('Senin'), findsOneWidget);
    expect(find.text('Sabtu'), findsOneWidget);
    expect(find.text('+ Buka Sesi Presensi Baru'), findsOneWidget);

    await tester.scrollUntilVisible(
      find.text('Pemrograman Mobile'),
      150,
      scrollable: find.byType(Scrollable).first,
    );
    expect(find.text('Pemrograman Mobile'), findsOneWidget);
    expect(find.text('AKTIF'), findsAtLeastNWidgets(1));

    await tester.scrollUntilVisible(
      find.text('Basis Data Lanjut'),
      200,
      scrollable: find.byType(Scrollable).first,
    );
    expect(find.text('Basis Data Lanjut'), findsOneWidget);
    expect(find.text('BELUM'), findsOneWidget);
  });

  testWidgets('SessionDetailScreen renders CTA, student WA indicators, and actions', (
    WidgetTester tester,
  ) async {
    final apiClient = _createStubApiClient((options) {
      if (options.path == '/sessions/sess-1') {
        return {
          'id': 'sess-1',
          'class_id': 'cls-1',
          'class_name': 'XI IPA 1',
          'teacher_id': 'tch-1',
          'teacher_name': 'Ibu Sari Wulandari, S.Pd',
          'schedule_id': 'sch-1',
          'subject_name': 'Pemrograman Mobile',
          'session_type': 'subject',
          'session_date': '2026-11-23',
          'expected_start_time': '07:30:00',
          'late_tolerance_minutes': 15,
          'opened_at': '2026-11-23T00:25:00Z',
          'closed_at': null,
          'status': 'open',
          'total_students': 2,
          'present_count': 1,
          'late_count': 0,
          'permit_count': 0,
          'sick_count': 0,
          'absent_count': 0,
          'unrecorded_count': 1,
          'recorded_count': 1,
          'summary': {
            'total_students': 2,
            'present_count': 1,
            'late_count': 0,
            'permit_count': 0,
            'sick_count': 0,
            'absent_count': 0,
            'unrecorded_count': 1,
            'recorded_count': 1,
          },
          'students': [
            {
              'student_id': 'stu-1',
              'nis': '24781025',
              'student_name': 'Rubby Ibnu Anantara',
              'class_id': 'cls-1',
              'class_name': 'XI IPA 1',
              'parent_phone_wa': '6281279001234',
              'attendance_id': 'att-1',
              'status': 'present',
              'verification_method': 'face_kiosk',
              'scanned_at': '2026-11-23T00:26:00Z',
              'similarity_score': 0.89,
              'wa_status': 'sent',
              'wa_notified_at': '2026-11-23T00:26:02Z',
            },
            {
              'student_id': 'stu-2',
              'nis': '24781007',
              'student_name': 'Deni Prawira',
              'class_id': 'cls-1',
              'class_name': 'XI IPA 1',
              'parent_phone_wa': '6281279001235',
              'attendance_id': null,
              'status': 'unrecorded',
              'verification_method': null,
              'scanned_at': null,
              'similarity_score': null,
              'wa_status': null,
              'wa_notified_at': null,
            },
          ],
        };
      }
      return <String, dynamic>{};
    });

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: SessionDetailScreen(apiClient: apiClient, sessionId: 'sess-1'),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Mulai Scan Wajah →'), findsNothing);
    expect(find.text('Deni Prawira'), findsOneWidget);
    expect(find.text('Input Manual'), findsOneWidget);
    expect(find.text('Tutup Sesi Kelas'), findsOneWidget);

    await tester.scrollUntilVisible(
      find.text('Rubby Ibnu Anantara'),
      200,
      scrollable: find.byType(Scrollable).first,
    );
    expect(find.text('Rubby Ibnu Anantara'), findsOneWidget);
    expect(find.text('WA Ortu ✓'), findsOneWidget);
  });

  testWidgets('LoginScreen server config dialog opens, updates URL, and disposes cleanly', (
    WidgetTester tester,
  ) async {
    final apiClient = ApiClient(storage: MemoryKeyValueStorage());

    await tester.pumpWidget(SmartSchoolGuruApp(apiClient: apiClient));
    await tester.pumpAndSettle();

    final serverBtn = find.textContaining('Server: ');
    await tester.ensureVisible(serverBtn);
    await tester.tap(serverBtn);
    await tester.pumpAndSettle();

    expect(find.text('Alamat Server Backend'), findsOneWidget);

    await tester.enterText(
      find.byType(TextField).last,
      'http://192.168.1.50:8000/api/v1',
    );
    await tester.tap(find.text('Simpan'));
    await tester.pumpAndSettle();

    expect(apiClient.baseUrl, 'http://192.168.1.50:8000/api/v1');
    expect(tester.takeException(), isNull);

    // Wait for SnackBar to disappear before tapping the bottom server button again
    await tester.pump(const Duration(seconds: 5));
    await tester.pumpAndSettle();

    // Re-open and cancel dialog to verify cancel disposal path is also clean
    final serverBtnAgain = find.textContaining('Server: ');
    await tester.ensureVisible(serverBtnAgain);
    await tester.tap(serverBtnAgain);
    await tester.pumpAndSettle();
    await tester.tap(find.text('Batal'));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
  });

  testWidgets('CreateSessionDialog handles empty classes safely', (
    WidgetTester tester,
  ) async {
    const teacher = UserProfile(
      id: 'tch-1',
      name: 'Ibu Sari Wulandari, S.Pd',
      email: 'sari.wulandari@sekolah.sch.id',
      role: 'teacher',
      nip: '198901012015032001',
      hasKioskPin: true,
    );

    final emptyClassesApi = _createStubApiClient((options) {
      if (options.path == '/teacher/dashboard') {
        return {
          'teacher_name': teacher.name,
          'today_date': '2026-11-23',
          'stats': {
            'present_rate': 0.0,
            'present_count': 0,
            'late_count': 0,
            'pending_leaves_count': 0,
          },
          'sessions': const <dynamic>[],
          'today_schedules': const <dynamic>[],
        };
      }
      if (options.path == '/classes' || options.path == '/leave-requests') {
        return const <dynamic>[];
      }
      return <String, dynamic>{};
    });

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: HomeScreen(apiClient: emptyClassesApi, initialUser: teacher),
      ),
    );
    await tester.pumpAndSettle();

    await tester.tap(find.text('+ Buka Sesi Presensi Baru'));
    await tester.pumpAndSettle();

    expect(find.text('Buka Sesi Presensi Baru'), findsOneWidget);
    expect(
      find.textContaining('Belum ada data kelas tersedia'),
      findsOneWidget,
    );
    final openButton = tester.widget<ElevatedButton>(
      find.widgetWithText(ElevatedButton, 'Buka Sesi'),
    );
    expect(openButton.onPressed, isNull);
    expect(tester.takeException(), isNull);
  });

  testWidgets('CreateSessionDialog handles unmatched preset schedule safely', (
    WidgetTester tester,
  ) async {
    const teacher = UserProfile(
      id: 'tch-1',
      name: 'Ibu Sari Wulandari, S.Pd',
      email: 'sari.wulandari@sekolah.sch.id',
      role: 'teacher',
      nip: '198901012015032001',
      hasKioskPin: true,
    );

    final unmatchedPresetApi = _createStubApiClient((options) {
      if (options.path == '/teacher/dashboard') {
        return {
          'teacher_name': teacher.name,
          'today_date': '2026-11-23',
          'stats': {
            'present_rate': 0.0,
            'present_count': 0,
            'late_count': 0,
            'pending_leaves_count': 0,
          },
          'sessions': const <dynamic>[],
          'today_schedules': [
            {
              'id': 'sch-missing-cls',
              'class_id': 'cls-deleted',
              'class_name': 'Kelas Terhapus',
              'teacher_id': 'tch-1',
              'teacher_name': teacher.name,
              'subject_name': 'Fisika',
              'day_of_week': 1,
              'start_time': '08:00:00',
              'end_time': '09:30:00',
              'late_tolerance_minutes': 10,
            },
          ],
        };
      }
      if (options.path == '/classes') {
        return [
          {
            'id': 'cls-real',
            'name': 'XI IPA 1',
            'homeroom_teacher_id': 'tch-1',
            'homeroom_teacher_name': teacher.name,
            'student_count': 30,
            'created_at': '2026-11-23T00:00:00Z',
          },
        ];
      }
      if (options.path == '/leave-requests') {
        return const <dynamic>[];
      }
      return <String, dynamic>{};
    });

    await tester.pumpWidget(
      MaterialApp(
        theme: AppTheme.light(),
        home: HomeScreen(apiClient: unmatchedPresetApi, initialUser: teacher),
      ),
    );
    await tester.pumpAndSettle();

    await tester.scrollUntilVisible(
      find.text('Buka Sesi'),
      200,
      scrollable: find.byType(Scrollable).first,
    );
    await tester.ensureVisible(find.text('Buka Sesi'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Buka Sesi'));
    await tester.pumpAndSettle();

    expect(find.text('Buka Sesi Presensi Baru'), findsOneWidget);
    expect(find.text('XI IPA 1 (30 siswa)'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets(
    'LoginScreen logs out and clears token when updateKioskPin fails right after login',
    (WidgetTester tester) async {
      final storage = MemoryKeyValueStorage();
      final dio = Dio(BaseOptions(baseUrl: 'http://localhost:8000/api/v1'));
      dio.httpClientAdapter = _StatusStubHttpAdapter((options) {
        if (options.path == '/auth/login') {
          return (
            statusCode: 200,
            body: {
              'access_token': 'temp-jwt-token',
              'token_type': 'bearer',
              'user': {
                'id': 'tch-1',
                'name': 'Ibu Sari Wulandari, S.Pd',
                'email': 'sari.wulandari@sekolah.sch.id',
                'role': 'teacher',
                'nip': '198901012015032001',
                'has_kiosk_pin': false,
              },
            },
          );
        }
        if (options.path == '/auth/kiosk-pin') {
          return (
            statusCode: 500,
            body: {'detail': 'Gagal menyimpan PIN Kiosk pada server.'},
          );
        }
        return (statusCode: 200, body: <String, dynamic>{});
      });

      final apiClient = ApiClient(
        baseUrl: 'http://localhost:8000/api/v1',
        dio: dio,
        storage: storage,
      );

      await tester.pumpWidget(SmartSchoolGuruApp(apiClient: apiClient));
      await tester.pumpAndSettle();

      await tester.tap(find.text('Isi Akun Contoh'));
      await tester.pump();
      // Demo autofill sengaja tidak mengisi PIN; guru mengisi PIN untuk login pertama
      final pinField = find.widgetWithText(
        TextFormField,
        'PIN Guru 4–6 Digit (Opsional)',
      );
      await tester.enterText(pinField, '1234');
      await tester.pump();
      await tester.tap(find.text('Masuk ke Beranda Guru'));
      await tester.pumpAndSettle();

      expect(find.text('Gagal menyimpan PIN Kiosk pada server.'), findsOneWidget);
      expect(find.text('Login Akun Guru'), findsOneWidget);
      expect(apiClient.accessToken, isNull);
      expect(apiClient.currentUser, isNull);
      expect(await storage.read('smartschool_guru_token'), isNull);
    },
  );

  test(
    'parseNullableDateTime memperlakukan timestamp ISO naive sebagai UTC (+7 jam di WIB)',
    () {
      final naiveT = parseNullableDateTime('2026-11-23T00:25:00');
      final naiveSpace = parseNullableDateTime('2026-11-23 00:25:00.500000');
      final utcZ = parseNullableDateTime('2026-11-23T00:25:00Z');
      final wibOffset = parseNullableDateTime('2026-11-23T07:25:00+07:00');

      expect(naiveT, isNotNull);
      expect(naiveT!.isUtc, isTrue);
      expect(AppFormatters.formatWibTime(naiveT), '07:25 WIB');
      expect(AppFormatters.formatWibTime(naiveSpace), '07:25 WIB');
      expect(AppFormatters.formatWibTime(utcZ), '07:25 WIB');
      expect(AppFormatters.formatWibTime(wibOffset), '07:25 WIB');
    },
  );

  test(
    'ApiClient memvalidasi URL server, resolveAssetUrl case-insensitive, dan menahan onUnauthorized saat loadSavedSession',
    () async {
      final validNoPrefix =
          ApiClient.validateAndNormalizeBaseUrl('http://192.168.1.50:8000/');
      expect(validNoPrefix.error, isNull);
      expect(validNoPrefix.url, 'http://192.168.1.50:8000/api/v1');

      final invalidScheme =
          ApiClient.validateAndNormalizeBaseUrl('ftp://192.168.1.50:8000');
      expect(invalidScheme.url, isNull);
      expect(invalidScheme.error, isNotNull);

      final invalidHost = ApiClient.validateAndNormalizeBaseUrl('http://');
      expect(invalidHost.url, isNull);

      var unauthorizedCount = 0;
      final storage = MemoryKeyValueStorage();
      final dio = Dio(BaseOptions(baseUrl: 'http://localhost:8000/api/v1'));
      dio.httpClientAdapter = _StatusStubHttpAdapter((options) {
        if (options.path == '/auth/me') {
          return (statusCode: 401, body: {'detail': 'Token kedaluwarsa'});
        }
        return (statusCode: 200, body: <String, dynamic>{});
      });

      final apiClient = ApiClient(
        baseUrl: 'http://localhost:8000/api/v1',
        dio: dio,
        storage: storage,
        onUnauthorized: () => unauthorizedCount += 1,
      );

      expect(
        apiClient.resolveAssetUrl('  HTTPS://cdn.example.com/a.jpg  '),
        'HTTPS://cdn.example.com/a.jpg',
      );
      expect(
        apiClient.resolveAssetUrl(' /uploads/leaves/doc.jpg '),
        'http://localhost:8000/uploads/leaves/doc.jpg',
      );

      await apiClient.saveSession(
        'expired-token',
        const UserProfile(
          id: 'tch-1',
          name: 'Ibu Sari',
          email: 'sari@sekolah.sch.id',
          role: 'teacher',
          nip: null,
          hasKioskPin: true,
        ),
      );
      final restored = await apiClient.loadSavedSession();
      expect(restored, isNull);
      expect(unauthorizedCount, 0);
      expect(apiClient.accessToken, isNull);
    },
  );

  testWidgets(
    'LoginScreen tidak menimpa PIN lama saat hasKioskPin == true meskipun field PIN diisi',
    (WidgetTester tester) async {
      var updatePinCalled = false;
      final storage = MemoryKeyValueStorage();
      final dio = Dio(BaseOptions(baseUrl: 'http://localhost:8000/api/v1'));
      dio.httpClientAdapter = _StatusStubHttpAdapter((options) {
        if (options.path == '/auth/login') {
          return (
            statusCode: 200,
            body: {
              'access_token': 'valid-jwt-token',
              'token_type': 'bearer',
              'user': {
                'id': 'tch-1',
                'name': 'Ibu Sari Wulandari, S.Pd',
                'email': 'sari.wulandari@sekolah.sch.id',
                'role': 'teacher',
                'nip': '198901012015032001',
                'has_kiosk_pin': true,
              },
            },
          );
        }
        if (options.path == '/auth/kiosk-pin') {
          updatePinCalled = true;
          return (statusCode: 403, body: {'detail': 'PIN Kiosk lama wajib diisi.'});
        }
        if (options.path == '/teacher/dashboard') {
          return (
            statusCode: 200,
            body: {
              'teacher_name': 'Ibu Sari Wulandari, S.Pd',
              'today_date': '2026-11-23',
              'stats': {
                'present_rate': 0.0,
                'present_count': 0,
                'late_count': 0,
                'pending_leaves_count': 0,
              },
              'sessions': const <dynamic>[],
              'today_schedules': const <dynamic>[],
            },
          );
        }
        if (options.path == '/leave-requests') {
          return (statusCode: 200, body: const <dynamic>[]);
        }
        return (statusCode: 200, body: <String, dynamic>{});
      });

      final apiClient = ApiClient(
        baseUrl: 'http://localhost:8000/api/v1',
        dio: dio,
        storage: storage,
      );

      await tester.pumpWidget(SmartSchoolGuruApp(apiClient: apiClient));
      await tester.pumpAndSettle();

      await tester.tap(find.text('Isi Akun Contoh'));
      await tester.pump();

      // Pastikan demo autofill tidak mengisi PIN, lalu isi PIN secara manual untuk menguji guard
      final pinFieldFinder = find.widgetWithText(
        TextFormField,
        'PIN Guru 4–6 Digit (Opsional)',
      );
      expect(tester.widget<TextFormField>(pinFieldFinder).controller!.text, isEmpty);
      await tester.enterText(pinFieldFinder, '9876');
      await tester.pump();

      await tester.tap(find.text('Masuk ke Beranda Guru'));
      await tester.pumpAndSettle();

      expect(updatePinCalled, isFalse);
      expect(find.text('Ibu Sari Wulandari, S.Pd'), findsOneWidget);
    },
  );

  testWidgets(
    'SessionDetailScreen memblokir Mode Kiosk saat hasKioskPin == false dan menampilkan dialog Atur PIN Kiosk Terlebih Dahulu',
    (WidgetTester tester) async {
      var kioskLaunched = false;
      String? savedPin;

      final apiClient = _createStubApiClient((options) {
        if (options.path == '/sessions/sess-1') {
          return {
            'id': 'sess-1',
            'class_id': null,
            'class_name': null,
            'teacher_id': 'tch-1',
            'teacher_name': 'Ibu Sari',
            'schedule_id': null,
            'subject_name': null,
            'session_type': 'gate_in',
            'session_date': '2026-11-23',
            'expected_start_time': '07:30:00',
            'late_tolerance_minutes': 15,
            'opened_at': '2026-11-23T00:25:00Z',
            'closed_at': null,
            'status': 'open',
            'total_students': 1,
            'present_count': 0,
            'late_count': 0,
            'permit_count': 0,
            'sick_count': 0,
            'absent_count': 0,
            'unrecorded_count': 1,
            'recorded_count': 0,
            'summary': {
              'total_students': 1,
              'present_count': 0,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'unrecorded_count': 1,
              'recorded_count': 0,
            },
            'students': const <dynamic>[],
          };
        }
        if (options.path == '/auth/kiosk-pin' && options.method == 'PUT') {
          final body = options.data as Map<String, dynamic>;
          savedPin = body['pin'] as String?;
          return {'message': 'PIN Kiosk berhasil disimpan.', 'has_kiosk_pin': true};
        }
        return <String, dynamic>{};
      });

      await apiClient.saveSession(
        'jwt-token',
        const UserProfile(
          id: 'tch-1',
          name: 'Ibu Sari',
          email: 'sari@sekolah.sch.id',
          role: 'teacher',
          nip: null,
          hasKioskPin: false,
        ),
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.light(),
          home: SessionDetailScreen(
            apiClient: apiClient,
            sessionId: 'sess-1',
            kioskScannerBuilder: (ctx, session, onChanged) {
              kioskLaunched = true;
              return const Scaffold(body: Text('DUMMY KIOSK SCREEN'));
            },
          ),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Mulai Scan Wajah →'));
      await tester.pumpAndSettle();

      expect(kioskLaunched, isFalse);
      expect(find.text('Atur PIN Guru Terlebih Dahulu'), findsOneWidget);

      await tester.enterText(
        find.byKey(const Key('setup_kiosk_pin_field')),
        '4321',
      );
      await tester.enterText(
        find.byKey(const Key('setup_kiosk_pin_confirm_field')),
        '4321',
      );
      await tester.tap(find.byKey(const Key('setup_kiosk_pin_save_button')));
      await tester.pumpAndSettle();

      expect(savedPin, '4321');
      expect(apiClient.currentUser?.hasKioskPin, isTrue);
      expect(kioskLaunched, isTrue);
      expect(find.text('DUMMY KIOSK SCREEN'), findsOneWidget);
    },
  );

  testWidgets(
    'SessionDetailScreen Gerbang Umum mengambil GET /students untuk picker pencarian, menampilkan waktu + metode verifikasi, dan filter WA Gagal',
    (WidgetTester tester) async {
      var fetchedStudents = false;
      String? manualSubmittedStudentId;

      final apiClient = _createStubApiClient((options) {
        if (options.path == '/sessions/sess-gate') {
          return {
            'id': 'sess-gate',
            'class_id': null,
            'class_name': null,
            'teacher_id': 'tch-1',
            'teacher_name': 'Ibu Sari',
            'schedule_id': null,
            'subject_name': null,
            'session_type': 'gate_in',
            'session_date': '2026-11-23',
            'expected_start_time': '07:00:00',
            'late_tolerance_minutes': 15,
            'opened_at': '2026-11-23T00:00:00Z',
            'closed_at': null,
            'status': 'open',
            'summary': {
              'total_students': 2,
              'present_count': 1,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'unrecorded_count': 1,
              'recorded_count': 1,
            },
            'students': [
              {
                'student_id': 'stu-1',
                'nis': '24781025',
                'student_name': 'Rubby Ibnu Anantara',
                'class_id': 'cls-1',
                'class_name': 'XI IPA 1',
                'parent_phone_wa': '6281279001234',
                'attendance_id': 'att-1',
                'status': 'present',
                'verification_method': 'face_kiosk',
                'scanned_at': '2026-11-23T00:26:00Z',
                'similarity_score': 0.9,
                'wa_status': 'failed',
                'wa_notified_at': null,
              },
            ],
          };
        }
        if (options.path == '/students') {
          fetchedStudents = true;
          return [
            {
              'id': 'stu-1',
              'nis': '24781025',
              'name': 'Rubby Ibnu Anantara',
              'class_id': 'cls-1',
              'class_name': 'XI IPA 1',
              'parent_id': 'par-1',
              'parent_name': 'Bapak Ibnu',
              'parent_phone_wa': '6281279001234',
              'is_active': true,
              'face_count': 3,
              'created_at': '2026-11-01T00:00:00Z',
            },
            {
              'id': 'stu-2',
              'nis': '24781099',
              'name': 'Zahra Kartika',
              'class_id': 'cls-2',
              'class_name': 'XII IPA 2',
              'parent_id': 'par-2',
              'parent_name': 'Ibu Kartika',
              'parent_phone_wa': '6281279009999',
              'is_active': true,
              'face_count': 2,
              'created_at': '2026-11-01T00:00:00Z',
            },
          ];
        }
        if (options.path == '/attendance/manual') {
          final body = options.data as Map<String, dynamic>;
          manualSubmittedStudentId = body['student_id'] as String?;
          return {
            'attendance_id': 'att-2',
            'session_id': 'sess-gate',
            'student_id': 'stu-2',
            'student_name': 'Zahra Kartika',
            'nis': '24781099',
            'class_name': 'XII IPA 2',
            'status': 'present',
            'verification_method': 'manual_teacher',
            'scanned_at': '2026-11-23T00:35:00Z',
            'wa_status': 'sent',
            'wa_notified_at': '2026-11-23T00:35:01Z',
            'message': 'Presensi manual untuk Zahra Kartika berhasil disimpan.',
          };
        }
        return <String, dynamic>{};
      });

      await apiClient.saveSession(
        'jwt-token',
        const UserProfile(
          id: 'tch-1',
          name: 'Ibu Sari',
          email: 'sari@sekolah.sch.id',
          role: 'teacher',
          nip: null,
          hasKioskPin: true,
        ),
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.light(),
          home: SessionDetailScreen(
            apiClient: apiClient,
            sessionId: 'sess-gate',
            pinPromptBuilder: (
              ctx, {
              required title,
              required subtitle,
              required confirmLabel,
            }) async => '1234',
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Menampilkan waktu scan WIB sekaligus metode verifikasi Scan Wajah & chip WA Gagal
      expect(find.textContaining('07:26 WIB • Scan Wajah'), findsOneWidget);
      expect(find.textContaining('WA Gagal (1)'), findsOneWidget);
      expect(find.text('Tutup Sesi Gerbang'), findsOneWidget);

      await tester.tap(find.text('Input Manual (PIN)'));
      await tester.pumpAndSettle();

      expect(fetchedStudents, isTrue);
      expect(find.byKey(const Key('manual_student_search_field')), findsOneWidget);

      await tester.enterText(
        find.byKey(const Key('manual_student_search_field')),
        'Zahra',
      );
      await tester.pumpAndSettle();
      await tester.tap(find.text('Zahra Kartika'));
      await tester.pumpAndSettle();
      await tester.tap(find.text('Simpan Presensi'));
      await tester.pumpAndSettle();

      expect(manualSubmittedStudentId, 'stu-2');
    },
  );

  testWidgets(
    'ProfilePinTab meminta PIN Kiosk Lama dan Konfirmasi PIN Baru serta mengirim current_pin saat memperbarui PIN',
    (WidgetTester tester) async {
      Map<String, dynamic>? sentPayload;

      final apiClient = _createStubApiClient((options) {
        if (options.path == '/teacher/dashboard') {
          return {
            'teacher_name': 'Ibu Sari',
            'today_date': '2026-11-23',
            'stats': {
              'present_rate': 0.0,
              'present_count': 0,
              'late_count': 0,
              'pending_leaves_count': 0,
            },
            'sessions': const <dynamic>[],
            'today_schedules': const <dynamic>[],
          };
        }
        if (options.path == '/leave-requests') {
          return const <dynamic>[];
        }
        if (options.path == '/auth/kiosk-pin' && options.method == 'PUT') {
          sentPayload = Map<String, dynamic>.from(
            options.data as Map<String, dynamic>,
          );
          return {'message': 'PIN Kiosk berhasil disimpan.', 'has_kiosk_pin': true};
        }
        return <String, dynamic>{};
      });

      const teacher = UserProfile(
        id: 'tch-1',
        name: 'Ibu Sari',
        email: 'sari@sekolah.sch.id',
        role: 'teacher',
        nip: '198901012015032001',
        hasKioskPin: true,
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.light(),
          home: HomeScreen(apiClient: apiClient, initialUser: teacher),
        ),
      );
      await tester.pumpAndSettle();

      await tester.tap(find.text('Profil & PIN'));
      await tester.pumpAndSettle();

      expect(find.byKey(const Key('profile_current_pin_field')), findsOneWidget);
      expect(find.byKey(const Key('profile_new_pin_field')), findsOneWidget);
      expect(find.byKey(const Key('profile_confirm_pin_field')), findsOneWidget);

      await tester.enterText(
        find.byKey(const Key('profile_current_pin_field')),
        '1234',
      );
      await tester.enterText(
        find.byKey(const Key('profile_new_pin_field')),
        '5678',
      );
      await tester.enterText(
        find.byKey(const Key('profile_confirm_pin_field')),
        '5678',
      );
      await tester.tap(find.text('Perbarui PIN Guru'));
      await tester.pumpAndSettle();

      expect(sentPayload, {'pin': '5678', 'current_pin': '1234'});
    },
  );

  testWidgets(
    'HomeScreen day filter sends day_of_week, displays holiday banner and shared gate card, and pushes closed sessions to bottom',
    (WidgetTester tester) async {
      final requestedDays = <int?>[];

      final apiClient = _createStubApiClient((options) {
        if (options.path == '/teacher/dashboard') {
          final dow = options.queryParameters['day_of_week'] as int?;
          requestedDays.add(dow);
          final selected = dow ?? 1;
          return {
            'teacher_name': 'Ibu Sari',
            'today_date': '2026-11-23',
            'school_active_days': [1, 2, 3, 4, 5, 6],
            'selected_day_of_week': selected,
            'selected_date': selected == 2 ? '2026-11-24' : '2026-11-23',
            'is_holiday': selected == 2,
            'holiday_title': selected == 2 ? 'Hari Guru Nasional' : null,
            'gate_in_open_now': true,
            'gate_in_window_text': '05:00 - 08:00 WIB',
            'gate_in_session': {
              'id': 'sess-gate-shared',
              'class_id': null,
              'class_name': null,
              'teacher_id': 'tch-2',
              'teacher_name': 'Pak Budi Piket',
              'schedule_id': null,
              'subject_name': null,
              'session_type': 'gate_in',
              'session_date': '2026-11-23',
              'expected_start_time': '05:00:00',
              'late_tolerance_minutes': 0,
              'opened_at': '2026-11-23T00:00:00Z',
              'closed_at': null,
              'status': 'open',
              'total_students': 10,
              'present_count': 5,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'unrecorded_count': 5,
              'recorded_count': 5,
            },
            'stats': {
              'present_rate': 80.0,
              'present_count': 8,
              'late_count': 0,
              'pending_leaves_count': 0,
            },
            'sessions': [
              {
                'id': 'sess-closed-early',
                'class_id': 'cls-1',
                'class_name': 'XI IPA 1',
                'teacher_id': 'tch-1',
                'teacher_name': 'Ibu Sari',
                'schedule_id': 'sch-closed',
                'subject_name': 'Fisika Selesai',
                'session_type': 'subject',
                'session_date': '2026-11-23',
                'expected_start_time': '07:00:00',
                'late_tolerance_minutes': 15,
                'opened_at': '2026-11-23T00:00:00Z',
                'closed_at': '2026-11-23T01:30:00Z',
                'status': 'closed',
                'total_students': 20,
                'present_count': 19,
                'late_count': 1,
                'permit_count': 0,
                'sick_count': 0,
                'absent_count': 0,
                'unrecorded_count': 0,
                'recorded_count': 20,
              },
            ],
            'today_schedules': selected == 2
                ? const <dynamic>[]
                : [
                    {
                      'id': 'sch-openable',
                      'class_id': 'cls-1',
                      'class_name': 'XI IPA 1',
                      'teacher_id': 'tch-1',
                      'teacher_name': 'Ibu Sari',
                      'subject_name': 'Matematika Aktif',
                      'day_of_week': 1,
                      'start_time': '09:00:00',
                      'end_time': '10:30:00',
                      'late_tolerance_minutes': 15,
                      'can_open_now': true,
                    },
                  ],
          };
        }
        return <String, dynamic>{};
      });

      const teacher = UserProfile(
        id: 'tch-1',
        name: 'Ibu Sari',
        email: 'sari@sekolah.sch.id',
        role: 'teacher',
        nip: null,
        hasKioskPin: true,
      );

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.light(),
          home: HomeScreen(apiClient: apiClient, initialUser: teacher),
        ),
      );
      await tester.pumpAndSettle();

      expect(find.text('Absen Gerbang Masuk Pagi'), findsOneWidget);
      expect(find.textContaining('Pak Budi Piket'), findsOneWidget);
      expect(find.text('Verifikasi Izin'), findsNothing);

      await tester.scrollUntilVisible(
        find.text('Sesi Selesai (Terkunci)'),
        150,
        scrollable: find.byType(Scrollable).first,
      );
      expect(find.text('Fisika Selesai'), findsOneWidget);
      expect(find.text('SELESAI'), findsOneWidget);

      await tester.scrollUntilVisible(
        find.text('Selasa'),
        -200,
        scrollable: find.byType(Scrollable).first,
      );
      await tester.tap(find.text('Selasa'));
      await tester.pumpAndSettle();

      expect(requestedDays.contains(2), isTrue);
      expect(find.text('Hari Libur: Hari Guru Nasional'), findsOneWidget);
    },
  );

  testWidgets(
    'SessionDetailScreen subject 1-tap attendance submits without PIN and closed session submits unlock request',
    (WidgetTester tester) async {
      var sessionStatus = 'open';
      Map<String, dynamic>? manualBody;
      Map<String, dynamic>? unlockBody;

      final apiClient = _createStubApiClient((options) {
        if (options.path == '/sessions/sess-subj' && options.method == 'GET') {
          return {
            'id': 'sess-subj',
            'class_id': 'cls-1',
            'class_name': 'XI IPA 1',
            'teacher_id': 'tch-1',
            'teacher_name': 'Ibu Sari',
            'schedule_id': 'sch-1',
            'subject_name': 'Bahasa Indonesia',
            'session_type': 'subject',
            'session_date': '2026-11-23',
            'expected_start_time': '08:00:00',
            'late_tolerance_minutes': 15,
            'opened_at': '2026-11-23T01:00:00Z',
            'closed_at': sessionStatus == 'closed' ? '2026-11-23T02:30:00Z' : null,
            'status': sessionStatus,
            'summary': {
              'total_students': 1,
              'present_count': manualBody != null ? 1 : 0,
              'late_count': 0,
              'permit_count': 0,
              'sick_count': 0,
              'absent_count': 0,
              'unrecorded_count': manualBody != null ? 0 : 1,
              'recorded_count': manualBody != null ? 1 : 0,
            },
            'students': [
              {
                'student_id': 'stu-1',
                'nis': '24781025',
                'student_name': 'Rubby Ibnu',
                'class_id': 'cls-1',
                'class_name': 'XI IPA 1',
                'parent_phone_wa': '6281279001234',
                'attendance_id': manualBody != null ? 'att-1' : null,
                'status': manualBody != null ? 'present' : 'unrecorded',
                'verification_method': manualBody != null ? 'manual_teacher' : null,
                'scanned_at': null,
                'similarity_score': null,
                'wa_status': manualBody != null ? 'sent' : null,
                'wa_notified_at': null,
              },
            ],
          };
        }
        if (options.path == '/leave-requests') {
          return const <dynamic>[];
        }
        if (options.path == '/attendance/manual' && options.method == 'POST') {
          manualBody = Map<String, dynamic>.from(
            options.data as Map<String, dynamic>,
          );
          return {
            'attendance_id': 'att-1',
            'session_id': 'sess-subj',
            'student_id': 'stu-1',
            'student_name': 'Rubby Ibnu',
            'nis': '24781025',
            'class_name': 'XI IPA 1',
            'status': 'present',
            'verification_method': 'manual_teacher',
            'scanned_at': null,
            'wa_status': 'sent',
            'wa_notified_at': null,
            'message': 'Presensi tercatat.',
          };
        }
        if (options.path == '/teacher/unlock-requests' &&
            options.method == 'POST') {
          unlockBody = Map<String, dynamic>.from(
            options.data as Map<String, dynamic>,
          );
          return {
            'id': 'req-1',
            'session_id': 'sess-subj',
            'schedule_id': 'sch-1',
            'class_name': 'XI IPA 1',
            'subject_name': 'Bahasa Indonesia',
            'session_date': '2026-11-23',
            'teacher_id': 'tch-1',
            'teacher_name': 'Ibu Sari',
            'reason': unlockBody!['reason'],
            'status': 'pending',
            'created_at': '2026-11-23T03:00:00Z',
          };
        }
        return <String, dynamic>{};
      });

      await tester.pumpWidget(
        MaterialApp(
          theme: AppTheme.light(),
          home: SessionDetailScreen(
            apiClient: apiClient,
            sessionId: 'sess-subj',
          ),
        ),
      );
      await tester.pumpAndSettle();

      // Scroll down past banner & summary strip so student quick-status chips sit clearly above bottomNavigationBar
      final tileHadir = find.widgetWithText(ChoiceChip, 'Hadir').last;
      await tester.drag(find.byType(ListView), const Offset(0, -250));
      await tester.pumpAndSettle();
      await tester.ensureVisible(tileHadir);
      await tester.pumpAndSettle();
      await tester.tap(tileHadir);
      await tester.pumpAndSettle();

      expect(manualBody, isNotNull);
      expect(manualBody!['status'], 'present');
      expect(manualBody!['notify_wa'], isFalse);
      expect(manualBody!.containsKey('kiosk_pin'), isFalse);

      // Tap quick Alfa pill -> notify_wa must be true for issue status
      final tileAlfa = find.widgetWithText(ChoiceChip, 'Alfa').last;
      await tester.ensureVisible(tileAlfa);
      await tester.pumpAndSettle();
      await tester.tap(tileAlfa);
      await tester.pumpAndSettle();

      expect(manualBody!['status'], 'absent');
      expect(manualBody!['notify_wa'], isTrue);

      // Reload as closed session -> Ajukan Buka Kunci ke Admin
      sessionStatus = 'closed';
      await tester.tap(find.byTooltip('Muat Ulang'));
      await tester.pumpAndSettle();

      expect(find.text('Ajukan Buka Kunci ke Admin'), findsOneWidget);
      await tester.tap(find.text('Ajukan Buka Kunci ke Admin'));
      await tester.pumpAndSettle();

      await tester.enterText(
        find.byType(TextField).last,
        'Koneksi kelas sempat terputus',
      );
      await tester.tap(find.text('Kirim Permintaan'));
      await tester.pumpAndSettle();

      expect(unlockBody?['session_id'], 'sess-subj');
      expect(unlockBody?['reason'], 'Koneksi kelas sempat terputus');
    },
  );
}

class _StatusStubHttpAdapter implements HttpClientAdapter {
  _StatusStubHttpAdapter(this.handler);

  final ({int statusCode, dynamic body}) Function(RequestOptions options) handler;

  @override
  void close({bool force = false}) {}

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    final result = handler(options);
    final bytes = utf8.encode(jsonEncode(result.body));
    return ResponseBody.fromBytes(
      bytes,
      result.statusCode,
      headers: {
        Headers.contentTypeHeader: [Headers.jsonContentType],
      },
    );
  }
}
