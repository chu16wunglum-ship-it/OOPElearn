import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from django.core.files import File
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from courses.models import Course, Lesson, LessonResource

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
UNIT_DIR_RE = re.compile(r'^หน่วยที่\s*(\d+)$')

# (substring in file name, resource kind). First match wins, order matters.
KIND_RULES = [
    ('คู่มือ', LessonResource.Kind.DOCUMENT),
    ('PTT', LessonResource.Kind.SLIDES),
    ('PPT', LessonResource.Kind.SLIDES),
    ('ใบเนื้อหา', LessonResource.Kind.CONTENT),
    ('ใบกิจกรรม', LessonResource.Kind.ACTIVITY),
    ('แบบฝึกหัด', LessonResource.Kind.EXERCISE),
]
ALLOWED = {'.pdf', '.ppt', '.pptx', '.doc', '.docx', '.xls', '.xlsx', '.zip'}


def docx_paragraphs(path):
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read('word/document.xml'))
    return [''.join(n.text or '' for n in p.iter(f'{W}t')).strip() for p in root.iter(f'{W}p')]


def parse_subject_doc(path):
    """Returns (competency_lines, description) from the subject outline .docx."""
    paras = [p for p in docx_paragraphs(path) if p]
    comp, desc = [], []
    section = None
    for p in paras:
        if p.startswith('สมรรถนะรายวิชา') or p.startswith('สมรรถะรายวิชา'):
            section = 'comp'
        elif p.startswith('คำอธิบายรายวิชา'):
            section = 'desc'
        elif section and len(p) < 40 and p.endswith(('รายวิชา', 'เพื่อให้')) and section != 'desc':
            section = None
        elif section == 'comp':
            comp.append(p)
        elif section == 'desc':
            desc.append(p)
    return comp, ' '.join(desc)


def unit_title(number, files):
    """'หน่วยที่ N <name>' taken from the content-sheet file name."""
    for f in files:
        if 'ใบเนื้อหา' in f.name:
            name = re.sub(r'^ใบเนื้อหา\s*หน่วยที่\s*\d+\s*', '', f.stem).strip()
            if name:
                return f'หน่วยที่ {number} {name}'
    return f'หน่วยที่ {number}'


class Command(BaseCommand):
    help = (
        'Imports the teaching material folder (หน่วยที่ 1-6 sub-folders + subject outline .docx): '
        'creates/updates one course per unit with description + competency, one lesson each, '
        'and attaches content sheets, PPT, exercises, activity sheets as lesson resources. Safe to re-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument('source', help='Path to the "ข้อมูลเพิ่มในเว็บ" folder')
        parser.add_argument('--teacher', default='TeacherTest')

    def handle(self, *args, **options):
        source = Path(options['source'])
        if not source.is_dir():
            raise CommandError(f'ไม่พบโฟลเดอร์ {source}')
        try:
            teacher = User.objects.get(username=options['teacher'], role=User.Role.TEACHER)
        except User.DoesNotExist:
            raise CommandError(f'ไม่พบครู "{options["teacher"]}"')

        competency, description = [], ''
        outline = next((p for p in source.glob('*.docx') if p.name.startswith('รายวิชา')), None)
        if outline:
            competency, description = parse_subject_doc(outline)
            self.stdout.write(f'อ่านสมรรถนะ {len(competency)} ข้อ และคำอธิบายรายวิชาจาก {outline.name}')
        else:
            self.stdout.write(self.style.WARNING('ไม่พบไฟล์รายวิชา (.docx) จะไม่ตั้งสมรรถนะ/คำอธิบาย'))

        for unit_dir in sorted(source.iterdir()):
            match = UNIT_DIR_RE.match(unit_dir.name)
            if not (unit_dir.is_dir() and match):
                continue
            number = int(match.group(1))
            files = sorted(f for f in unit_dir.iterdir() if f.is_file() and f.suffix.lower() in ALLOWED)

            title = unit_title(number, files)
            course = Course.objects.filter(teacher=teacher, title__startswith=f'หน่วยที่ {number}').first()
            created = course is None
            if created:
                course = Course(teacher=teacher)
            course.title = title
            if description:
                course.description = description
            if competency:
                course.competency = '\n'.join(competency)
            course.save()
            self.stdout.write(self.style.SUCCESS(f'{"สร้าง" if created else "อัปเดต"}วิชา: {title}'))

            lesson, _ = Lesson.objects.get_or_create(course=course, order=1, defaults={'title': title})

            for f in files:
                if f.suffix.lower() == '.docx' and 'หลังเรียน' in f.name:
                    continue  # post-test question files are handled separately
                kind = next((k for needle, k in KIND_RULES if needle in f.name), None)
                if kind is None:
                    self.stdout.write(self.style.WARNING(f'  ข้าม {f.name}: ไม่รู้ประเภท'))
                    continue
                display = f.stem.strip()
                if LessonResource.objects.filter(lesson=lesson, kind=kind, title=display).exists():
                    continue
                resource = LessonResource(lesson=lesson, kind=kind, title=display)
                with f.open('rb') as fh:
                    resource.file.save(f.name, File(fh), save=False)
                resource.save()
                self.stdout.write(f'  + {resource.get_kind_display()}: {display}')
