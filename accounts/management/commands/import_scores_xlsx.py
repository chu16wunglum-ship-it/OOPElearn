from pathlib import Path

import openpyxl
from django.core.management.base import BaseCommand, CommandError

from accounts.models import User
from courses.models import UnitScore

PRE_MAX, POST_MAX, UNIT_MAX = 30, 30, 10


def _rows(ws):
    """Gradebook rows: (no, prefix, first, last, main_score, [unit1..unit6])."""
    out = []
    for r in ws.iter_rows(min_row=1, values_only=True):
        if isinstance(r[0], int) and len(r) >= 11:
            out.append((r[0], r[1], r[2], r[3], r[4], list(r[5:11])))
    return out


class Command(BaseCommand):
    help = (
        'Imports the gradebook .xlsx: sheet 1 = pre-test (/30) + in-course units 1-6 (/10), '
        'sheet 2 = post-test (/30). Rows are matched to students std01..stdNN by the "คนที่" number '
        'and the name must match. Scores are stored directly. Safe to re-run.'
    )

    def add_arguments(self, parser):
        parser.add_argument('xlsx')
        parser.add_argument('--username-prefix', default='std')

    def handle(self, *args, **options):
        path = Path(options['xlsx'])
        if not path.is_file():
            raise CommandError(f'ไม่พบไฟล์ {path}')
        wb = openpyxl.load_workbook(path, data_only=True)
        if len(wb.worksheets) < 2:
            raise CommandError('ไฟล์ต้องมี 2 ชีต (ก่อนเรียน / หลังเรียน)')
        pre_rows, post_rows = _rows(wb.worksheets[0]), _rows(wb.worksheets[1])
        post_by_no = {r[0]: r for r in post_rows}

        updated, skipped = 0, 0
        for no, prefix, first, last, pre, units in pre_rows:
            username = f'{options["username_prefix"]}{no:02d}'
            student = User.objects.filter(username=username, role=User.Role.STUDENT).first()
            expected_first = f'{prefix} {first}'.strip()
            if not student or (student.first_name, student.last_name) != (expected_first, last):
                self.stdout.write(self.style.WARNING(f'ข้าม #{no} {prefix}{first} {last}: ไม่พบนักเรียนที่ชื่อตรงกับ {username}'))
                skipped += 1
                continue

            post = post_by_no.get(no)
            values = [('ก่อนเรียน', pre, PRE_MAX)] + [(f'หน่วย {i}', v, UNIT_MAX) for i, v in enumerate(units, 1)]
            if post:
                values.append(('หลังเรียน', post[4], POST_MAX))
            bad = [name for name, v, mx in values if v is not None and not (isinstance(v, (int, float)) and 0 <= v <= mx)]
            if bad:
                self.stdout.write(self.style.WARNING(f'ข้าม #{no} {username}: ค่าไม่ถูกต้อง/เกินคะแนนเต็ม ({", ".join(bad)})'))
                skipped += 1
                continue

            student.pretest_score = pre
            if post:
                student.final_posttest_score = post[4]
            student.save(update_fields=['pretest_score', 'final_posttest_score'])
            for unit, value in enumerate(units, 1):
                if value is None:
                    UnitScore.objects.filter(student=student, unit=unit).delete()
                else:
                    UnitScore.objects.update_or_create(student=student, unit=unit, defaults={'score': value})
            updated += 1

        self.stdout.write(self.style.SUCCESS(f'นำเข้าคะแนน {updated} คน, ข้าม {skipped} คน'))
