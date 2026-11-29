import io
import tempfile
import zipfile
from pathlib import Path

from django.core.management import call_command
from django.test import TestCase

from accounts.models import User
from courses.models import Course, Lesson
from exams.docx_import import parse_posttest_questions
from exams.management.commands.import_posttests import ANSWER_KEY
from exams.models import Quiz


def make_docx(paragraphs):
    body = ''.join(f'<w:p><w:r><w:t>{p}</w:t></w:r></w:p>' for p in paragraphs)
    xml = f'<?xml version="1.0"?><w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'
    path = Path(tempfile.mkdtemp()) / 'q.docx'
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr('word/document.xml', xml)
    return path


class PostTestParserTests(TestCase):
    def test_inline_choices_layout(self):
        path = make_docx(['หัวข้อ', '1. คำถามแรก', 'ก. หนึ่ง', 'ข. สอง', 'ค. สาม', 'ง. สี่', '2. คำถามสอง', 'ก. a', 'ข. b', 'ค. c', 'ง. d', 'แบบฝึกหัดท้ายบท', '1. ไม่ใช่ข้อสอบ'])
        qs = parse_posttest_questions(path)
        self.assertEqual([q['num'] for q in qs], [1, 2])
        self.assertEqual(qs[0]['choices'], ['หนึ่ง', 'สอง', 'สาม', 'สี่'])

    def test_bare_letter_layout_and_choice_starting_with_digit(self):
        path = make_docx(['ข้อ 1. ตัวแปรที่ถูกต้อง', 'ก', '2total', 'ข', 'student name', 'ค', '_score', 'ง', 'class'])
        q = parse_posttest_questions(path)[0]
        self.assertEqual(q['choices'], ['2total', 'student name', '_score', 'class'])

    def test_question_without_separator_and_glued_first_choice(self):
        path = make_docx(['ข้อ 1 คำถามไม่มีจุด', 'ก. ก1', 'ข. ข1', 'ค. ค1', 'ง. ง1',
                          'ข้อ 2. จำนวนขั้นตอนก. 4 ขั้นตอน', 'ข. 5 ขั้นตอน', 'ค. 6 ขั้นตอน', 'ง. 7 ขั้นตอน'])
        qs = parse_posttest_questions(path)
        self.assertEqual(len(qs), 2)
        self.assertEqual(qs[1]['text'], 'จำนวนขั้นตอน')
        self.assertEqual(qs[1]['choices'][0], '4 ขั้นตอน')


class AnswerKeyTests(TestCase):
    def test_key_shape(self):
        self.assertEqual(sorted(ANSWER_KEY), [1, 2, 3, 4, 5, 6])
        for unit, key in ANSWER_KEY.items():
            self.assertEqual(len(key), 10, unit)
            self.assertTrue(set(key) <= set('กขคง'), unit)

    def test_import_skips_unit_with_attempts(self):
        from exams.models import Attempt
        teacher = User.objects.create_user('t', role=User.Role.TEACHER)
        student = User.objects.create_user('s', role=User.Role.STUDENT)
        course = Course.objects.create(teacher=teacher, title='หน่วยที่ 1 x')
        lesson = Lesson.objects.create(course=course, title='l', order=1)
        quiz = Quiz.objects.create(lesson=lesson, kind='posttest')
        Attempt.objects.create(student=student, quiz=quiz)
        src = Path(tempfile.mkdtemp())
        unit = src / 'หน่วยที่ 1'
        unit.mkdir()
        paras = []
        for n in range(1, 11):
            paras += [f'{n}. q{n}', 'ก. a', 'ข. b', 'ค. c', 'ง. d']
        docx = make_docx(paras)
        (unit / 'แบบทดสอบหลังเรียน.docx').write_bytes(docx.read_bytes())
        out = io.StringIO()
        call_command('import_posttests', str(src), '--teacher', 't', stdout=out)
        self.assertIn('มีนักเรียนทำข้อสอบแล้ว', out.getvalue())
        self.assertEqual(quiz.questions.count(), 0)
        call_command('import_posttests', str(src), '--teacher', 't', '--force', stdout=out)
        self.assertEqual(quiz.questions.count(), 10)
        self.assertEqual(sum(c.is_correct for q in quiz.questions.all() for c in q.choices.all()), 10)
