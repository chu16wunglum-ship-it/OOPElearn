from django.contrib.auth.models import AbstractUser
from django.db import models


class User(AbstractUser):
    class Role(models.TextChoices):
        TEACHER = 'teacher', 'ครู'
        STUDENT = 'student', 'นักเรียน'

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.STUDENT)
    student_code = models.CharField(max_length=20, blank=True, help_text='รหัสนักเรียน')
    pretest_score = models.FloatField(
        null=True, blank=True,
        help_text='คะแนนสอบก่อนเรียนรวม (เต็ม 30, บันทึกไว้โดยตรง)',
    )
    final_posttest_score = models.FloatField(
        null=True, blank=True,
        help_text='คะแนนสอบหลังเรียนรวม (เต็ม 30, ไม่ผูกกับแบบทดสอบรายหน่วย)',
    )
    created_by = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.SET_NULL,
        related_name='created_students', limit_choices_to={'role': Role.TEACHER},
    )

    @property
    def is_teacher(self):
        return self.role == self.Role.TEACHER

    @property
    def is_student(self):
        return self.role == self.Role.STUDENT


class LoginEvent(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='login_events')
    logged_in_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-logged_in_at']

    def __str__(self):
        return f'{self.user} @ {self.logged_in_at:%Y-%m-%d %H:%M}'
