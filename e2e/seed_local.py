"""Fill the throwaway database used by test_user_bugs.py. Run through `manage.py shell`."""
import json
import os

from django.conf import settings
from django.db import connection

from accounts.models import User
from courses.models import Course, Enrollment, Lesson
from exams.assessments import copy_questions
from exams.docx_import import parse_pretest_bank
from exams.models import Choice, Question, Quiz

assert connection.vendor == 'sqlite' and settings.DATABASES['default']['NAME'].endswith('e2e.sqlite3')


def write(lesson, kind, questions):
    quiz = Quiz.objects.create(lesson=lesson, kind=kind)
    for order, item in enumerate(questions, 1):
        question = Question.objects.create(quiz=quiz, text=item['text'], order=order)
        for index, text in enumerate(item['choices']):
            Choice.objects.create(question=question, text=text, order=index, is_correct=index == item['answer_index'])
    return quiz


password = os.environ['E2E_PASSWORD']
teacher = User.objects.create_user('e2e_teacher', password=password, role=User.Role.TEACHER, first_name='Teacher')
student = User.objects.create_user('e2e_student', password=password, role=User.Role.STUDENT, first_name='Student')
bank = parse_pretest_bank(settings.BASE_DIR / 'media/pretest/pretest.docx')
for unit in range(1, 7):
    course = Course.objects.create(teacher=teacher, title=f'หน่วยที่ {unit} ทดสอบ', competency='อธิบายคลาสได้')
    lesson = Lesson.objects.create(course=course, title=f'บทเรียน {unit}', order=1, video_file='lesson_videos/e2e.webm')
    Enrollment.objects.create(student=student, course=course)
    if unit == 3:  # one unit is split over two lessons
        Lesson.objects.create(course=course, title='บทเรียน 3 ตอนที่ 2', order=2, video_file='lesson_videos/e2e.webm')
    copy_questions(write(lesson, Quiz.Kind.PRETEST, bank[unit]), Quiz.objects.create(lesson=lesson, kind=Quiz.Kind.RETEST))
    write(lesson, Quiz.Kind.POSTTEST, [
        {'text': f'คำถามท้ายหน่วย {unit} ข้อ {n}', 'choices': ['ก', 'ข', 'ค', 'ง'], 'answer_index': n % 4}
        for n in range(1, 11)
    ])

key = {c.question_id: c.id for c in Choice.objects.filter(is_correct=True)}
with open(os.environ['E2E_ANSWER_KEY'], 'w') as handle:
    json.dump(key, handle)
