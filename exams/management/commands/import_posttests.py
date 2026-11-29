import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from courses.models import Course
from exams.docx_import import parse_posttest_questions
from exams.models import Choice, Question, Quiz

LETTERS = 'กขคง'

# Answer key for the six per-unit post-tests (10 questions each). The .docx files carry no key;
# it was derived from the unit content sheets and standard OOP / C# / UML knowledge.
# Teacher should review: unit 6 Q5 (UML inheritance symbol) is not covered by the unit material.
ANSWER_KEY = {
    1: 'ขงกคงขคกงข',
    2: 'ขงคกขคงกงข',
    3: 'กคขงขกงคคข',
    4: 'คกงขคกขงคข',
    5: 'ขคกขงกคงขก',
    6: 'ขขขคขขกคกข',
}


class Command(BaseCommand):
    help = (
        'Imports the per-unit post-test .docx files (หน่วยที่ N/แบบทดสอบหลังเรียน*.docx) as the '
        '"posttest" quiz of each unit\'s first lesson, using the built-in answer key. Safe to re-run; '
        'skips a unit that already has student attempts unless --force.'
    )

    def add_arguments(self, parser):
        parser.add_argument('source', help='Path to the "ข้อมูลเพิ่มในเว็บ" folder')
        parser.add_argument('--teacher', default='TeacherTest')
        parser.add_argument('--force', action='store_true', help='Replace questions even if attempts exist')

    def handle(self, *args, **options):
        source = Path(options['source'])
        if not source.is_dir():
            raise CommandError(f'ไม่พบโฟลเดอร์ {source}')

        for unit, key in ANSWER_KEY.items():
            files = sorted((source / f'หน่วยที่ {unit}').glob('*หลังเรียน*.docx'))
            if not files:
                self.stdout.write(self.style.WARNING(f'หน่วยที่ {unit}: ไม่พบไฟล์ข้อสอบหลังเรียน ข้าม'))
                continue
            questions = parse_posttest_questions(files[0])
            if len(questions) != len(key) or any(len(q['choices']) != 4 for q in questions):
                raise CommandError(
                    f'หน่วยที่ {unit}: อ่านข้อสอบได้ {len(questions)} ข้อ '
                    f'(ตัวเลือก {[len(q["choices"]) for q in questions]}) ไม่ตรงกับเฉลย {len(key)} ข้อ'
                )

            course = Course.objects.filter(
                teacher__username=options['teacher'], title__startswith=f'หน่วยที่ {unit}',
            ).first()
            lesson = course.lessons.order_by('order').first() if course else None
            if not lesson:
                self.stdout.write(self.style.WARNING(f'หน่วยที่ {unit}: ยังไม่มีวิชา/บทเรียน ข้าม'))
                continue

            quiz, _ = Quiz.objects.get_or_create(lesson=lesson, kind=Quiz.Kind.POSTTEST)
            if quiz.attempts.exists() and not options['force']:
                self.stdout.write(self.style.WARNING(f'หน่วยที่ {unit}: มีนักเรียนทำข้อสอบแล้ว ข้าม (ใช้ --force เพื่อแทนที่)'))
                continue

            with transaction.atomic():
                quiz.title = f'แบบทดสอบท้ายหน่วย {course.title}'
                quiz.save()
                quiz.questions.all().delete()
                for q, letter in zip(questions, key):
                    question = Question.objects.create(quiz=quiz, text=q['text'], order=q['num'])
                    answer = LETTERS.index(letter)
                    for idx, text in enumerate(q['choices']):
                        Choice.objects.create(question=question, text=text, is_correct=(idx == answer), order=idx)
            self.stdout.write(self.style.SUCCESS(f'หน่วยที่ {unit}: นำเข้า {len(questions)} ข้อ พร้อมเฉลย'))
