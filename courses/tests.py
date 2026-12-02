import base64
import json
import shutil
import tempfile
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import LoginEvent, User
from courses.models import Course, Enrollment, Lesson, LessonResource
from exams.models import Attempt, Quiz

TMP_MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP_MEDIA, ignore_errors=True)

    def setUp(self):
        self.teacher = User.objects.create_user('t', password='pw', role=User.Role.TEACHER)
        self.student = User.objects.create_user('s', password='pw', role=User.Role.STUDENT, first_name='ส')
        self.course = Course.objects.create(
            teacher=self.teacher, title='หน่วยที่ 1 ทดสอบ',
            competency='อธิบายคลาสได้\n- เขียนอ็อบเจ็กต์ได้\n',
        )
        self.lesson = Lesson.objects.create(course=self.course, title='บท 1', order=1)
        Enrollment.objects.create(student=self.student, course=self.course)


class CompetencyTests(Base):
    def test_competency_list_strips_bullets_and_blanks(self):
        self.assertEqual(self.course.competency_list, ['อธิบายคลาสได้', 'เขียนอ็อบเจ็กต์ได้'])

    def test_shown_to_teacher_and_student(self):
        self.client.force_login(self.teacher)
        self.assertContains(self.client.get(reverse('courses:course_detail', args=[self.course.pk])), 'เขียนอ็อบเจ็กต์ได้')
        self.client.force_login(self.student)
        self.assertContains(self.client.get(reverse('courses:student_dashboard')), 'เขียนอ็อบเจ็กต์ได้')


class ResourceTests(Base):
    def test_teacher_uploads_and_student_sees_resource(self):
        self.client.force_login(self.teacher)
        url = reverse('courses:lesson_resources', args=[self.lesson.pk])
        f = SimpleUploadedFile('sheet.pdf', b'%PDF-1.4 test', content_type='application/pdf')
        r = self.client.post(url, {'kind': 'activity', 'title': 'ใบกิจกรรม 1', 'file': f})
        self.assertRedirects(r, url)
        res = LessonResource.objects.get()
        self.assertEqual(res.kind, 'activity')

        self.client.force_login(self.student)
        page = self.client.get(reverse('courses:lesson_detail', args=[self.lesson.pk]))
        self.assertContains(page, 'ใบกิจกรรม 1')

    def test_rejects_disallowed_extension(self):
        self.client.force_login(self.teacher)
        f = SimpleUploadedFile('evil.exe', b'MZ')
        self.client.post(reverse('courses:lesson_resources', args=[self.lesson.pk]), {'kind': 'content', 'file': f})
        self.assertEqual(LessonResource.objects.count(), 0)

    def test_student_cannot_manage_and_other_teacher_cannot_delete(self):
        res = LessonResource.objects.create(lesson=self.lesson, kind='content', file='x/y.pdf')
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse('courses:lesson_resources', args=[self.lesson.pk])).status_code, 403)
        other = User.objects.create_user('t2', password='pw', role=User.Role.TEACHER)
        self.client.force_login(other)
        self.assertEqual(self.client.post(reverse('courses:lesson_resource_delete', args=[res.pk])).status_code, 404)
        self.assertTrue(LessonResource.objects.filter(pk=res.pk).exists())


class ChartTests(Base):
    def test_login_is_recorded(self):
        self.assertTrue(self.client.login(username='s', password='pw'))
        self.assertEqual(LoginEvent.objects.filter(user=self.student).count(), 1)

    def test_charts_aggregate_pre_post_and_logins(self):
        pre = Quiz.objects.create(lesson=self.lesson, kind='pretest')
        post = Quiz.objects.create(lesson=self.lesson, kind='retest')
        now = timezone.now()
        Attempt.objects.create(student=self.student, quiz=pre, score=40, submitted_at=now)
        Attempt.objects.create(student=self.student, quiz=post, score=90, submitted_at=now)
        LoginEvent.objects.create(user=self.student)
        self.client.force_login(self.teacher)
        r = self.client.get(reverse('courses:teacher_charts'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['score_chart']['pre'], [40.0])
        self.assertEqual(r.context['score_chart']['post'], [90.0])
        self.assertEqual(r.context['unit_rows'][0]['gain'], 50.0)
        self.assertEqual(sum(r.context['login_chart']['logins']), 1)
        self.assertEqual(r.context['never_logged_in'], 0)

    def test_charts_teacher_only(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse('courses:teacher_charts')).status_code, 403)


class CodeRoomTests(Base):
    def test_page_student_only(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse('courses:code_room')).status_code, 200)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get(reverse('courses:code_room')).status_code, 403)

    def _run(self, payload):
        return self.client.post(reverse('courses:code_run'), json.dumps(payload), content_type='application/json')

    def test_run_proxies_to_judge0(self):
        self.client.force_login(self.student)
        fake = mock.Mock(status_code=200)
        fake.json.return_value = {'status': {'description': 'Accepted'}, 'stdout': base64.b64encode(b'Hello\n').decode(), 'time': '0.1'}
        fake.raise_for_status.return_value = None
        with mock.patch('requests.post', return_value=fake) as post:
            r = self._run({'language': 'java', 'code': 'class Main{}'})
        self.assertEqual(r.json()['stdout'], 'Hello\n')
        self.assertEqual(post.call_args.kwargs['json']['language_id'], 62)

    def test_csharp_with_thai_text_travels_as_base64(self):
        self.client.force_login(self.student)
        self.assertContains(self.client.get(reverse('courses:code_room')), '<option value="csharp">C#</option>')
        fake = mock.Mock(status_code=200)
        fake.json.return_value = {'status': {'description': 'Accepted'}, 'stdout': base64.b64encode('สวัสดี'.encode()).decode()}
        with mock.patch('requests.post', return_value=fake) as post:
            r = self._run({'language': 'csharp', 'code': '// ไทย', 'stdin': 'สมชาย'})
        self.assertEqual(r.json()['stdout'], 'สวัสดี')
        sent = post.call_args.kwargs['json']
        self.assertEqual(sent['language_id'], 51)
        self.assertEqual(base64.b64decode(sent['source_code']).decode(), '// ไทย')
        self.assertEqual(base64.b64decode(sent['stdin']).decode(), 'สมชาย')
        self.assertIn('base64_encoded=true', post.call_args.args[0])

    def test_validation(self):
        self.client.force_login(self.student)
        self.assertEqual(self._run({'language': 'cobol', 'code': 'x'}).status_code, 400)
        self.assertEqual(self._run({'language': 'java', 'code': '  '}).status_code, 400)
        self.assertEqual(self._run({'language': 'java', 'code': 'x' * 20001}).status_code, 400)

    def test_backend_failure_is_reported(self):
        import requests
        self.client.force_login(self.student)
        with mock.patch('requests.post', side_effect=requests.ConnectionError):
            self.assertEqual(self._run({'language': 'python', 'code': 'print(1)'}).status_code, 502)


class RecordedScoreTests(Base):
    def test_recorded_scores_feed_gradebook_row_and_stats(self):
        from courses.models import UnitScore
        from courses.views import _build_student_score_row

        self.student.pretest_score = 12
        self.student.final_posttest_score = 25
        self.student.save()
        UnitScore.objects.create(student=self.student, unit=1, score=7)
        row = _build_student_score_row(User.objects.get(pk=self.student.pk), [self.course])
        self.assertEqual(row['pretest_value'], 12)
        self.assertEqual(row['posttest_value'], 25)
        self.assertEqual(row['invideo_values'], [7, 0, 0, 0, 0, 0])
        self.assertEqual(row['total_score'], 7)
        self.assertEqual(row['percent_value'], round(7 / 60 * 100, 1))

        self.client.force_login(self.teacher)
        page = self.client.get(reverse('courses:assessment_scores'))
        stats = dict(page.context['summary_stats']['columns'])
        self.assertEqual(stats['ก่อนเรียน']['pct'], 40.0)
        self.assertEqual(stats['หลังเรียน']['pct'], round(25 / 30 * 100, 1))
        chart = self.client.get(reverse('courses:teacher_charts')).context['score_chart']
        self.assertEqual(chart['during'][0], 70.0)

    def test_unscored_student_shows_dashes_not_zero_average(self):
        from courses.views import _build_student_score_row
        row = _build_student_score_row(self.student, [self.course])
        self.assertIsNone(row['pretest_score'])
        self.assertEqual(row['average_score'], 0)


class ScoreImportPageTests(Base):
    def _xlsx(self, rows_pre, rows_post):
        import io
        import openpyxl
        wb = openpyxl.Workbook()
        for ws, rows in ((wb.active, rows_pre), (wb.create_sheet(), rows_post)):
            ws.append(['header'])
            for r in rows:
                ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        return SimpleUploadedFile('scores.xlsx', buf.getvalue(), content_type='application/octet-stream')

    def setUp(self):
        super().setUp()
        self.s1 = User.objects.create_user('std01', password='x', role=User.Role.STUDENT, first_name='นาย กขค', last_name='งจฉ')
        Enrollment.objects.create(student=self.s1, course=self.course)

    def test_import_matches_by_number_and_name(self):
        self.client.force_login(self.teacher)
        pre = [[1, 'นาย', 'กขค', 'งจฉ', 12, 7, 6, 10, 10, 7, 8, 48, 80],
               [2, 'นาย', 'คนอื่น', 'ไม่มีในระบบ', 9, 1, 1, 1, 1, 1, 1, 6, 10]]
        post = [[1, 'นาย', 'กขค', 'งจฉ', 25, 7, 6, 10, 10, 7, 8, 48, 80]]
        r = self.client.post(reverse('courses:scores_import'), {'xlsx': self._xlsx(pre, post)})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['result']['updated'], 1)
        self.assertEqual(len(r.context['result']['skipped']), 1)
        self.s1.refresh_from_db()
        self.assertEqual((self.s1.pretest_score, self.s1.final_posttest_score), (12, 25))
        from courses.models import UnitScore
        self.assertEqual(list(UnitScore.objects.filter(student=self.s1).values_list('unit', 'score')),
                         [(1, 7), (2, 6), (3, 10), (4, 10), (5, 7), (6, 8)])

    def test_rejects_out_of_range_and_wrong_file_type(self):
        self.client.force_login(self.teacher)
        pre = [[1, 'นาย', 'กขค', 'งจฉ', 99, 7, 6, 10, 10, 7, 8, 48, 80]]
        r = self.client.post(reverse('courses:scores_import'), {'xlsx': self._xlsx(pre, pre)})
        self.assertEqual(r.context['result']['updated'], 0)
        self.s1.refresh_from_db()
        self.assertIsNone(self.s1.pretest_score)
        bad = SimpleUploadedFile('scores.csv', b'a,b')
        r = self.client.post(reverse('courses:scores_import'), {'xlsx': bad})
        self.assertContains(r, 'กรุณาเลือกไฟล์ .xlsx')

    def test_students_cannot_import(self):
        self.client.force_login(self.student)
        self.assertEqual(self.client.get(reverse('courses:scores_import')).status_code, 403)
        self.assertEqual(self.client.post(reverse('courses:scores_import'), {}).status_code, 403)


class StatsIgnoreUnscoredTests(Base):
    def test_unscored_students_do_not_drag_class_stats(self):
        from courses.models import UnitScore
        scored = User.objects.create_user('std01', password='x', role=User.Role.STUDENT)
        scored.pretest_score = 10
        scored.final_posttest_score = 30
        scored.save()
        UnitScore.objects.create(student=scored, unit=1, score=10)
        Enrollment.objects.create(student=scored, course=self.course)  # self.student is enrolled but unscored
        self.client.force_login(self.teacher)
        page = self.client.get(reverse('courses:assessment_scores'))
        stats = dict(page.context['summary_stats']['columns'])
        self.assertEqual(page.context['summary_stats']['student_count'], 1)
        self.assertEqual(stats['หลังเรียน']['avg'], 30)
        self.assertEqual(stats['1']['avg'], 10)
        self.assertEqual(len(page.context['scores_data']), 2)  # both students still listed in the table


class StudentOrderingTests(Base):
    def test_lists_follow_student_code_with_uncoded_last(self):
        for username, code, first in [('b', '02', 'ก'), ('a', '01', 'ฮ'), ('z', '', 'ก')]:
            u = User.objects.create_user(username, password='x', role=User.Role.STUDENT, student_code=code, first_name=first)
            Enrollment.objects.create(student=u, course=self.course)
        self.client.force_login(self.teacher)
        ordered = [r['student'].username for r in self.client.get(reverse('courses:assessment_scores')).context['scores_data']]
        self.assertEqual(ordered[:2], ['a', 'b'])
        self.assertIn('z', ordered[2:])
        self.assertEqual(self.client.get(reverse('courses:course_roster', args=[self.course.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse('courses:course_report', args=[self.course.pk])).status_code, 200)


class UnattemptedUnitQuizTests(Base):
    def test_student_without_attempt_has_no_unit_score_and_is_not_rated(self):
        from courses.views import _build_student_score_row
        Quiz.objects.create(lesson=self.lesson, kind='posttest')
        row = _build_student_score_row(self.student, [self.course])
        self.assertEqual(row['invideo_scores'], [None] * 6)
        self.client.force_login(self.teacher)
        page = self.client.get(reverse('courses:assessment_scores'))
        self.assertEqual(len(page.context['scores_data']), 1)
        # the only student has no scores at all -> falls back to listing everyone, with zero averages
        self.assertEqual(page.context['summary_stats']['columns'][2][1]['avg'], 0)
