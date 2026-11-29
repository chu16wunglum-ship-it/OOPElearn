"""Import the gradebook workbook: sheet 1 = pre-test (/30) + units 1-6 (/10), sheet 2 = post-test (/30).

Rows are matched to students ``<prefix>NN`` by the "คนที่" number, and the name in the sheet must
equal the student's name in the system, so a wrong file can never overwrite the wrong person.
"""
import openpyxl

from accounts.models import User
from courses.models import UnitScore

PRE_MAX, POST_MAX, UNIT_MAX = 30, 30, 10


class ScoreImportError(Exception):
    pass


def _rows(ws):
    out = []
    for r in ws.iter_rows(min_row=1, values_only=True):
        if isinstance(r[0], int) and len(r) >= 11:
            out.append((r[0], r[1], r[2], r[3], r[4], list(r[5:11])))
    return out


def import_scores(file, username_prefix='std'):
    """Returns {'updated': int, 'skipped': [str, ...]}. ``file`` is a path or file-like object."""
    try:
        wb = openpyxl.load_workbook(file, data_only=True)
    except Exception as exc:
        raise ScoreImportError('ไม่สามารถอ่านไฟล์ Excel ได้ กรุณาใช้ไฟล์ .xlsx ที่ถูกต้อง') from exc
    if len(wb.worksheets) < 2:
        raise ScoreImportError('ไฟล์ต้องมี 2 ชีต (คะแนนก่อนเรียน และคะแนนหลังเรียน)')
    pre_rows, post_rows = _rows(wb.worksheets[0]), _rows(wb.worksheets[1])
    if not pre_rows:
        raise ScoreImportError('ไม่พบแถวคะแนนในชีตแรก (คอลัมน์แรกต้องเป็นเลข "คนที่")')
    post_by_no = {r[0]: r for r in post_rows}

    updated, skipped = 0, []
    for no, prefix, first, last, pre, units in pre_rows:
        username = f'{username_prefix}{no:02d}'
        label = f'#{no} {prefix or ""}{first or ""} {last or ""}'.strip()
        student = User.objects.filter(username=username, role=User.Role.STUDENT).first()
        expected_first = f'{prefix} {first}'.strip()
        if not student or (student.first_name, student.last_name) != (expected_first, last):
            skipped.append(f'{label}: ไม่พบนักเรียนที่ชื่อตรงกับ {username}')
            continue

        post = post_by_no.get(no)
        values = [('ก่อนเรียน', pre, PRE_MAX)] + [(f'หน่วย {i}', v, UNIT_MAX) for i, v in enumerate(units, 1)]
        if post:
            values.append(('หลังเรียน', post[4], POST_MAX))
        bad = [n for n, v, mx in values if v is not None and not (isinstance(v, (int, float)) and 0 <= v <= mx)]
        if bad:
            skipped.append(f'{label}: ค่าไม่ถูกต้อง/เกินคะแนนเต็ม ({", ".join(bad)})')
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
    return {'updated': updated, 'skipped': skipped}
