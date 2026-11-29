from django.db.models import Case, IntegerField, Value, When


def order_students(queryset):
    """Order by student code (01, 02, ... as in the class list), students without a code last."""
    return queryset.annotate(
        _no_code=Case(When(student_code='', then=Value(1)), default=Value(0), output_field=IntegerField()),
    ).order_by('_no_code', 'student_code', 'first_name', 'last_name')
