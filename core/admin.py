from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from .models import (
    User, Teacher, Student, Class, Subject,
    Enrollment, Attendance, DailyAttendance, AttendanceChange, AttendanceCorrection, Grade,
    FeeStructure, FeePayment, Timetable, AcademicSession,
    Parent, Accountant, SchoolSettings, AuditLog, IdentityVerification, ApprovalRequest,
    Announcement, Assignment, Submission, Message, School, Plan,
)

# This admin only opens for the platform owner on the main address (see core/admin_site.py)
# and shows every school's data, so most lists can be filtered by school.
#
# Student records are never deleted here. People, classes, subjects, enrolments, results and
# fees are changed in the school's own app, where every change is checked and logged. Accounts
# are turned off (Active unticked), not deleted. Bulk "Delete selected" is switched off everywhere.
admin.site.disable_action('delete_selected')


class NoDeleteAdmin(admin.ModelAdmin):
    """Can be looked at and corrected, but never deleted from the platform admin."""
    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'code', 'price_term', 'price_year', 'max_pupils', 'is_public')


@admin.register(School)
class SchoolAdmin(admin.ModelAdmin):
    list_display = ('name', 'slug', 'plan', 'status', 'trial_ends', 'created_at')
    list_filter = ('status', 'plan')
    search_fields = ('name', 'slug')

    # Deleting a school would wipe every record it has. Suspend it from the console instead.
    def has_delete_permission(self, request, obj=None):
        return False


# ── User ──────────────────────────────────────────────────
@admin.register(User)
class CustomUserAdmin(UserAdmin):
    # Accounts are turned off (untick Active), never deleted: results, registers and receipts
    # keep the name of the person who recorded them.
    def has_delete_permission(self, request, obj=None):
        return False

    # Columns shown in the user list
    list_display  = ('username', 'school', 'email', 'first_name', 'last_name', 'role', 'is_active')
    list_filter   = ('school', 'role', 'is_active', 'is_staff')
    search_fields = ('username', 'email', 'first_name', 'last_name')

    # Add 'role' field to the user edit form
    fieldsets = UserAdmin.fieldsets + (
        ('School Info', {
            'fields': ('role', 'phone_number', 'address', 'profile_pic', 'currency')
        }),
        ('Security', {
            'fields': ('two_factor_enabled', 'failed_login_count', 'locked_until'),
            'description': 'To reset 2-step sign-in or unlock someone, use Security in the main app.',
        }),
    )
    readonly_fields = ('two_factor_enabled',)

    # Add 'role' field to the create user form
    add_fieldsets = UserAdmin.add_fieldsets + (
        ('School Info', {
            'fields': ('role', 'phone_number', 'address', 'profile_pic')
        }),
    )


# ── Teacher ───────────────────────────────────────────────
@admin.register(Teacher)
class TeacherAdmin(NoDeleteAdmin):
    list_display  = ('user', 'employee_id', 'qualification', 'date_joined')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'employee_id')


# ── Student ───────────────────────────────────────────────
@admin.register(Student)
class StudentAdmin(NoDeleteAdmin):
    list_display  = ('user', 'admission_number', 'guardian_name', 'guardian_phone', 'date_admitted')
    search_fields = ('user__username', 'user__first_name', 'admission_number')
    list_filter   = ('date_admitted',)


# ── Class ─────────────────────────────────────────────────
@admin.register(Class)
class ClassAdmin(NoDeleteAdmin):
    list_display  = ('name', 'grade_level', 'class_teacher')
    search_fields = ('name',)
    list_filter   = ('grade_level',)


# ── Subject ───────────────────────────────────────────────
@admin.register(Subject)
class SubjectAdmin(NoDeleteAdmin):
    list_display  = ('name', 'code', 'class_name', 'teacher')
    search_fields = ('name', 'code')
    list_filter   = ('class_name',)


# ── Enrollment ────────────────────────────────────────────
@admin.register(Enrollment)
class EnrollmentAdmin(NoDeleteAdmin):
    list_display  = ('student', 'class_name', 'session', 'date_enrolled')
    search_fields = ('student__user__username', 'session')
    list_filter   = ('session', 'class_name')


# ── Attendance ────────────────────────────────────────────
# Read-only here: attendance is changed in the app, where every change keeps its history.
class ReadOnlyAdmin(admin.ModelAdmin):
    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(DailyAttendance)
class DailyAttendanceAdmin(ReadOnlyAdmin):
    list_display  = ('student', 'class_name', 'date', 'status', 'note', 'recorded_by', 'marked_by', 'marked_at')
    search_fields = ('student__user__username', 'student__user__first_name', 'student__user__last_name')
    list_filter   = ('status', 'date', 'class_name__level', 'class_name')


@admin.register(Attendance)
class AttendanceAdmin(ReadOnlyAdmin):
    list_display  = ('student', 'subject', 'date', 'status', 'note', 'recorded_by', 'marked_by', 'marked_at')
    search_fields = ('student__user__username',)
    list_filter   = ('status', 'date', 'subject')


@admin.register(AttendanceChange)
class AttendanceChangeAdmin(ReadOnlyAdmin):
    list_display = ('kind', 'daily', 'lesson', 'old_status', 'new_status', 'reason', 'changed_by', 'changed_at')
    list_filter  = ('kind', 'changed_at')


@admin.register(AttendanceCorrection)
class AttendanceCorrectionAdmin(ReadOnlyAdmin):
    list_display = ('kind', 'daily', 'lesson', 'requested_status', 'state', 'requested_by', 'reviewed_by', 'requested_at')
    list_filter  = ('state', 'kind')


# ── Grade ─────────────────────────────────────────────────
@admin.register(Grade)
class GradeAdmin(ReadOnlyAdmin):
    """Read-only: marks are changed in the app, where each change keeps who, when and why."""
    list_display  = ('student', 'subject', 'session', 'term', 'assessment_type', 'score', 'grade_letter')
    search_fields = ('student__user__username', 'subject__name')
    list_filter   = ('session', 'term', 'assessment_type', 'grade_letter')


# ── Fee Structure ─────────────────────────────────────────
@admin.register(FeeStructure)
class FeeStructureAdmin(ReadOnlyAdmin):
    """Read-only: fee changes go through the proprietor's approval in the app."""
    list_display  = ('class_name', 'term', 'amount', 'description')
    search_fields = ('class_name__name', 'term')
    list_filter   = ('term', 'class_name')


# ── Fee Payment ───────────────────────────────────────────
@admin.register(FeePayment)
class FeePaymentAdmin(admin.ModelAdmin):
    """Read-only: receipts are voided or corrected inside the school's app, never edited or deleted."""
    list_display  = ('student', 'fee_structure', 'amount_paid', 'method', 'date', 'receipt_number', 'session', 'voided_at')
    search_fields = ('student__user__username', 'receipt_number')
    list_filter   = ('date', 'fee_structure')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ApprovalRequest)
class ApprovalRequestAdmin(admin.ModelAdmin):
    """Read-only history of financial requests and decisions."""
    list_display = ('requested_at', 'kind', 'summary', 'amount', 'state', 'requested_by', 'decided_by')
    list_filter  = ('kind', 'state')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


# ── Timetable ─────────────────────────────────────────────
@admin.register(Timetable)
class TimetableAdmin(NoDeleteAdmin):
    list_display  = ('class_name', 'subject', 'day', 'start_time', 'end_time')
    search_fields = ('class_name__name', 'subject__name')
    list_filter   = ('day', 'class_name')


# ── Academic Session ──────────────────────────────────────
@admin.register(AcademicSession)
class AcademicSessionAdmin(NoDeleteAdmin):
    list_display = ('name', 'current_term', 'is_current')



# ── People ────────────────────────────────────────────────
@admin.register(Parent)
class ParentAdmin(NoDeleteAdmin):
    list_display  = ('user', 'relationship')
    search_fields = ('user__username', 'user__first_name', 'user__last_name')
    filter_horizontal = ('children',)


@admin.register(Accountant)
class AccountantAdmin(NoDeleteAdmin):
    list_display  = ('user', 'employee_id')
    search_fields = ('user__username', 'user__first_name', 'employee_id')


# ── Settings, security and identity ───────────────────────
@admin.register(SchoolSettings)
class SchoolSettingsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request):
        return not SchoolSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """Read-only: an audit log nobody can edit is the point of having one."""
    list_display  = ('created_at', 'actor', 'action', 'detail', 'changes', 'level', 'ip_address')
    list_filter   = ('level',)
    search_fields = ('action', 'detail', 'actor__username')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(IdentityVerification)
class IdentityVerificationAdmin(NoDeleteAdmin):
    # ID photos are private: review them in the main app (Identity checks), not here.
    list_display  = ('user', 'masked_number', 'status', 'provider', 'updated_at')
    list_filter   = ('status', 'provider')
    search_fields = ('user__username', 'user__first_name', 'user__last_name', 'card_number')
    exclude       = ('card_front', 'card_back', 'selfie')
    readonly_fields = ('checks', 'provider', 'provider_note', 'consent_at', 'submitted_at', 'updated_at')


# ── Communication & learning ──────────────────────────────
@admin.register(Announcement)
class AnnouncementAdmin(admin.ModelAdmin):
    list_display = ('title', 'audience', 'pinned', 'author', 'created_at')
    list_filter  = ('audience', 'pinned')


@admin.register(Assignment)
class AssignmentAdmin(NoDeleteAdmin):
    list_display = ('title', 'subject', 'due_date', 'created_by')
    list_filter  = ('subject',)


@admin.register(Submission)
class SubmissionAdmin(ReadOnlyAdmin):
    list_display = ('assignment', 'student', 'submitted_at', 'score')


@admin.register(Message)
class MessageAdmin(admin.ModelAdmin):
    list_display  = ('subject', 'sender', 'recipient', 'created_at', 'read_at')
    search_fields = ('subject', 'sender__username', 'recipient__username')
