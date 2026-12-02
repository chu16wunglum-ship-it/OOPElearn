import base64
from datetime import timedelta
import io
import json
from urllib.parse import quote

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.staticfiles import finders
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Avg, Count
from django.db.models.functions import TruncDate
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils import timezone
from django.views.decorators.http import require_POST
from xhtml2pdf import pisa

from accounts.decorators import student_required, teacher_required
from accounts.models import LoginEvent, User
from accounts.ordering import order_students
from exams.assessments import (
    final_posttest_state, lesson_sort_key, pretest_state, program_lessons,
    pretest_pending, unit_of,
)
from exams.models import Attempt, Quiz
from oopelearn.ai import ask_ai

from .forms import CourseForm, LessonForm, LessonResourceForm
from .models import Course, Enrollment, Lesson, LessonResource, Message, UnitScore, VideoProgress


@login_required
def dashboard(request):
    if request.user.is_teacher:
        return redirect('courses:teacher_dashboard')
    return redirect('courses:student_dashboard')


@teacher_required
def teacher_dashboard(request):
    courses = sorted(
        Course.objects.filter(teacher=request.user),
        key=lambda c: (c.unit_number is None, c.unit_number or 0, c.created_at),
    )
    return render(request, 'courses/teacher_dashboard.html', {'courses': courses})


@student_required
def student_dashboard(request):
    enrollments = Enrollment.objects.filter(student=request.user).select_related('course')
    enrollments = sorted(
        enrollments,
        key=lambda e: (e.course.unit_number is None, e.course.unit_number or 0, e.course.created_at),
    )
    teacher_ids = sorted({e.course.teacher_id for e in enrollments})
    programs = []
    unit_by_lesson = {}
    for teacher_id in teacher_ids:
        lessons = program_lessons(request.user, teacher_id)
        if not lessons:
            continue
        pretest = pretest_state(request.user, lessons)
        final = final_posttest_state(request.user, teacher_id)
        unit_by_lesson.update({
            item['lesson'].id: dict(item, complete=unit['complete'])
            for unit in final['units'] for item in unit['lessons']
        })
        if pretest['available'] or final['available']:
            programs.append({'lesson': lessons[0], 'pretest': pretest, 'final': final})
    cards = [
        {
            'course': e.course,
            'units': [
                unit_by_lesson[lesson.id]
                for lesson in sorted(e.course.lessons.all(), key=lesson_sort_key) if lesson.id in unit_by_lesson
            ],
        }
        for e in enrollments
    ]
    return render(request, 'courses/student_dashboard.html', {
        'enrollments': enrollments, 'cards': cards, 'programs': programs,
    })


@teacher_required
def course_create(request):
    if request.method == 'POST':
        form = CourseForm(request.POST, request.FILES)
        if form.is_valid():
            course = form.save(commit=False)
            course.teacher = request.user
            course.save()
            messages.success(request, f'สร้างรายวิชา "{course.title}" เรียบร้อยแล้ว')
            return redirect('courses:course_detail', pk=course.pk)
    else:
        form = CourseForm()
    return render(request, 'courses/course_form.html', {'form': form, 'is_new': True})


def _get_owned_course(request, pk):
    return get_object_or_404(Course, pk=pk, teacher=request.user)


@teacher_required
def course_detail(request, pk):
    course = _get_owned_course(request, pk)
    lessons = course.lessons.all()
    return render(request, 'courses/course_detail.html', {
        'course': course, 'lessons': lessons,
    })


@teacher_required
def course_edit(request, pk):
    course = _get_owned_course(request, pk)
    if request.method == 'POST':
        form = CourseForm(request.POST, request.FILES, instance=course)
        if form.is_valid():
            form.save()
            messages.success(request, 'บันทึกข้อมูลรายวิชาแล้ว')
            return redirect('courses:course_detail', pk=course.pk)
    else:
        form = CourseForm(instance=course)
    return render(request, 'courses/course_form.html', {'form': form, 'course': course, 'is_new': False})


@teacher_required
def course_delete(request, pk):
    course = _get_owned_course(request, pk)
    if request.method == 'POST':
        title = course.title
        course.delete()
        messages.success(request, f'ลบรายวิชา "{title}" แล้ว')
        return redirect('courses:teacher_dashboard')
    return render(request, 'courses/course_confirm_delete.html', {'course': course})


@teacher_required
def course_roster(request, pk):
    course = _get_owned_course(request, pk)
    enrolled_ids = set(course.enrollments.values_list('student_id', flat=True))
    all_students = order_students(User.objects.filter(role=User.Role.STUDENT))
    if request.method == 'POST':
        selected_ids = set(int(i) for i in request.POST.getlist('student_ids'))
        for student in all_students:
            is_selected = student.id in selected_ids
            is_enrolled = student.id in enrolled_ids
            if is_selected and not is_enrolled:
                Enrollment.objects.create(student=student, course=course)
            elif not is_selected and is_enrolled:
                Enrollment.objects.filter(student=student, course=course).delete()
        messages.success(request, 'อัปเดตรายชื่อนักเรียนในวิชานี้แล้ว')
        return redirect('courses:course_roster', pk=course.pk)
    return render(request, 'courses/course_roster.html', {
        'course': course, 'all_students': all_students, 'enrolled_ids': enrolled_ids,
    })


def _lesson_result_for_student(lesson, student):
    quizzes = {q.kind: q for q in lesson.quizzes.all()}
    result = {'lesson': lesson, 'pretest': None, 'posttest': None, 'invideo': None, 'video': None}

    progress = VideoProgress.objects.filter(student=student, lesson=lesson).first()
    result['video'] = progress

    pretest = quizzes.get('pretest')
    if pretest:
        result['pretest'] = Attempt.objects.filter(student=student, quiz=pretest).first()

    posttest = quizzes.get('posttest')
    if posttest:
        result['posttest'] = Attempt.objects.filter(student=student, quiz=posttest).first()

    invideo = quizzes.get('invideo')
    if invideo:
        attempt = Attempt.objects.filter(student=student, quiz=invideo).first()
        result['invideo'] = {
            'attempt': attempt,
            'total': invideo.question_count,
            'correct': attempt.correct_count if attempt else 0,
        }
    return result


@teacher_required
def course_report(request, pk):
    course = _get_owned_course(request, pk)
    lessons = list(course.lessons.all())
    students = order_students(User.objects.filter(enrollments__course=course))

    rows = []
    for student in students:
        lesson_data = [_lesson_result_for_student(lesson, student) for lesson in lessons]
        rows.append({'student': student, 'lessons': lesson_data})

    return render(request, 'courses/course_report.html', {
        'course': course, 'lessons': lessons, 'rows': rows,
    })


def _build_student_score_row(student, courses, order=None):
    row = {
        'order': order,
        'student': student,
        'pretest_score': student.pretest_score,
        'posttest_scores': (
            [{'score': student.final_posttest_score}]
            if student.final_posttest_score is not None else []
        ),
    }

    # In-course score per unit (out of 10): a recorded UnitScore wins, otherwise fall back to the
    # unit's posttest quiz attempt. Slots are indexed by unit number (1-6).
    recorded = {u.unit: u.score for u in student.unit_scores.all()}
    slots = [None] * 6
    for course in courses:
        number = course.unit_number
        if not number or not 1 <= number <= 6:
            continue
        if number in recorded:
            slots[number - 1] = {'score': recorded[number], 'course': course}
            continue
        course_posttest = None
        for lesson in course.lessons.all().order_by('order'):
            pq = lesson.quizzes.filter(kind='posttest').first()
            if pq:
                course_posttest = pq
                break
        if course_posttest:
            attempt = Attempt.objects.filter(student=student, quiz=course_posttest).first()
            # Attempt.score is a 0-100 percentage; the gradebook uses an out-of-10 scale.
            # No attempt yet means "no score" (shown as "-"), not a score of 0.
            if attempt:
                slots[number - 1] = {'score': round(attempt.score / 10, 1), 'course': course}
    row['invideo_scores'] = slots

    row['pretest_value'] = row['pretest_score'] if row['pretest_score'] is not None else 0
    row['posttest_value'] = row['posttest_scores'][0]['score'] if row['posttest_scores'] else 0
    row['invideo_values'] = [slot['score'] if slot else 0 for slot in slots]

    # "รวม" / "ร้อยละ" are the in-course units only (max 60), matching the school's gradebook convention
    row['total_score'] = sum(row['invideo_values'])
    row['average_score'] = round(row['total_score'] / 60 * 100, 1) if any(slots) else 0
    row['percent_value'] = row['average_score']
    return row


def _teacher_courses(teacher):
    return sorted(
        Course.objects.filter(teacher=teacher),
        key=lambda c: (c.unit_number is None, c.unit_number or 0, c.created_at),
    )


@teacher_required
def assessment_scores(request):
    courses = _teacher_courses(request.user)
    students = User.objects.filter(
        enrollments__course__in=courses, role=User.Role.STUDENT,
    ).distinct()
    students = order_students(students).prefetch_related('unit_scores')

    scores_data = [
        _build_student_score_row(student, courses, order=idx)
        for idx, student in enumerate(students, 1)
    ]

    import statistics as stats_lib

    def _col_stats(values):
        if not values:
            return {'count': 0, 'total': 0, 'avg': 0, 'std': 0, 'max': 0, 'min': 0}
        total = sum(values)
        avg = total / len(values)
        std = round(stats_lib.stdev(values), 2) if len(values) > 1 else 0
        return {
            'count': len(values),
            'total': round(total, 2),
            'avg': round(avg, 2),
            'std': std,
            'max': round(max(values), 2),
            'min': round(min(values), 2),
        }

    # Class statistics only cover students who have at least one recorded score; accounts with no
    # scores at all (test accounts, newly added students) must not drag the averages down as zeros.
    rated = [
        row for row in scores_data
        if row['pretest_score'] is not None or row['posttest_scores'] or any(row['invideo_scores'])
    ] or scores_data
    pretest_col = [row['pretest_score'] for row in rated if row['pretest_score'] is not None]
    posttest_col = [row['posttest_value'] for row in rated]
    invideo_cols = [[row['invideo_values'][i] for row in rated] for i in range(6)]
    total_col = [row['total_score'] for row in rated]
    percent_col = [row['percent_value'] for row in rated]

    column_labels = ['ก่อนเรียน', 'หลังเรียน', '1', '2', '3', '4', '5', '6', 'รวม', 'ร้อยละ']
    columns = [_col_stats(pretest_col), _col_stats(posttest_col)] + [_col_stats(c) for c in invideo_cols] + [
        _col_stats(total_col), _col_stats(percent_col),
    ]

    column_max = [30, 30, 10, 10, 10, 10, 10, 10, 60, 100]
    for col, full in zip(columns, column_max):
        col['pct'] = round(col['avg'] / full * 100, 1) if col['count'] else 0

    summary_stats = {
        'student_count': len(rated),
        'columns': list(zip(column_labels, columns)),
        'total_col': columns[8],
        'percent_col': columns[9],
    }

    return render(request, 'courses/assessment_scores.html', {
        'scores_data': scores_data,
        'courses': courses,
        'summary_stats': summary_stats,
    })


@teacher_required
def teacher_charts(request):
    courses = _teacher_courses(request.user)
    students = User.objects.filter(
        enrollments__course__in=courses, role=User.Role.STUDENT,
    ).distinct()

    # --- Pre/post average per unit (post = posttest, falling back to retest) ---
    unit_labels, pre_avg, post_avg, unit_rows = [], [], [], []
    for course in courses:
        base = Attempt.objects.filter(
            quiz__lesson__course=course, student__in=students, submitted_at__isnull=False,
        )
        pre = base.filter(quiz__kind=Quiz.Kind.PRETEST).aggregate(a=Avg('score'), n=Count('id'))
        post = base.filter(quiz__kind__in=[Quiz.Kind.POSTTEST, Quiz.Kind.RETEST]).aggregate(a=Avg('score'), n=Count('id'))
        label = f'หน่วยที่ {course.unit_number}' if course.unit_number else course.title[:20]
        pre_v = round(pre['a'], 1) if pre['a'] is not None else None
        post_v = round(post['a'], 1) if post['a'] is not None else None
        unit_labels.append(label)
        pre_avg.append(pre_v)
        post_avg.append(post_v)
        unit_rows.append({
            'course': course, 'label': label, 'pre': pre_v, 'post': post_v,
            'pre_n': pre['n'], 'post_n': post['n'],
            'gain': round(post_v - pre_v, 1) if pre_v is not None and post_v is not None else None,
        })

    # --- Whole-course totals (recorded pre/post scores out of 30, in-course units out of 10) ---
    pre_all = students.filter(pretest_score__isnull=False).aggregate(a=Avg('pretest_score'))['a']
    post_all = students.filter(final_posttest_score__isnull=False).aggregate(a=Avg('final_posttest_score'))['a']
    unit_avg = {
        row['unit']: row['a'] for row in
        UnitScore.objects.filter(student__in=students).values('unit').annotate(a=Avg('score'))
    }
    during = [
        round(unit_avg[c.unit_number] * 10, 1) if c.unit_number in unit_avg else None for c in courses
    ]
    if pre_all is not None or post_all is not None:
        pre_v = round(pre_all / 30 * 100, 1) if pre_all is not None else None
        post_v = round(post_all / 30 * 100, 1) if post_all is not None else None
        unit_labels.append('ทั้งรายวิชา (เต็ม 30)')
        pre_avg.append(pre_v)
        post_avg.append(post_v)
        during.append(None)
        unit_rows.append({
            'course': None, 'label': 'ทั้งรายวิชา (เต็ม 30)', 'pre': pre_v, 'post': post_v,
            'pre_n': students.filter(pretest_score__isnull=False).count(),
            'post_n': students.filter(final_posttest_score__isnull=False).count(),
            'gain': round(post_v - pre_v, 1) if pre_v is not None and post_v is not None else None,
        })

    # --- Login usage: unique students per day over the last 30 days ---
    today = timezone.localdate()
    days = [today - timezone.timedelta(days=i) for i in range(29, -1, -1)]
    since = timezone.now() - timezone.timedelta(days=30)
    events = LoginEvent.objects.filter(user__in=students, logged_in_at__gte=since)
    per_day = {
        row['day']: row for row in events.annotate(
            day=TruncDate('logged_in_at', tzinfo=timezone.get_current_timezone()),
        ).values('day').annotate(logins=Count('id'), users=Count('user', distinct=True))
    }
    login_chart = {
        'labels': [d.strftime('%d/%m') for d in days],
        'logins': [per_day[d]['logins'] if d in per_day else 0 for d in days],
        'users': [per_day[d]['users'] if d in per_day else 0 for d in days],
    }

    usage_rows = list(
        students.annotate(login_count=Count('login_events')).order_by('-login_count', 'first_name')
    )
    never_logged_in = sum(1 for u in usage_rows if u.login_count == 0)

    return render(request, 'courses/teacher_charts.html', {
        'score_chart': {'labels': unit_labels, 'pre': pre_avg, 'post': post_avg, 'during': during},
        'login_chart': login_chart,
        'unit_rows': unit_rows,
        'usage_rows': usage_rows[:15],
        'student_total': len(usage_rows),
        'never_logged_in': never_logged_in,
        'login_total_30d': events.count(),
    })


@teacher_required
def scores_import(request):
    from accounts.score_import import ScoreImportError, import_scores

    result = None
    if request.method == 'POST':
        upload = request.FILES.get('xlsx')
        if not upload or not upload.name.lower().endswith('.xlsx'):
            messages.error(request, 'กรุณาเลือกไฟล์ .xlsx')
        elif upload.size > 5 * 1024 * 1024:
            messages.error(request, 'ไฟล์ใหญ่เกินไป (ไม่เกิน 5 MB)')
        else:
            try:
                result = import_scores(upload)
            except ScoreImportError as exc:
                messages.error(request, str(exc))
            else:
                if result['updated']:
                    messages.success(request, f'นำเข้าคะแนนสำเร็จ {result["updated"]} คน')
    return render(request, 'courses/scores_import.html', {'result': result})


def _pdf_link_callback(uri, rel):
    if uri.startswith(settings.STATIC_URL):
        path = finders.find(uri.replace(settings.STATIC_URL, '', 1))
        if path:
            return path
    return uri


@teacher_required
def student_score_pdf(request, student_id):
    courses = _teacher_courses(request.user)
    student = get_object_or_404(User, pk=student_id, role=User.Role.STUDENT)
    if not Enrollment.objects.filter(student=student, course__in=courses).exists():
        raise PermissionDenied('นักเรียนคนนี้ไม่ได้ลงทะเบียนในวิชาของคุณ')
    row = _build_student_score_row(student, courses)

    html = render_to_string('courses/student_score_pdf.html', {
        'student': student,
        'row': row,
        'teacher': request.user,
        'generated_at': timezone.now(),
    })

    buffer = io.BytesIO()
    pisa.CreatePDF(html, dest=buffer, link_callback=_pdf_link_callback)

    filename = f"คะแนน-{student.student_code or student.username}.pdf"
    ascii_filename = f"score-{student.student_code or student.username}.pdf"
    response = HttpResponse(buffer.getvalue(), content_type='application/pdf')
    response['Content-Disposition'] = (
        f'attachment; filename="{ascii_filename}"; '
        f"filename*=UTF-8''{quote(filename)}"
    )
    return response


@teacher_required
def student_report(request, course_pk, student_id):
    course = _get_owned_course(request, course_pk)
    student = get_object_or_404(User, pk=student_id, role=User.Role.STUDENT)
    if not Enrollment.objects.filter(course=course, student=student).exists():
        raise PermissionDenied('นักเรียนคนนี้ไม่ได้ลงทะเบียนในวิชานี้')
    lessons = course.lessons.all()
    results = [_lesson_result_for_student(lesson, student) for lesson in lessons]

    chart_data = {
        'labels': [entry['lesson'].title for entry in results],
        'pretest': [entry['pretest'].score if entry['pretest'] else None for entry in results],
        'video': [entry['video'].percent_watched if entry['video'] else 0 for entry in results],
        'invideo': [
            round(entry['invideo']['correct'] / entry['invideo']['total'] * 100, 1)
            if entry['invideo'] and entry['invideo']['total'] else None
            for entry in results
        ],
        'posttest': [entry['posttest'].score if entry['posttest'] else None for entry in results],
    }

    return render(request, 'courses/student_report.html', {
        'course': course, 'student': student, 'results': results, 'chart_data': chart_data,
    })


@teacher_required
@require_POST
def student_ai_summary(request, course_pk, student_id):
    course = _get_owned_course(request, course_pk)
    student = get_object_or_404(User, pk=student_id, role=User.Role.STUDENT)
    if not Enrollment.objects.filter(course=course, student=student).exists():
        raise PermissionDenied('นักเรียนคนนี้ไม่ได้ลงทะเบียนในวิชานี้')

    lessons = course.lessons.all()
    lines = []
    for lesson in lessons:
        entry = _lesson_result_for_student(lesson, student)
        pretest = f'{entry["pretest"].score}%' if entry['pretest'] else '-'
        posttest = f'{entry["posttest"].score}%' if entry['posttest'] else '-'
        video = f'{entry["video"].percent_watched}%' if entry['video'] else '0%'
        invideo = '-'
        if entry['invideo'] and entry['invideo']['total']:
            invideo = f'{entry["invideo"]["correct"]}/{entry["invideo"]["total"]}'
        lines.append(
            f'- บทเรียน "{lesson.title}": ก่อนเรียน {pretest}, '
            f'ดูวิดีโอ {video}, คำถามระหว่างวิดีโอ {invideo}, หลังเรียน {posttest}'
        )
    report_text = '\n'.join(lines) if lines else 'ยังไม่มีข้อมูลการเรียนในวิชานี้'

    system_prompt = (
        'คุณเป็นผู้ช่วยครูที่วิเคราะห์ผลการเรียนของนักเรียนตลอดทั้งรายวิชา '
        'สรุปภาพรวมความก้าวหน้า จุดแข็ง จุดที่ควรพัฒนา และคำแนะนำสำหรับครูในการช่วยเหลือนักเรียนคนนี้ '
        'เป็นภาษาไทย กระชับ ตรงประเด็น ความยาวไม่เกิน 250 คำ'
    )
    user_message = (
        f'นักเรียน: {student.first_name} {student.last_name}\n'
        f'รายวิชา: {course.title}\n\n'
        f'ผลการเรียนรายบทเรียน:\n{report_text}'
    )
    ok, text = ask_ai(system_prompt, user_message, max_tokens=1024)
    if not ok:
        return JsonResponse({'error': text}, status=502)
    return JsonResponse({'summary': text})


@teacher_required
def lesson_create(request, course_pk):
    course = _get_owned_course(request, course_pk)
    if request.method == 'POST':
        form = LessonForm(request.POST, request.FILES)
        if form.is_valid():
            lesson = form.save(commit=False)
            lesson.course = course
            lesson.save()
            messages.success(request, f'เพิ่มบทเรียน "{lesson.title}" แล้ว ตอนนี้มาสร้างแบบทดสอบก่อนเรียนกันเลย')
            return redirect('exams:quiz_manage', lesson_id=lesson.id, kind='pretest')
    else:
        form = LessonForm(initial={'order': course.lessons.count() + 1})
    return render(request, 'courses/lesson_form.html', {'form': form, 'course': course, 'is_new': True})


def _get_owned_lesson(request, pk):
    return get_object_or_404(Lesson, pk=pk, course__teacher=request.user)


@teacher_required
def lesson_edit(request, pk):
    lesson = _get_owned_lesson(request, pk)
    if request.method == 'POST':
        form = LessonForm(request.POST, request.FILES, instance=lesson)
        if form.is_valid():
            form.save()
            messages.success(request, 'บันทึกบทเรียนแล้ว')
            return redirect('courses:course_detail', pk=lesson.course.pk)
    else:
        form = LessonForm(instance=lesson)
    return render(request, 'courses/lesson_form.html', {
        'form': form, 'course': lesson.course, 'is_new': False, 'lesson': lesson,
    })


@teacher_required
def lesson_delete(request, pk):
    lesson = _get_owned_lesson(request, pk)
    if request.method == 'POST':
        course_pk = lesson.course.pk
        title = lesson.title
        lesson.delete()
        messages.success(request, f'ลบบทเรียน "{title}" แล้ว')
        return redirect('courses:course_detail', pk=course_pk)
    return render(request, 'courses/lesson_confirm_delete.html', {'lesson': lesson})


def _lesson_access(request, lesson):
    course = lesson.course
    is_teacher_owner = request.user.is_teacher and course.teacher_id == request.user.id
    is_enrolled_student = request.user.is_student and Enrollment.objects.filter(
        student=request.user, course=course
    ).exists()
    if not (is_teacher_owner or is_enrolled_student):
        raise PermissionDenied('คุณไม่มีสิทธิ์เข้าถึงบทเรียนนี้')
    return is_teacher_owner, is_enrolled_student


@login_required
def lesson_detail(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)
    course = lesson.course
    is_teacher_owner, is_enrolled_student = _lesson_access(request, lesson)

    quizzes = {q.kind: q for q in lesson.quizzes.all()}
    pretest_quiz = quizzes.get('pretest')
    posttest_quiz = quizzes.get('posttest')
    invideo_quiz = quizzes.get('invideo')
    retest_quiz = quizzes.get('retest')

    pretest = None
    final = None
    unit = None
    posttest_attempt = None
    progress = None
    invideo_questions = []
    video_locked = False
    posttest_locked = False

    if is_enrolled_student:
        student = request.user
        progress, _ = VideoProgress.objects.get_or_create(student=student, lesson=lesson)
        pretest = pretest_state(student, program_lessons(student, course.teacher_id))
        video_locked = pretest['pending']
        final = final_posttest_state(student, course.teacher_id)
        unit = next(u for u in final['units'] if u['course'].id == course.id)
        # The end-of-unit quiz is offered on every lesson of the unit.
        posttest_quiz = unit['quiz_lesson'].quizzes.get(kind=Quiz.Kind.POSTTEST) if unit['quiz_lesson'] else None
        if posttest_quiz:
            posttest_attempt = Attempt.objects.filter(student=student, quiz=posttest_quiz).first()
            posttest_locked = video_locked or not unit['video_done']

        if invideo_quiz:
            answered_qids = set()
            invideo_attempt = Attempt.objects.filter(student=student, quiz=invideo_quiz).first()
            if invideo_attempt:
                answered_qids = set(invideo_attempt.answers.values_list('question_id', flat=True))
            for q in invideo_quiz.questions.all():
                invideo_questions.append({
                    'id': q.id,
                    'text': q.text,
                    'trigger_time': q.trigger_time or 0,
                    'answered': q.id in answered_qids,
                    'choices': [{'id': c.id, 'text': c.text} for c in q.choices.all()],
                })
    else:
        # Teacher preview: show everything unlocked, no progress tracking saved.
        progress = VideoProgress(watched_seconds=0, duration_seconds=0)
        if invideo_quiz:
            for q in invideo_quiz.questions.all():
                invideo_questions.append({
                    'id': q.id, 'text': q.text, 'trigger_time': q.trigger_time or 0,
                    'answered': False,
                    'choices': [{'id': c.id, 'text': c.text} for c in q.choices.all()],
                })

    board_messages = lesson.messages.select_related('author')
    resources = list(lesson.resources.all())

    return render(request, 'courses/lesson_detail.html', {
        'resources': resources,
        'lesson': lesson, 'course': course,
        'is_teacher_owner': is_teacher_owner, 'is_enrolled_student': is_enrolled_student,
        'pretest_quiz': pretest_quiz, 'posttest_quiz': posttest_quiz, 'invideo_quiz': invideo_quiz,
        'retest_quiz': retest_quiz, 'pretest': pretest, 'final': final, 'unit': unit,
        'posttest_attempt': posttest_attempt,
        'progress': progress, 'video_locked': video_locked, 'posttest_locked': posttest_locked,
        'invideo_questions': invideo_questions, 'board_messages': board_messages,
    })


@teacher_required
def lesson_resources(request, pk):
    lesson = _get_owned_lesson(request, pk)
    if request.method == 'POST':
        form = LessonResourceForm(request.POST, request.FILES)
        if form.is_valid():
            resource = form.save(commit=False)
            resource.lesson = lesson
            resource.save()
            messages.success(request, f'เพิ่ม{resource.get_kind_display()}แล้ว')
            return redirect('courses:lesson_resources', pk=lesson.pk)
    else:
        form = LessonResourceForm()
    return render(request, 'courses/lesson_resources.html', {
        'lesson': lesson, 'course': lesson.course, 'form': form,
        'resources': lesson.resources.all(),
    })


@teacher_required
@require_POST
def lesson_resource_delete(request, pk):
    resource = get_object_or_404(LessonResource, pk=pk, lesson__course__teacher=request.user)
    lesson_pk = resource.lesson_id
    resource.file.delete(save=False)
    resource.delete()
    messages.success(request, 'ลบเอกสารแล้ว')
    return redirect('courses:lesson_resources', pk=lesson_pk)


def _serialize_message(message):
    return {
        'id': message.id,
        'author_name': f'{message.author.first_name} {message.author.last_name}'.strip() or message.author.username,
        'is_teacher': message.author.is_teacher,
        'text': message.text,
        'created_at': timezone.localtime(message.created_at).strftime('%d/%m/%Y %H:%M'),
    }


@login_required
def lesson_board(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)
    _lesson_access(request, lesson)

    if request.method == 'POST':
        try:
            payload = json.loads(request.body)
            text = payload.get('text', '').strip()
        except (ValueError, json.JSONDecodeError):
            return JsonResponse({'error': 'invalid payload'}, status=400)
        if not text:
            return JsonResponse({'error': 'ข้อความว่างเปล่า'}, status=400)
        message = Message.objects.create(lesson=lesson, author=request.user, text=text[:2000])
        return JsonResponse({'message': _serialize_message(message)})

    after_id = request.GET.get('after_id')
    qs = lesson.messages.select_related('author')
    if after_id:
        qs = qs.filter(id__gt=after_id)
    return JsonResponse({'messages': [_serialize_message(m) for m in qs]})


@student_required
@require_POST
def update_video_progress(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)
    if not Enrollment.objects.filter(student=request.user, course=lesson.course).exists():
        return JsonResponse({'error': 'not enrolled'}, status=403)
    try:
        payload = json.loads(request.body)
        position = float(payload.get('position', 0))
        duration = float(payload.get('duration', 0))
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({'error': 'invalid payload'}, status=400)

    if pretest_pending(request.user, lesson.course.teacher_id):
        return JsonResponse({'error': 'กรุณาทำแบบทดสอบก่อนเรียนก่อน'}, status=403)

    progress, _ = VideoProgress.objects.get_or_create(student=request.user, lesson=lesson)
    progress.watched_seconds = max(progress.watched_seconds, position)
    if duration:
        progress.duration_seconds = duration
    if progress.duration_seconds and progress.watched_seconds / progress.duration_seconds >= 0.9:
        progress.completed = True
    progress.save()
    return JsonResponse({
        'percent_watched': progress.percent_watched,
        'completed': progress.completed,
        'unit_videos_done': unit_of(request.user, lesson)['video_done'],
    })


@login_required
@require_POST
def lesson_ai_ask(request, pk):
    lesson = get_object_or_404(Lesson, pk=pk)
    _lesson_access(request, lesson)

    try:
        payload = json.loads(request.body)
        question = payload.get('question', '').strip()
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({'error': 'invalid payload'}, status=400)
    if not question:
        return JsonResponse({'error': 'กรุณาพิมพ์คำถาม'}, status=400)

    reference_text = lesson.content_notes.strip() or '(ครูยังไม่ได้เพิ่มเนื้อหาละเอียดสำหรับบทเรียนนี้)'
    system_prompt = (
        'คุณเป็นผู้ช่วยสอนประจำบทเรียน "{lesson}" ในวิชา "{course}" เท่านั้น\n'
        'กฎการตอบ:\n'
        '1. ตอบโดยอ้างอิงจาก "เนื้อหาอ้างอิงบทเรียน" ที่ให้มาเป็นหลัก และความรู้ทั่วไปด้านการเขียนโปรแกรมเชิงวัตถุ '
        'ที่เกี่ยวข้องกับหัวข้อของบทเรียนนี้เท่านั้น\n'
        '2. หากคำถามไม่เกี่ยวกับเนื้อหาบทเรียนนี้หรือไม่เกี่ยวกับการเขียนโปรแกรมเชิงวัตถุ '
        'ให้ปฏิเสธอย่างสุภาพและแนะนำให้ไปถามครูผู้สอนแทน อย่าตอบคำถามนอกเรื่อง\n'
        '3. ตอบเป็นภาษาไทย กระชับ เข้าใจง่าย ยกตัวอย่างประกอบเมื่อเหมาะสม ความยาวไม่เกิน 200 คำ'
    ).format(course=lesson.course.title, lesson=lesson.title)
    user_message = (
        f'คำอธิบายรายวิชา: {lesson.course.description}\n\n'
        f'คำอธิบายบทเรียนโดยย่อ: {lesson.description}\n\n'
        f'เนื้อหาอ้างอิงบทเรียน:\n{reference_text}\n\n'
        f'คำถามของนักเรียน: {question}'
    )

    ok, text = ask_ai(system_prompt, user_message, max_tokens=700)
    if not ok:
        return JsonResponse({'error': text}, status=502)
    return JsonResponse({'answer': text})


CODE_LANGUAGES = {
    'csharp': {'id': 51, 'label': 'C#', 'starter': (
        'using System;\n'
        '\n'
        'class Student\n'
        '{\n'
        '    public string Name;\n'
        '    public Student(string name) { Name = name; }\n'
        '    public string Greet() { return "สวัสดี " + Name; }\n'
        '}\n'
        '\n'
        'class Program\n'
        '{\n'
        '    static void Main()\n'
        '    {\n'
        '        Console.WriteLine(new Student("OOP").Greet());\n'
        '    }\n'
        '}\n'
    )},
    'java': {'id': 62, 'label': 'Java', 'starter': (
        'public class Main {\n'
        '    public static void main(String[] args) {\n'
        '        System.out.println("Hello, OOP!");\n'
        '    }\n'
        '}\n'
    )},
    'python': {'id': 71, 'label': 'Python', 'starter': (
        'class Student:\n'
        '    def __init__(self, name):\n'
        '        self.name = name\n'
        '\n'
        '    def greet(self):\n'
        '        return f"Hello, {self.name}!"\n'
        '\n'
        'print(Student("OOP").greet())\n'
    )},
}
MAX_CODE_CHARS = 20000
MAX_STDIN_CHARS = 5000


# Judge0 rejects any non-ASCII (Thai) text unless it travels as base64.
def _to_base64(text):
    return base64.b64encode(text.encode()).decode('ascii')


def _from_base64(text):
    return base64.b64decode(text or '').decode(errors='replace')


@student_required
def code_room(request):
    return render(request, 'courses/code_room.html', {
        'languages': {key: {'label': v['label'], 'starter': v['starter']} for key, v in CODE_LANGUAGES.items()},
    })


@student_required
@require_POST
def code_run(request):
    import requests

    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'error': 'รูปแบบข้อมูลไม่ถูกต้อง'}, status=400)

    language = CODE_LANGUAGES.get(payload.get('language'))
    code = payload.get('code') or ''
    stdin = payload.get('stdin') or ''
    if not language:
        return JsonResponse({'error': 'ภาษาไม่ถูกต้อง'}, status=400)
    if not code.strip():
        return JsonResponse({'error': 'กรุณาเขียนโค้ดก่อนกดรัน'}, status=400)
    if len(code) > MAX_CODE_CHARS or len(stdin) > MAX_STDIN_CHARS:
        return JsonResponse({'error': 'โค้ดหรืออินพุตยาวเกินกำหนด'}, status=400)

    headers = {'Content-Type': 'application/json'}
    if settings.JUDGE0_AUTH_TOKEN:
        headers['X-Auth-Token'] = settings.JUDGE0_AUTH_TOKEN
    try:
        resp = requests.post(
            f'{settings.JUDGE0_URL}/submissions?base64_encoded=true&wait=true',
            headers=headers, timeout=25,
            json={'source_code': _to_base64(code), 'language_id': language['id'], 'stdin': _to_base64(stdin)},
        )
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError):
        return JsonResponse({'error': 'ไม่สามารถเชื่อมต่อตัวรันโค้ดได้ในขณะนี้ ลองใหม่อีกครั้ง'}, status=502)

    return JsonResponse({
        'status': (data.get('status') or {}).get('description', ''),
        'stdout': _from_base64(data.get('stdout')),
        'stderr': _from_base64(data.get('stderr')),
        'compile_output': _from_base64(data.get('compile_output')),
        'time': data.get('time'),
        'memory': data.get('memory'),
    })
