import json
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.decorators import student_required, teacher_required
from courses.models import Course, Enrollment, Lesson
from oopelearn.ai import ask_ai

from .assessments import (
    BOSS_KINDS, PROGRAM_KINDS, boss_ready, final_posttest_state, pretest_pending, program_lessons,
    program_quizzes, program_status, record_program_score, unit_checklist, unit_of,
)
from .docx_import import parse_pretest_bank
from .forms import QuestionForm
from .models import Attempt, BossBattleResult, Choice, Question, Quiz

PRETEST_DOCX_RELPATH = 'pretest/pretest.docx'
BOSS_BATTLE_QUESTION_LIMIT = 8
BOSS_BATTLE_BOSS_HP = 100
BOSS_BATTLE_STUDENT_HP = 100
BOSS_BATTLE_DAMAGE_PER_CORRECT = 20
BOSS_BATTLE_DAMAGE_PER_WRONG = 20

KIND_LABELS = dict(Quiz.Kind.choices)
WIZARD_ORDER = [Quiz.Kind.PRETEST, Quiz.Kind.INVIDEO, Quiz.Kind.POSTTEST]


def _get_owned_lesson(request, lesson_id):
    return get_object_or_404(Lesson, pk=lesson_id, course__teacher=request.user)


def _valid_kind(kind):
    if kind not in Quiz.Kind.values:
        raise PermissionDenied('ประเภทแบบทดสอบไม่ถูกต้อง')
    return kind


@teacher_required
def pretest_import(request):
    docx_path = Path(settings.MEDIA_ROOT) / PRETEST_DOCX_RELPATH
    docx_exists = docx_path.exists()
    bank = {}
    parse_error = None
    if docx_exists:
        try:
            bank = parse_pretest_bank(docx_path)
        except Exception:
            parse_error = 'ไม่สามารถอ่านไฟล์ pretest.docx ได้ กรุณาตรวจสอบรูปแบบไฟล์'

    TITLES = {
        'pretest': 'แบบทดสอบก่อนเรียน',
        'retest': 'แบบทดสอบหลังเรียน',
    }

    if request.method == 'POST':
        if not docx_exists or parse_error:
            messages.error(request, parse_error or 'ไม่พบไฟล์ pretest.docx')
            return redirect('exams:pretest_import')

        target_kind = request.POST.get('target_kind', 'pretest')
        if target_kind not in TITLES:
            raise PermissionDenied('ประเภทแบบทดสอบไม่ถูกต้อง')

        # The pretest/posttest is one 30-question exam: the file's questions are
        # grouped by unit and each group is stored on that unit's first lesson.
        imported, skipped = 0, []
        with transaction.atomic():
            for course in Course.objects.filter(teacher=request.user):
                questions = bank.get(course.unit_number, []) if course.unit_number else []
                if not questions:
                    continue
                lesson = course.lessons.order_by('order').first()
                if not lesson or any(q['answer_index'] is None or len(q['choices']) != 4 for q in questions):
                    skipped.append(course.title)
                    continue
                quiz, _ = Quiz.objects.get_or_create(lesson=lesson, kind=target_kind)
                quiz.title = f'{TITLES[target_kind]} {course.title}'
                quiz.source_file = PRETEST_DOCX_RELPATH
                quiz.save()
                quiz.questions.all().delete()
                for q in questions:
                    question = Question.objects.create(quiz=quiz, text=q['text'], order=q['num'])
                    for idx, ctext in enumerate(q['choices']):
                        Choice.objects.create(
                            question=question, text=ctext, order=idx,
                            is_correct=(idx == q['answer_index']),
                        )
                imported += len(questions)
        if imported:
            messages.success(request, f'นำเข้า{TITLES[target_kind]} {imported} ข้อแล้ว')
        else:
            messages.error(request, 'ไม่พบวิชา "หน่วยที่ N" ที่ตรงกับคำถามในไฟล์ pretest.docx')
        if skipped:
            messages.warning(request, 'ข้ามวิชาที่ยังไม่มีบทเรียนหรือข้อมูลคำถามไม่ครบ: ' + ', '.join(skipped))
        return redirect('exams:pretest_import')

    rows = []
    courses = sorted(
        Course.objects.filter(teacher=request.user),
        key=lambda c: (c.unit_number is None, c.unit_number or 0, c.created_at),
    )
    for course in courses:
        lesson = course.lessons.order_by('order').first()
        counts = {
            kind: Question.objects.filter(quiz__lesson=lesson, quiz__kind=kind).count() if lesson else 0
            for kind in TITLES
        }
        unit_quiz_lesson = (
            Lesson.objects.filter(course=course, quizzes__kind=Quiz.Kind.POSTTEST, quizzes__questions__isnull=False)
            .order_by('order').first()
        )
        rows.append({
            'course': course,
            'lesson': lesson,
            'pretest_count': counts['pretest'],
            'retest_count': counts['retest'],
            'unit_quiz_lesson': unit_quiz_lesson,
            'unit_quiz_count': Question.objects.filter(
                quiz__lesson__course=course, quiz__kind=Quiz.Kind.POSTTEST,
            ).count(),
            'available_count': len(bank.get(course.unit_number, [])) if course.unit_number else 0,
        })

    lessons = [r['lesson'] for r in rows if r['lesson']]
    pretest_questions = [
        q for quiz in program_quizzes(lessons, Quiz.Kind.PRETEST)
        for q in quiz.questions.prefetch_related('choices').order_by('order', 'id')
    ]

    return render(request, 'exams/pretest_import.html', {
        'rows': rows, 'docx_exists': docx_exists, 'parse_error': parse_error,
        'pretest_questions': pretest_questions,
        'available_total': sum(len(v) for v in bank.values()),
        'pretest_total': sum(r['pretest_count'] for r in rows),
        'retest_total': sum(r['retest_count'] for r in rows),
    })


@teacher_required
def quiz_manage(request, lesson_id, kind):
    lesson = _get_owned_lesson(request, lesson_id)
    kind = _valid_kind(kind)
    quiz, _ = Quiz.objects.get_or_create(lesson=lesson, kind=kind)
    questions = quiz.questions.prefetch_related('choices')

    step_index = WIZARD_ORDER.index(kind) if kind in WIZARD_ORDER else None
    next_kind = (
        WIZARD_ORDER[step_index + 1] if step_index is not None and step_index + 1 < len(WIZARD_ORDER) else None
    )

    return render(request, 'exams/quiz_manage.html', {
        'lesson': lesson, 'quiz': quiz, 'questions': questions,
        'kind': kind, 'kind_label': KIND_LABELS[kind],
        'next_kind': next_kind, 'next_kind_label': KIND_LABELS.get(next_kind),
        'wizard_step': (step_index + 1) if step_index is not None else None, 'wizard_total': len(WIZARD_ORDER),
    })


@teacher_required
def question_add(request, lesson_id, kind):
    lesson = _get_owned_lesson(request, lesson_id)
    kind = _valid_kind(kind)
    quiz, _ = Quiz.objects.get_or_create(lesson=lesson, kind=kind)
    requires_trigger = kind == Quiz.Kind.INVIDEO
    if request.method == 'POST':
        form = QuestionForm(request.POST, requires_trigger_time=requires_trigger)
        if form.is_valid():
            _save_question(quiz, form, order=quiz.question_count + 1)
            messages.success(request, 'เพิ่มคำถามแล้ว')
            return redirect('exams:quiz_manage', lesson_id=lesson.id, kind=kind)
    else:
        form = QuestionForm(requires_trigger_time=requires_trigger)
    return render(request, 'exams/question_form.html', {
        'form': form, 'lesson': lesson, 'kind': kind, 'kind_label': KIND_LABELS[kind], 'is_new': True,
    })


def _save_question(quiz, form, order):
    question = Question.objects.create(
        quiz=quiz,
        text=form.cleaned_data['text'],
        trigger_time=form.cleaned_data.get('trigger_time'),
        order=order,
        is_true_false=(form.cleaned_data['question_type'] == 'tf'),
    )
    correct = form.cleaned_data['correct_choice']
    for i in range(1, 5):
        text = form.cleaned_data.get(f'choice_{i}')
        if text:
            Choice.objects.create(question=question, text=text, is_correct=(str(i) == correct), order=i)
    return question


@teacher_required
def question_edit(request, pk):
    question = get_object_or_404(Question, pk=pk, quiz__lesson__course__teacher=request.user)
    kind = question.quiz.kind
    requires_trigger = kind == Quiz.Kind.INVIDEO
    choices = list(question.choices.all())
    if request.method == 'POST':
        form = QuestionForm(request.POST, requires_trigger_time=requires_trigger)
        if form.is_valid():
            question.text = form.cleaned_data['text']
            question.trigger_time = form.cleaned_data.get('trigger_time')
            question.is_true_false = form.cleaned_data['question_type'] == 'tf'
            question.save()
            question.choices.all().delete()
            correct = form.cleaned_data['correct_choice']
            for i in range(1, 5):
                text = form.cleaned_data.get(f'choice_{i}')
                if text:
                    Choice.objects.create(question=question, text=text, is_correct=(str(i) == correct), order=i)
            messages.success(request, 'บันทึกคำถามแล้ว')
            return redirect('exams:quiz_manage', lesson_id=question.quiz.lesson_id, kind=kind)
    else:
        initial = {
            'text': question.text, 'trigger_time': question.trigger_time,
            'question_type': 'tf' if question.is_true_false else 'mc',
        }
        correct_choice = '1'
        for i, choice in enumerate(choices[:4], start=1):
            initial[f'choice_{i}'] = choice.text
            if choice.is_correct:
                correct_choice = str(i)
        initial['correct_choice'] = correct_choice
        form = QuestionForm(initial=initial, requires_trigger_time=requires_trigger)
    return render(request, 'exams/question_form.html', {
        'form': form, 'lesson': question.quiz.lesson, 'kind': kind, 'kind_label': KIND_LABELS[kind],
        'is_new': False, 'question': question,
    })


@teacher_required
def question_delete(request, pk):
    question = get_object_or_404(Question, pk=pk, quiz__lesson__course__teacher=request.user)
    lesson_id = question.quiz.lesson_id
    kind = question.quiz.kind
    if request.method == 'POST':
        question.delete()
        messages.success(request, 'ลบคำถามแล้ว')
        return redirect('exams:quiz_manage', lesson_id=lesson_id, kind=kind)
    return render(request, 'exams/question_confirm_delete.html', {'question': question})


def _boss_lesson(request, lesson_id):
    """An enrolled lesson whose boss battle this student has unlocked.

    Every boss endpoint goes through here, because answering reveals the answer.
    """
    lesson = _get_enrolled_lesson(request, lesson_id)
    if pretest_pending(request.user, lesson.course.teacher_id) or not boss_ready(request.user, lesson):
        raise PermissionDenied('กรุณาดูวิดีโอและทำแบบทดสอบท้ายหน่วยก่อนปราบบอส')
    return lesson


def _boss_hits_key(lesson):
    return f'boss_hits_{lesson.id}'


def _get_enrolled_lesson(request, lesson_id):
    lesson = get_object_or_404(Lesson, pk=lesson_id)
    if not Enrollment.objects.filter(student=request.user, course=lesson.course).exists():
        raise PermissionDenied('คุณไม่ได้ลงทะเบียนในวิชานี้')
    return lesson


def _record_answers(student, quiz, questions, data):
    attempt, _ = Attempt.objects.get_or_create(student=student, quiz=quiz)
    attempt.answers.all().delete()
    for question in questions:
        choice_id = data.get(f'question_{question.id}', '')
        if not choice_id.isdigit():
            continue
        choice = question.choices.filter(pk=choice_id).first()
        if choice:
            attempt.answers.create(question=question, choice=choice, is_correct=choice.is_correct)
    attempt.submitted_at = timezone.now()
    attempt.save(update_fields=['submitted_at'])
    attempt.recompute_score()
    return attempt


def _quizzes_to_take(student, lesson, kind):
    """The quizzes one exam page covers, after checking the student may open it.

    The pretest and final posttest cover every unit; other kinds cover one lesson.
    """
    teacher_id = lesson.course.teacher_id
    if kind == Quiz.Kind.PRETEST:
        return program_quizzes(program_lessons(student, teacher_id), kind)
    if kind == Quiz.Kind.RETEST:
        if final_posttest_state(student, teacher_id)['locked']:
            raise PermissionDenied('กรุณาเรียนให้ครบทุกหน่วยก่อนทำแบบทดสอบหลังเรียน')
        return program_quizzes(program_lessons(student, teacher_id), kind)
    if pretest_pending(student, teacher_id):
        raise PermissionDenied('กรุณาทำแบบทดสอบก่อนเรียนก่อน')
    if kind == Quiz.Kind.POSTTEST and not unit_of(student, lesson)['video_done']:
        raise PermissionDenied('กรุณาดูวิดีโอของหน่วยนี้ให้ครบก่อนทำแบบทดสอบท้ายหน่วย')
    return [get_object_or_404(Quiz, lesson=lesson, kind=kind)]


@student_required
def quiz_take(request, lesson_id, kind):
    lesson = _get_enrolled_lesson(request, lesson_id)
    kind = _valid_kind(kind)
    quizzes = _quizzes_to_take(request.user, lesson, kind)
    if kind in PROGRAM_KINDS:
        status = program_status(request.user, quizzes)
        if status['done']:
            messages.info(request, f'คุณทำ{KIND_LABELS[kind]}ไปแล้ว ทำได้ครั้งเดียว')
            return redirect('exams:attempt_result', pk=status['attempt'].pk)
    sections = [
        {'quiz': quiz, 'questions': list(quiz.questions.prefetch_related('choices').order_by('trigger_time', 'order', 'id'))}
        for quiz in quizzes
    ]
    questions = [q for section in sections for q in section['questions']]

    if request.method == 'POST' and questions:
        with transaction.atomic():
            attempts = [
                _record_answers(request.user, section['quiz'], section['questions'], request.POST)
                for section in sections
            ]
            correct = sum(attempt.correct_count for attempt in attempts)
            score = round(correct / len(questions) * 100, 1)
            if kind in PROGRAM_KINDS:
                record_program_score(request.user, kind, correct, len(questions))
        attempt = next((a for a in attempts if a.quiz.lesson_id == lesson.id), attempts[0])
        messages.success(request, f'ส่งคำตอบแล้ว ตอบถูก {correct} จาก {len(questions)} ข้อ ({score}%)')
        return redirect('exams:attempt_result', pk=attempt.pk)

    return render(request, 'exams/quiz_take.html', {
        'lesson': lesson, 'questions': questions, 'kind': kind, 'kind_label': KIND_LABELS[kind],
        'is_program_exam': kind in PROGRAM_KINDS,
    })


def _attempt_group(attempt):
    """All attempts that together make up the exam this attempt belongs to."""
    quiz = attempt.quiz
    if quiz.kind not in PROGRAM_KINDS:
        return [attempt]
    lessons = program_lessons(attempt.student, quiz.lesson.course.teacher_id)
    attempts = {
        a.quiz_id: a
        for a in Attempt.objects.filter(student=attempt.student, quiz__in=program_quizzes(lessons, quiz.kind))
    }
    group = [attempts[q.id] for q in program_quizzes(lessons, quiz.kind) if q.id in attempts]
    return group or [attempt]


def _review(attempts):
    review = []
    for attempt in attempts:
        answers = {a.question_id: a for a in attempt.answers.select_related('choice')}
        for question in attempt.quiz.questions.prefetch_related('choices').order_by('trigger_time', 'order', 'id'):
            answer = answers.get(question.id)
            review.append({
                'question': question,
                'chosen_choice': answer.choice if answer else None,
                'correct_choice': next((c for c in question.choices.all() if c.is_correct), None),
                'is_correct': answer.is_correct if answer else False,
            })
    return review


@student_required
def attempt_result(request, pk):
    attempt = get_object_or_404(Attempt, pk=pk, student=request.user)
    quiz = attempt.quiz
    review = _review(_attempt_group(attempt))
    correct = sum(item['is_correct'] for item in review)
    final = unit = None
    if quiz.kind == Quiz.Kind.POSTTEST:
        final = final_posttest_state(request.user, quiz.lesson.course.teacher_id)
        unit = unit_of(request.user, quiz.lesson)

    return render(request, 'exams/attempt_result.html', {
        'attempt': attempt, 'quiz': quiz, 'lesson': quiz.lesson,
        'kind_label': KIND_LABELS[quiz.kind], 'review': review,
        'correct_count': correct, 'score': round(correct / len(review) * 100, 1) if review else 0,
        'is_program_exam': quiz.kind in PROGRAM_KINDS, 'final': final, 'unit': unit,
        'show_answers': quiz.kind != Quiz.Kind.PRETEST,
    })


@student_required
@require_POST
def attempt_ai_summary(request, pk):
    attempt = get_object_or_404(Attempt, pk=pk, student=request.user)
    quiz = attempt.quiz
    if quiz.kind == Quiz.Kind.PRETEST:
        # An analysis would reveal the answers to the final posttest.
        raise PermissionDenied('แบบทดสอบก่อนเรียนไม่มีการเฉลย')

    review = _review(_attempt_group(attempt))
    score = round(sum(item['is_correct'] for item in review) / len(review) * 100, 1) if review else 0
    lines = []
    for item in review:
        lines.append(
            f'- คำถาม: {item["question"].text}\n'
            f'  คำตอบที่เลือก: {item["chosen_choice"].text if item["chosen_choice"] else "(ไม่ได้ตอบ)"} '
            f'({"ถูก" if item["is_correct"] else "ผิด"})\n'
            f'  คำตอบที่ถูกต้อง: {item["correct_choice"].text if item["correct_choice"] else "-"}'
        )
    qa_text = '\n'.join(lines) if lines else 'นักเรียนยังไม่ได้ตอบคำถามใด ๆ'

    system_prompt = (
        'คุณเป็นผู้ช่วยสอนที่วิเคราะห์ผลการทำแบบทดสอบของนักเรียน '
        'สรุปจุดแข็งและจุดที่ควรปรับปรุงจากคำตอบที่ให้มา เป็นภาษาไทย '
        'กระชับ ให้กำลังใจ และให้คำแนะนำที่นำไปปฏิบัติได้จริง ความยาวไม่เกิน 200 คำ'
    )
    user_message = (
        f'บทเรียน: {"ทุกหน่วยการเรียนรู้" if quiz.kind in PROGRAM_KINDS else quiz.lesson.title}\n'
        f'ประเภทแบบทดสอบ: {KIND_LABELS[quiz.kind]}\n'
        f'คะแนนรวม: {score}%\n\n'
        f'รายละเอียดคำตอบ:\n{qa_text}'
    )
    ok, text = ask_ai(system_prompt, user_message, max_tokens=1024)
    if not ok:
        return JsonResponse({'error': text}, status=502)
    return JsonResponse({'summary': text})


def boss_battle_question_pool(lesson):
    return list(
        Question.objects.filter(quiz__lesson=lesson, quiz__kind__in=BOSS_KINDS)
        .prefetch_related('choices')
        .order_by('?')[:BOSS_BATTLE_QUESTION_LIMIT]
    )


@student_required
def boss_battle_hub(request):
    student = request.user
    enrolled_courses = Course.objects.filter(enrollments__student=student)
    lessons = list(
        Lesson.objects.filter(
            course__in=enrolled_courses, quizzes__kind__in=BOSS_KINDS, quizzes__questions__isnull=False,
        ).distinct().select_related('course')
    )
    lessons.sort(key=lambda l: (
        l.course.unit_number is None, l.course.unit_number or 0, l.course.created_at, l.order,
    ))

    unit_by_course = {u['course'].id: u for u in unit_checklist(student, lessons)}
    result_by_lesson = {
        r.lesson_id: r
        for r in BossBattleResult.objects.filter(student=student, lesson__in=lessons)
    }

    stages = []
    for idx, lesson in enumerate(lessons, 1):
        unit = unit_by_course[lesson.course_id]
        result = result_by_lesson.get(lesson.id)
        stages.append({
            'number': idx,
            'lesson': lesson,
            'locked': not (unit['video_done'] and unit['quiz_done']),
            'won': bool(result and result.won),
            'play_count': result.play_count if result else 0,
        })

    return render(request, 'exams/boss_battle_hub.html', {'stages': stages})


@student_required
def boss_battle_play(request, lesson_id):
    lesson = _boss_lesson(request, lesson_id)
    questions = boss_battle_question_pool(lesson)
    if not questions:
        raise PermissionDenied('บทเรียนนี้ยังไม่มีคลังคำถามสำหรับด่านบอส')

    questions_payload = [
        {
            'id': q.id,
            'text': q.text,
            'choices': [{'id': c.id, 'text': c.text} for c in q.choices.all()],
        }
        for q in questions
    ]

    result = BossBattleResult.objects.filter(student=request.user, lesson=lesson).first()
    request.session[_boss_hits_key(lesson)] = 0

    return render(request, 'exams/boss_battle.html', {
        'lesson': lesson,
        'questions_payload': questions_payload,
        'result': result,
        'boss_hp': BOSS_BATTLE_BOSS_HP,
        'student_hp': BOSS_BATTLE_STUDENT_HP,
        'dmg_correct': BOSS_BATTLE_DAMAGE_PER_CORRECT,
        'dmg_wrong': BOSS_BATTLE_DAMAGE_PER_WRONG,
    })


@student_required
@require_POST
def boss_battle_answer(request, lesson_id):
    lesson = _boss_lesson(request, lesson_id)
    try:
        payload = json.loads(request.body)
        question_id = int(payload.get('question_id'))
        choice_id = int(payload.get('choice_id'))
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({'error': 'invalid payload'}, status=400)

    question = get_object_or_404(
        Question, pk=question_id, quiz__lesson=lesson, quiz__kind__in=BOSS_KINDS,
    )
    choice = get_object_or_404(Choice, pk=choice_id, question=question)
    correct_choice = question.choices.filter(is_correct=True).first()
    if choice.is_correct:
        key = _boss_hits_key(lesson)
        request.session[key] = request.session.get(key, 0) + 1
    return JsonResponse({
        'is_correct': choice.is_correct,
        'correct_choice_id': correct_choice.id if correct_choice else None,
        'correct_choice_text': correct_choice.text if correct_choice else '',
    })


@student_required
@require_POST
def boss_battle_finish(request, lesson_id):
    lesson = _boss_lesson(request, lesson_id)
    try:
        payload = json.loads(request.body)
        won = bool(payload.get('won'))
        boss_hp_left = max(0, int(payload.get('boss_hp_left', 0)))
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({'error': 'invalid payload'}, status=400)

    # A win has to be backed by correct answers the server itself checked.
    hits = request.session.pop(_boss_hits_key(lesson), 0)
    if won and hits * BOSS_BATTLE_DAMAGE_PER_CORRECT < BOSS_BATTLE_BOSS_HP:
        return JsonResponse({'error': 'จำนวนคำตอบที่ถูกต้องยังไม่พอปราบบอส'}, status=400)

    result, _ = BossBattleResult.objects.get_or_create(student=request.user, lesson=lesson)
    result.play_count += 1
    if won and (not result.won or boss_hp_left < result.best_boss_hp_left):
        result.best_boss_hp_left = boss_hp_left
    if won:
        result.won = True
    result.save()

    return JsonResponse({'won': result.won, 'best_boss_hp_left': result.best_boss_hp_left})


@student_required
@require_POST
def invideo_answer(request, lesson_id):
    lesson = _get_enrolled_lesson(request, lesson_id)
    quiz = get_object_or_404(Quiz, lesson=lesson, kind=Quiz.Kind.INVIDEO)
    try:
        payload = json.loads(request.body)
        question_id = int(payload.get('question_id'))
        choice_id = int(payload.get('choice_id'))
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({'error': 'invalid payload'}, status=400)

    question = get_object_or_404(Question, pk=question_id, quiz=quiz)
    choice = get_object_or_404(Choice, pk=choice_id, question=question)

    attempt, _ = Attempt.objects.get_or_create(student=request.user, quiz=quiz)
    answer, created = attempt.answers.get_or_create(
        question=question, defaults={'choice': choice, 'is_correct': choice.is_correct},
    )
    if created:
        attempt.recompute_score()

    correct_choice = question.choices.filter(is_correct=True).first()
    return JsonResponse({
        'is_correct': answer.is_correct,
        'correct_choice_id': correct_choice.id if correct_choice else None,
        'correct_choice_text': correct_choice.text if correct_choice else '',
    })
