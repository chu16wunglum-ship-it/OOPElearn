"""Course flow: course-wide pretest, per-unit quiz after the video, locked final posttest."""
import shutil
import tempfile
from pathlib import Path

from django.test import TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from courses.models import Course, Enrollment, Lesson, UnitScore

from .models import Attempt, BossBattleResult, Choice, Question, Quiz


def make_quiz(lesson, kind, count):
    quiz = Quiz.objects.create(lesson=lesson, kind=kind)
    for number in range(1, count + 1):
        question = Question.objects.create(quiz=quiz, text=f'{kind} u{lesson.course.unit_number} q{number}', order=number)
        for index in range(4):
            Choice.objects.create(question=question, text=f'c{index}', order=index, is_correct=index == number % 4)
    return quiz


class CourseFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.teacher = User.objects.create_user(username='teacher', role=User.Role.TEACHER)
        cls.student = User.objects.create_user(username='student', role=User.Role.STUDENT)
        cls.lessons = []
        # Created out of order on purpose: exams must follow the unit number.
        for number in (3, 1, 2, 6, 5, 4):
            course = Course.objects.create(teacher=cls.teacher, title=f'หน่วยที่ {number} ทดสอบ')
            lesson = Lesson.objects.create(
                course=course, title=f'บทเรียน {number}', order=1, video_file=f'lesson_videos/{number}.webm',
            )
            Enrollment.objects.create(student=cls.student, course=course)
            cls.lessons.append(lesson)
        cls.lessons.sort(key=lambda lesson: lesson.course.unit_number)
        for lesson in cls.lessons:
            make_quiz(lesson, 'pretest', 5)
            make_quiz(lesson, 'posttest', 10)
            make_quiz(lesson, 'retest', 5)

    def setUp(self):
        self.client.force_login(self.student)

    def url(self, kind, lesson=None):
        return reverse('exams:quiz_take', args=[(lesson or self.lessons[0]).id, kind])

    def correct_answers(self, kind, lessons=None):
        quizzes = Quiz.objects.filter(kind=kind, lesson__in=lessons or self.lessons)
        return {
            f'question_{question.id}': question.choices.get(is_correct=True).id
            for quiz in quizzes for question in quiz.questions.all()
        }

    def take_pretest(self):
        return self.client.post(self.url('pretest'), self.correct_answers('pretest'))

    def watch(self, lesson, position=100):
        return self.client.post(
            reverse('courses:update_video_progress', args=[lesson.id]),
            {'position': position, 'duration': 100}, content_type='application/json',
        )

    def complete_unit(self, lesson):
        self.watch(lesson)
        self.client.post(self.url('posttest', lesson), self.correct_answers('posttest', [lesson]))
        BossBattleResult.objects.create(student=self.student, lesson=lesson, won=True)

    def test_pretest_shows_all_thirty_questions_from_any_unit(self):
        for lesson in (self.lessons[0], self.lessons[4]):
            response = self.client.get(self.url('pretest', lesson))
            self.assertEqual(len(response.context['questions']), 30)
        numbers = [q.quiz.lesson.course.unit_number for q in response.context['questions']]
        self.assertEqual(numbers, sorted(numbers))

    def test_pretest_submission_scores_whole_exam_and_unlocks_every_unit(self):
        last = self.lessons[-1]
        detail = reverse('courses:lesson_detail', args=[last.id])
        self.assertTrue(self.client.get(detail).context['video_locked'])
        self.assertEqual(self.watch(last).status_code, 403)
        response = self.take_pretest()
        self.assertEqual(Attempt.objects.filter(student=self.student, quiz__kind='pretest').count(), 6)
        self.assertContains(self.client.get(response.url), 'ตอบถูก 30 จาก 30 ข้อ')
        self.assertFalse(self.client.get(detail).context['video_locked'])

    def test_unit_quiz_unlocks_after_that_units_video_only(self):
        self.take_pretest()
        lesson = self.lessons[1]
        self.assertEqual(self.client.get(self.url('posttest', lesson)).status_code, 403)
        self.watch(lesson, position=50)
        self.assertEqual(self.client.get(self.url('posttest', lesson)).status_code, 403)
        self.assertTrue(self.watch(lesson, position=95).json()['completed'])
        response = self.client.get(self.url('posttest', lesson))
        self.assertEqual(len(response.context['questions']), 10)

    def test_final_posttest_requires_all_six_units(self):
        self.take_pretest()
        for lesson in self.lessons[:5]:
            self.complete_unit(lesson)
        self.assertEqual(self.client.get(self.url('retest')).status_code, 403)
        self.assertEqual(self.client.post(self.url('retest'), self.correct_answers('retest')).status_code, 403)
        detail = self.client.get(reverse('courses:lesson_detail', args=[self.lessons[0].id]))
        self.assertEqual((detail.context['final']['units_complete'], detail.context['final']['locked']), (5, True))

        self.complete_unit(self.lessons[5])
        response = self.client.get(self.url('retest'))
        self.assertEqual(len(response.context['questions']), 30)
        response = self.client.post(self.url('retest'), self.correct_answers('retest'))
        self.assertContains(self.client.get(response.url), 'ตอบถูก 30 จาก 30 ข้อ')
        self.student.refresh_from_db()
        self.assertEqual(self.student.final_posttest_score, 30)

    def test_missing_final_posttest_is_copied_from_pretest(self):
        Quiz.objects.filter(kind='retest').delete()
        self.take_pretest()
        for lesson in self.lessons:
            self.complete_unit(lesson)
        self.assertEqual(len(self.client.get(self.url('retest')).context['questions']), 30)

    def boss(self, name, lesson, data):
        return self.client.post(reverse(f'exams:boss_battle_{name}', args=[lesson.id]), data, content_type='application/json')

    def test_pretest_and_final_posttest_can_only_be_taken_once(self):
        response = self.take_pretest()
        result = response.url
        again = self.client.post(self.url('pretest'), {})
        self.assertEqual(again.status_code, 302)
        self.assertContains(self.client.get(again.url), 'ตอบถูก 30 จาก 30 ข้อ')
        for lesson in self.lessons:
            self.complete_unit(lesson)
        self.client.post(self.url('retest'), self.correct_answers('retest'))
        self.client.post(self.url('retest'), {})
        self.student.refresh_from_db()
        self.assertEqual(self.student.final_posttest_score, 30)
        self.assertTrue(result)

    def test_pretest_never_reveals_the_answers(self):
        result = self.take_pretest().url
        page = self.client.get(result)
        self.assertNotContains(page, 'text-success fw-semibold')
        self.assertNotContains(page, 'data-ai-summary-btn')
        self.assertEqual(self.client.post(result.replace('result', 'ai-summary')).status_code, 403)

    def test_boss_stays_locked_until_the_unit_quiz_and_cannot_leak_answers(self):
        self.take_pretest()
        lesson = self.lessons[0]
        question = lesson.quizzes.get(kind='posttest').questions.first()
        payload = {'question_id': question.id, 'choice_id': question.choices.first().id}
        self.watch(lesson)
        self.assertEqual(self.boss('answer', lesson, payload).status_code, 403)
        self.assertEqual(self.boss('finish', lesson, {'won': True}).status_code, 403)
        self.client.post(self.url('posttest', lesson), self.correct_answers('posttest', [lesson]))
        pool = self.client.get(reverse('exams:boss_battle_play', args=[lesson.id])).context['questions_payload']
        unit_ids = set(lesson.quizzes.get(kind='posttest').questions.values_list('id', flat=True))
        self.assertTrue(pool and {q['id'] for q in pool} <= unit_ids)

    def test_boss_win_must_be_backed_by_correct_answers(self):
        self.take_pretest()
        lesson = self.lessons[0]
        self.watch(lesson)
        self.client.post(self.url('posttest', lesson), self.correct_answers('posttest', [lesson]))
        self.client.get(reverse('exams:boss_battle_play', args=[lesson.id]))
        self.assertEqual(self.boss('finish', lesson, {'won': True}).status_code, 400)
        for question in lesson.quizzes.get(kind='posttest').questions.all()[:5]:
            self.boss('answer', lesson, {'question_id': question.id, 'choice_id': question.choices.get(is_correct=True).id})
        self.assertTrue(self.boss('finish', lesson, {'won': True}).json()['won'])

    def test_recorded_pretest_score_unlocks_lessons_and_is_never_overwritten(self):
        User.objects.filter(pk=self.student.pk).update(pretest_score=12, final_posttest_score=25)
        detail = reverse('courses:lesson_detail', args=[self.lessons[0].id])
        page = self.client.get(detail)
        self.assertFalse(page.context['video_locked'])
        self.assertContains(page, 'ครูบันทึกคะแนนไว้แล้ว 12/30')
        self.assertContains(self.client.get(reverse('courses:student_dashboard')), 'ครูบันทึกคะแนนไว้แล้ว 12/30')
        self.assertEqual(len(self.client.get(self.url('pretest')).context['questions']), 30)
        self.take_pretest()
        for lesson in self.lessons:
            self.complete_unit(lesson)
        self.client.post(self.url('retest'), self.correct_answers('retest'))
        student = User.objects.get(pk=self.student.pk)
        self.assertEqual((student.pretest_score, student.final_posttest_score), (12, 25))

    def test_online_results_fill_an_empty_gradebook(self):
        self.take_pretest()
        self.student.refresh_from_db()
        self.assertEqual((self.student.pretest_score, self.student.final_posttest_score), (30, None))

    def test_recorded_unit_score_counts_as_the_unit_quiz(self):
        self.take_pretest()
        lesson = self.lessons[0]
        self.watch(lesson)
        UnitScore.objects.create(student=self.student, unit=1, score=8)
        self.assertContains(self.client.get(reverse('courses:lesson_detail', args=[lesson.id])), 'ครูบันทึกคะแนนหน่วยนี้ไว้แล้ว')
        self.assertEqual(self.client.get(reverse('exams:boss_battle_play', args=[lesson.id])).status_code, 200)


class SplitUnitTests(TestCase):
    """A unit split over several lessons is still one unit."""

    def setUp(self):
        teacher = User.objects.create_user(username='t2', role=User.Role.TEACHER)
        self.student = User.objects.create_user(username='s2', role=User.Role.STUDENT)
        course = Course.objects.create(teacher=teacher, title='หน่วยที่ 3 แบ่งตอน')
        Enrollment.objects.create(student=self.student, course=course)
        self.parts = [
            Lesson.objects.create(course=course, title=f'ตอนที่ {n}', order=n, video_file=f'lesson_videos/{n}.webm')
            for n in (1, 2, 3)
        ]
        make_quiz(self.parts[0], 'retest', 5)
        self.quiz = make_quiz(self.parts[0], 'posttest', 10)
        self.client.force_login(self.student)
        self.take = reverse('exams:quiz_take', args=[self.parts[0].id, 'posttest'])

    def watch(self, lesson):
        return self.client.post(
            reverse('courses:update_video_progress', args=[lesson.id]),
            {'position': 100, 'duration': 100}, content_type='application/json',
        ).json()

    def test_unit_quiz_waits_for_every_part_and_is_offered_on_each(self):
        for part in self.parts[:2]:
            self.assertFalse(self.watch(part)['unit_videos_done'])
        self.assertEqual(self.client.get(self.take).status_code, 403)
        last = reverse('courses:lesson_detail', args=[self.parts[2].id])
        page = self.client.get(last)
        self.assertContains(page, f'href="{self.take}"')
        self.assertContains(page, 'ครบแล้ว 2/3')
        self.assertTrue(self.watch(self.parts[2])['unit_videos_done'])
        self.assertEqual(self.client.get(self.take).status_code, 200)

    def test_final_card_counts_units_not_lessons(self):
        final = self.client.get(reverse('courses:student_dashboard')).context['programs'][0]['final']
        self.assertEqual((final['units_total'], final['units_complete']), (1, 0))
        for part in self.parts:
            self.watch(part)
        answers = {f'question_{q.id}': q.choices.get(is_correct=True).id for q in self.quiz.questions.all()}
        self.client.post(self.take, answers)
        retest = reverse('exams:quiz_take', args=[self.parts[0].id, 'retest'])
        self.assertEqual(self.client.get(retest).status_code, 403)
        BossBattleResult.objects.create(student=self.student, lesson=self.parts[0], won=True)
        self.assertEqual(self.client.get(retest).status_code, 200)


class MediaTests(TestCase):
    def setUp(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for name in ('exam/lesson1.docx', 'pretest/pretest.docx', 'course_data/lesson1.pdf'):
            (root / name).parent.mkdir(parents=True, exist_ok=True)
            (root / name).write_bytes(b'%PDF-test')
        override = override_settings(MEDIA_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)
        self.teacher = User.objects.create_user(username='t', role=User.Role.TEACHER)
        self.student = User.objects.create_user(username='s', role=User.Role.STUDENT)

    def test_answer_files_are_private_and_media_supports_ranges(self):
        paths = ('exam/lesson1.docx', 'pretest/pretest.docx', 'EXAM/lesson1.docx', 'course_data/../exam/lesson1.docx')
        for user in (None, self.student):
            if user:
                self.client.force_login(user)
            for path in paths:
                with self.subTest(path=path, user=user):
                    self.assertEqual(self.client.get(f'/media/{path}').status_code, 403)
        self.client.force_login(self.teacher)
        self.assertEqual(self.client.get('/media/exam/lesson1.docx').status_code, 200)
        part = self.client.get('/media/course_data/lesson1.pdf', headers={'Range': 'bytes=0-3'})
        self.assertEqual((part.status_code, b''.join(part.streaming_content)), (206, b'%PDF'))
        self.assertEqual(self.client.get('/media/course_data/lesson1.pdf', headers={'Range': 'bytes=99-'}).status_code, 416)
        self.assertEqual(self.client.get('/media/../manage.py').status_code, 404)
