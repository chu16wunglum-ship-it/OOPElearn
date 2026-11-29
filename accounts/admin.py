from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from .models import User


@admin.register(User)
class CustomUserAdmin(UserAdmin):
    list_display = ('username', 'first_name', 'last_name', 'role', 'student_code', 'created_by', 'is_active')
    list_filter = ('role', 'is_active')
    fieldsets = UserAdmin.fieldsets + (
        ('OOPElearn', {'fields': ('role', 'student_code', 'created_by')}),
    )


from .models import LoginEvent  # noqa: E402


@admin.register(LoginEvent)
class LoginEventAdmin(admin.ModelAdmin):
    list_display = ('user', 'logged_in_at')
    list_filter = ('user__role',)
