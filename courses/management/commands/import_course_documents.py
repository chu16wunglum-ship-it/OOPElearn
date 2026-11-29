import re
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand

from courses.models import Course, LessonResource

PATTERN = re.compile(r'^lesson(\d+)(?:-(\d+))?\.pdf$', re.IGNORECASE)


class Command(BaseCommand):
    help = (
        'Attaches media/course_data/lessonN.pdf (and lessonN-M.pdf) to the first lesson of '
        'the course titled "หน่วยที่ N ..." as "เอกสารประจำบทเรียน". Safe to re-run.'
    )

    def handle(self, *args, **options):
        folder = Path(settings.MEDIA_ROOT) / 'course_data'
        if not folder.exists():
            self.stdout.write(self.style.WARNING(f'ไม่พบโฟลเดอร์ {folder}'))
            return

        added = 0
        for path in sorted(folder.glob('*.pdf')):
            match = PATTERN.match(path.name)
            if not match:
                continue
            unit, part = int(match.group(1)), match.group(2)
            course = Course.objects.filter(title__startswith=f'หน่วยที่ {unit}').first()
            lesson = course.lessons.order_by('order').first() if course else None
            if not lesson:
                self.stdout.write(self.style.WARNING(f'{path.name}: ไม่พบวิชา/บทเรียนของหน่วยที่ {unit} ข้าม'))
                continue
            relpath = f'course_data/{path.name}'
            _, created = LessonResource.objects.get_or_create(
                lesson=lesson, kind=LessonResource.Kind.DOCUMENT, file=relpath,
                defaults={'title': f'เอกสารประจำบทเรียนที่ {unit}' + (f' (ส่วนที่ {part})' if part else '')},
            )
            if created:
                added += 1
                self.stdout.write(self.style.SUCCESS(f'{path.name} -> {lesson.title}'))
        self.stdout.write(f'เพิ่ม {added} รายการ')
