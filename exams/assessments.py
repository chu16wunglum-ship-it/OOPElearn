"""Course-wide exam rules.

The course is split into six units (one Course + Lesson each), but the pretest
and the final posttest are single exams covering every unit. Questions stay
stored per unit (so per-unit reports keep working) and are presented together.
"""

from django.db import transaction
from django.urls import reverse

from courses.models import Lesson, UnitScore, VideoProgress

from .models import Attempt, BossBattleResult, Choice, Question, Quiz

PROGRAM_KINDS = (Quiz.Kind.PRETEST, Quiz.Kind.RETEST)
# The boss replays questions the student has already been graded on, never the
# pretest bank, because that bank is also the final posttest.
BOSS_KINDS = (Quiz.Kind.POSTTEST, Quiz.Kind.INVIDEO)
# Scale of User.pretest_score and User.final_posttest_score in the gradebook.
PROGRAM_FULL_SCORE = 30


def lesson_sort_key(lesson):
    course = lesson.course
    return (course.unit_number is None, course.unit_number or 0, course.created_at, lesson.order, lesson.created_at)


def program_lessons(student, teacher_id):
    """Every lesson of this teacher that the student is enrolled in, in unit order."""
    lessons = Lesson.objects.filter(
        course__teacher_id=teacher_id, course__enrollments__student=student,
    ).select_related('course')
    return sorted(lessons, key=lesson_sort_key)


def quizzes_with_questions(lessons, kind):
    """{lesson_id: quiz} for quizzes of this kind that actually contain questions."""
    quizzes = Quiz.objects.filter(lesson__in=lessons, kind=kind, questions__isnull=False).distinct()
    return {quiz.lesson_id: quiz for quiz in quizzes}


@transaction.atomic
def copy_questions(source, target):
    target.questions.all().delete()
    for question in source.questions.prefetch_related('choices').order_by('order', 'id'):
        clone = Question.objects.create(
            quiz=target, text=question.text, order=question.order, is_true_false=question.is_true_false,
        )
        for choice in question.choices.all():
            Choice.objects.create(question=clone, text=choice.text, is_correct=choice.is_correct, order=choice.order)


def ensure_final_posttest(lessons):
    """Fill in any missing final-posttest unit with a copy of that unit's pretest.

    A retest the teacher already prepared is left untouched.
    """
    retests = quizzes_with_questions(lessons, Quiz.Kind.RETEST)
    for lesson_id, pretest in quizzes_with_questions(lessons, Quiz.Kind.PRETEST).items():
        if lesson_id in retests:
            continue
        retest, _ = Quiz.objects.get_or_create(
            lesson_id=lesson_id, kind=Quiz.Kind.RETEST,
            defaults={'title': f'แบบทดสอบหลังเรียน {pretest.lesson.course.title}'},
        )
        copy_questions(pretest, retest)


def program_quizzes(lessons, kind):
    """The unit quizzes making up a course-wide exam, in unit order."""
    by_lesson = quizzes_with_questions(lessons, kind)
    return [by_lesson[lesson.id] for lesson in lessons if lesson.id in by_lesson]


def program_status(student, quizzes):
    """Combined result of a course-wide exam for one student."""
    attempts = list(Attempt.objects.filter(student=student, quiz__in=quizzes))
    total = Question.objects.filter(quiz__in=quizzes).count()
    done = bool(quizzes) and len(attempts) == len(quizzes)
    correct = sum(a.correct_count for a in attempts)
    attempt_by_quiz = {a.quiz_id: a for a in attempts}
    return {
        'available': bool(quizzes),
        'done': done,
        'total': total,
        'correct': correct,
        'score': round(correct / total * 100, 1) if done and total else 0,
        'attempt': next((attempt_by_quiz[q.id] for q in quizzes if q.id in attempt_by_quiz), None),
    }


def pretest_state(student, lessons):
    """Course-wide pretest status.

    A score the teacher recorded or imported (a paper exam) counts as taken, so
    it never blocks the lessons.
    """
    state = program_status(student, program_quizzes(lessons, Quiz.Kind.PRETEST))
    state['recorded'] = student.pretest_score
    state['pending'] = state['available'] and not state['done'] and student.pretest_score is None
    return state


def pretest_pending(student, teacher_id):
    """True while the student still has to take the course-wide pretest."""
    return pretest_state(student, program_lessons(student, teacher_id))['pending']


def record_program_score(student, kind, correct, total):
    """Put an online exam result in the gradebook without replacing a recorded score."""
    field = 'pretest_score' if kind == Quiz.Kind.PRETEST else 'final_posttest_score'
    if getattr(student, field) is None:
        setattr(student, field, round(correct / total * PROGRAM_FULL_SCORE, 1))
        student.save(update_fields=[field])


def unit_of(student, lesson):
    """Completion state of the unit this lesson belongs to."""
    return unit_checklist(student, [lesson])[0]


def boss_ready(student, lesson):
    """The boss opens after the unit's videos and, if there is one, its end-of-unit quiz."""
    unit = unit_of(student, lesson)
    return unit['video_done'] and unit['quiz_done']


def _next_step(unit):
    """(url, label, lesson) of the first thing still to do in a unit."""
    if not unit['video_done']:
        lesson = next(item['lesson'] for item in unit['lessons'] if not item['video_done'])
        label = f'ดูวิดีโอ: {lesson.title}' if len(unit['lessons']) > 1 else 'ดูวิดีโอให้จบ'
        return reverse('courses:lesson_detail', args=[lesson.id]), label, lesson
    if not unit['quiz_done']:
        lesson = unit['quiz_lesson']
        return reverse('exams:quiz_take', args=[lesson.id, Quiz.Kind.POSTTEST]), 'ทำแบบทดสอบท้ายหน่วย', lesson
    if not unit['boss_done']:
        lesson = unit['boss_lesson']
        return reverse('exams:boss_battle_play', args=[lesson.id]), 'เข้าสู่ด่านบอส', lesson
    return '', '', None


def unit_checklist(student, lessons):
    """One completion state per unit (course) that the given lessons belong to.

    A unit may be split over several lessons: every video comes first, then the
    end-of-unit quiz, then the boss battles.
    """
    course_ids = {lesson.course_id for lesson in lessons}
    all_lessons = sorted(
        Lesson.objects.filter(course_id__in=course_ids).select_related('course'), key=lesson_sort_key,
    )
    watched = set(
        VideoProgress.objects.filter(student=student, lesson__in=all_lessons, completed=True)
        .values_list('lesson_id', flat=True)
    )
    unit_quizzes = quizzes_with_questions(all_lessons, Quiz.Kind.POSTTEST)
    attempted = set(
        Attempt.objects.filter(student=student, quiz__in=unit_quizzes.values()).values_list('quiz__lesson_id', flat=True)
    )
    recorded_units = set(UnitScore.objects.filter(student=student).values_list('unit', flat=True))
    boss_lessons = set(
        Question.objects.filter(quiz__lesson__in=all_lessons, quiz__kind__in=BOSS_KINDS)
        .values_list('quiz__lesson_id', flat=True)
    )
    boss_won = set(
        BossBattleResult.objects.filter(student=student, lesson__in=all_lessons, won=True)
        .values_list('lesson_id', flat=True)
    )
    by_course = {}
    for lesson in all_lessons:
        by_course.setdefault(lesson.course_id, []).append(lesson)

    units = []
    for members in by_course.values():
        course = members[0].course
        items = [{'lesson': m, 'video_done': not m.video_kind or m.id in watched} for m in members]
        quizzes = [m for m in members if m.id in unit_quizzes]
        bosses = [m for m in members if m.id in boss_lessons]
        unwon = [m for m in bosses if m.id not in boss_won]
        videos = [item for item in items if item['lesson'].video_kind]
        unit = {
            'course': course,
            'lesson': members[0],
            'lessons': items,
            'quiz_lesson': next((m for m in quizzes if m.id not in attempted), quizzes[0] if quizzes else None),
            'boss_lesson': unwon[0] if unwon else None,
            'has_video': bool(videos),
            'has_quiz': bool(quizzes),
            'has_boss': bool(bosses),
            'videos_total': len(videos),
            'videos_done': sum(item['video_done'] for item in videos),
            'video_done': all(item['video_done'] for item in items),
            'quiz_done': course.unit_number in recorded_units or all(m.id in attempted for m in quizzes),
            'boss_done': not unwon,
        }
        unit['complete'] = unit['video_done'] and unit['quiz_done'] and unit['boss_done']
        unit['next_url'], unit['next_label'], unit['next_lesson'] = _next_step(unit)
        units.append(unit)
    return units


def final_posttest_state(student, teacher_id):
    lessons = program_lessons(student, teacher_id)
    ensure_final_posttest(lessons)
    quizzes = program_quizzes(lessons, Quiz.Kind.RETEST)
    units = unit_checklist(student, lessons)
    state = program_status(student, quizzes)
    state.update({
        'recorded': student.final_posttest_score,
        'units': units,
        'units_total': len(units),
        'units_complete': sum(u['complete'] for u in units),
        'locked': not units or not all(u['complete'] for u in units),
        'lesson': quizzes[0].lesson if quizzes else None,
        'next_unit': next((u for u in units if not u['complete']), None),
    })
    return state
