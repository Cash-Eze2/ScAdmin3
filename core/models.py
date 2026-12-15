import re
import uuid
from django.db import models
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.utils import timezone


# ── Currencies ───────────────────────────────────────────
# Each user picks how money is shown to them (My profile → Currency).
# This only changes the symbol: amounts are stored as plain numbers and are not converted.
CURRENCIES = (
    ('GHS', 'Ghanaian cedi (GH₵)'),
    ('NGN', 'Nigerian naira (₦)'),
    ('USD', 'US dollar ($)'),
    ('EUR', 'Euro (€)'),
    ('GBP', 'British pound (£)'),
    ('KES', 'Kenyan shilling (KSh)'),
    ('ZAR', 'South African rand (R)'),
    ('XOF', 'West African CFA franc (CFA)'),
)
CURRENCY_SYMBOLS = {
    'GHS': 'GH₵ ', 'NGN': '₦', 'USD': '$', 'EUR': '€',
    'GBP': '£', 'KES': 'KSh ', 'ZAR': 'R ', 'XOF': 'CFA ',
}

# Ghana Card numbers look like GHA-123456789-0
GHANA_CARD_RE = re.compile(r'^GHA-\d{9}-\d$')
ghana_card_validator = RegexValidator(
    GHANA_CARD_RE, "Enter the number exactly as printed on the card, e.g. GHA-123456789-0.")

# ID card photos and selfies are kept OUTSIDE the public media folder and are only
# served through a login-protected view (see identity_image in views.py).
def private_storage():
    return FileSystemStorage(location=settings.PRIVATE_MEDIA_ROOT, base_url=None)


# ── Custom User ──────────────────────────────────────────
class User(AbstractUser):
    ROLES = (
        ('admin',      'Admin'),
        ('teacher',    'Teacher'),
        ('accountant', 'Accountant'),
        ('student',    'Student'),
        ('parent',     'Parent / Guardian'),
    )
    STAFF_ROLES = ('admin', 'teacher', 'accountant')

    role           = models.CharField(max_length=10, choices=ROLES, default='student')
    address        = models.TextField(max_length=200, blank=True, null=True)
    phone_number   = models.CharField(max_length=15, blank=True, null=True)
    profile_pic    = models.ImageField(upload_to='profile_pics/', blank=True, null=True)
    currency       = models.CharField(max_length=3, choices=CURRENCIES, default='GHS')

    # Sign-in security
    failed_login_count = models.PositiveIntegerField(default=0)
    locked_until       = models.DateTimeField(blank=True, null=True)
    totp_secret        = models.CharField(max_length=64, blank=True)
    two_factor_enabled = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        # Superusers made with `createsuperuser` are always admins
        if self.is_superuser:
            self.role = 'admin'
        super().save(*args, **kwargs)

    @property
    def currency_symbol(self):
        return CURRENCY_SYMBOLS.get(self.currency, '')

    @property
    def is_school_staff(self):
        return self.role in self.STAFF_ROLES

    @property
    def is_locked(self):
        return bool(self.locked_until and self.locked_until > timezone.now())

    @property
    def id_verified(self):
        v = getattr(self, 'identity', None)
        return bool(v and v.status == IdentityVerification.VERIFIED)

    @property
    def display_name(self):
        return self.get_full_name() or self.username

    @property
    def initials(self):
        parts = [p for p in (self.first_name, self.last_name) if p]
        return ''.join(p[0] for p in parts).upper() or self.username[:1].upper()

    def __str__(self):
        return f"{self.display_name} ({self.get_role_display()})"


# ── Teacher Profile ───────────────────────────────────────
class Teacher(models.Model):
    user            = models.OneToOneField(User, on_delete=models.CASCADE)
    employee_id     = models.CharField(max_length=20, unique=True, blank=True, null=True)
    qualification   = models.CharField(max_length=100, blank=True, null=True)
    date_joined     = models.DateField(auto_now_add=True)

    def __str__(self):
        return self.user.display_name


# ── Accountant / Bursar Profile ───────────────────────────
class Accountant(models.Model):
    user        = models.OneToOneField(User, on_delete=models.CASCADE)
    employee_id = models.CharField(max_length=20, unique=True, blank=True, null=True)
    date_joined = models.DateField(auto_now_add=True)

    def __str__(self):
        return self.user.display_name


# ── Student Profile ───────────────────────────────────────
class Student(models.Model):
    user             = models.OneToOneField(User, on_delete=models.CASCADE)
    admission_number = models.CharField(max_length=20, unique=True)
    date_of_birth    = models.DateField(blank=True, null=True)
    guardian_name    = models.CharField(max_length=100, blank=True, null=True)
    guardian_phone   = models.CharField(max_length=15, blank=True, null=True)
    date_admitted    = models.DateField(auto_now_add=True)

    @property
    def current_enrollment(self):
        """Enrollment for the current session, else the most recent one."""
        if not hasattr(self, '_current_enrollment'):
            qs = self.enrollment_set.select_related('class_name')
            session = AcademicSession.current()
            self._current_enrollment = ((qs.filter(session=session.name).first() if session else None)
                                        or qs.order_by('-session').first())
        return self._current_enrollment

    @property
    def current_class(self):
        e = self.current_enrollment
        return e.class_name if e else None

    def __str__(self):
        return f"{self.user.display_name} ({self.admission_number})"


# ── Parent / Guardian Profile ─────────────────────────────
class Parent(models.Model):
    user         = models.OneToOneField(User, on_delete=models.CASCADE)
    relationship = models.CharField(max_length=30, blank=True, help_text="e.g. Mother, Father, Aunt")
    occupation   = models.CharField(max_length=100, blank=True)
    children     = models.ManyToManyField(Student, related_name='parents', blank=True)

    def __str__(self):
        return self.user.display_name


# ── Class ─────────────────────────────────────────────────
CLASS_LEVELS = (
    ('creche',  'Creche'),
    ('nursery', 'Nursery'),
    ('kg',      'Kindergarten'),
    ('primary', 'Primary (Basic 1–6)'),
    ('jhs',     'JHS'),
)


class Class(models.Model):
    LEVELS = CLASS_LEVELS
    LEVEL_ORDER = {key: i for i, (key, _) in enumerate(LEVELS)}

    name          = models.CharField(max_length=50)        # e.g. "JHS 2"
    level         = models.CharField(max_length=10, choices=LEVELS, default='',
                                     help_text="JHS classes also take attendance per subject.")
    grade_level   = models.IntegerField(help_text="Year within the level, e.g. 2 for KG 2 or JHS 2.")
    class_teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True,
                                      help_text="Takes the daily morning register.")

    class Meta:
        verbose_name_plural = "Classes"
        # Creche → Nursery → KG → Primary → JHS, then year, then name
        ordering = [models.Case(*[models.When(level=key, then=i) for i, (key, _) in enumerate(CLASS_LEVELS)],
                                output_field=models.IntegerField()), 'grade_level', 'name']

    @property
    def is_jhs(self):
        return self.level == 'jhs'

    @property
    def sort_key(self):
        return (self.LEVEL_ORDER.get(self.level, 99), self.grade_level, self.name)

    @staticmethod
    def guess_level(name):
        """Best guess of the level from a class name such as 'KG 2B' or 'JHS 1A'."""
        n = (name or '').lower().replace('è', 'e')
        if 'jhs' in n or 'junior' in n:
            return 'jhs'
        if 'creche' in n:
            return 'creche'
        if 'nursery' in n:
            return 'nursery'
        if 'kg' in n or 'kindergarten' in n:
            return 'kg'
        return 'primary'

    def save(self, *args, **kwargs):
        if not self.level:
            self.level = self.guess_level(self.name)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


# ── Subject ───────────────────────────────────────────────
class Subject(models.Model):
    name       = models.CharField(max_length=100)
    code       = models.CharField(max_length=10, unique=True)
    class_name = models.ForeignKey(Class, on_delete=models.CASCADE, related_name='subjects')
    teacher    = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True)

    def __str__(self):
        return f"{self.name} · {self.class_name}"


# ── Enrollment (Student ↔ Class) ──────────────────────────
class Enrollment(models.Model):
    student       = models.ForeignKey(Student, on_delete=models.CASCADE)
    class_name    = models.ForeignKey(Class, on_delete=models.CASCADE)
    session       = models.CharField(max_length=20)        # e.g. "2026/2027"
    date_enrolled = models.DateField(auto_now_add=True)

    class Meta:
        unique_together = ('student', 'class_name', 'session')

    def __str__(self):
        return f"{self.student} → {self.class_name} ({self.session})"


# ── Attendance ────────────────────────────────────────────
ATTENDANCE_STATUS = (
    ('present', 'Present'),
    ('absent',  'Absent'),
    ('late',    'Late'),
    ('excused', 'Excused'),
)


class DailyAttendance(models.Model):
    """The morning class register, taken once a day for every class (Creche to JHS 3)."""
    STATUS     = ATTENDANCE_STATUS
    student    = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='daily_attendance')
    class_name = models.ForeignKey(Class, on_delete=models.CASCADE, related_name='daily_attendance')
    date       = models.DateField()
    status     = models.CharField(max_length=10, choices=STATUS, default='present')
    note       = models.CharField(max_length=120, blank=True)
    marked_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='registers_marked')
    marked_at  = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('student', 'date')
        ordering = ['-date']
        verbose_name = 'Daily register entry'
        verbose_name_plural = 'Daily register'

    def __str__(self):
        return f"{self.student} | {self.class_name} | {self.date} — {self.status}"


class Attendance(models.Model):
    """Lesson attendance for one subject (JHS 1–3 only), taken by that subject's teacher."""
    STATUS    = ATTENDANCE_STATUS
    student   = models.ForeignKey(Student, on_delete=models.CASCADE)
    subject   = models.ForeignKey(Subject, on_delete=models.CASCADE)
    date      = models.DateField()
    status    = models.CharField(max_length=10, choices=STATUS, default='present')
    note      = models.CharField(max_length=120, blank=True)
    marked_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='lessons_marked')

    class Meta:
        unique_together = ('student', 'subject', 'date')
        verbose_name = 'Lesson attendance'
        verbose_name_plural = 'Lesson attendance'

    def __str__(self):
        return f"{self.student} | {self.subject} | {self.date} — {self.status}"


# ── Grade ─────────────────────────────────────────────────
class Grade(models.Model):
    TERMS = (
        ('term1', 'Term 1'),
        ('term2', 'Term 2'),
        ('term3', 'Term 3'),
    )
    student      = models.ForeignKey(Student, on_delete=models.CASCADE)
    subject      = models.ForeignKey(Subject, on_delete=models.CASCADE)
    term         = models.CharField(max_length=10, choices=TERMS)
    score        = models.DecimalField(
        max_digits=5, decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)]
    )
    grade_letter = models.CharField(max_length=2, blank=True)
    remarks      = models.TextField(blank=True)

    class Meta:
        unique_together = ('student', 'subject', 'term')

    def save(self, *args, **kwargs):
        score = float(self.score)
        if score >= 90:   self.grade_letter = 'A+'
        elif score >= 80: self.grade_letter = 'A'
        elif score >= 70: self.grade_letter = 'B'
        elif score >= 60: self.grade_letter = 'C'
        elif score >= 50: self.grade_letter = 'D'
        else:             self.grade_letter = 'F'
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} | {self.subject} | {self.term} — {self.grade_letter}"


# ── Fee Structure ─────────────────────────────────────────
class FeeStructure(models.Model):
    class_name  = models.ForeignKey(Class, on_delete=models.CASCADE)
    term        = models.CharField(max_length=10, choices=Grade.TERMS)
    amount      = models.DecimalField(max_digits=10, decimal_places=2)
    description = models.TextField(blank=True)

    def __str__(self):
        return f"{self.class_name} · {self.get_term_display()} · {self.amount:,.2f}"


# ── Fee Payment ───────────────────────────────────────────
class FeePayment(models.Model):
    METHODS = (
        ('cash',   'Cash'),
        ('momo',   'Mobile Money'),
        ('bank',   'Bank transfer'),
        ('cheque', 'Cheque'),
    )
    student        = models.ForeignKey(Student, on_delete=models.CASCADE)
    fee_structure  = models.ForeignKey(FeeStructure, on_delete=models.CASCADE)
    amount_paid    = models.DecimalField(max_digits=10, decimal_places=2)
    method         = models.CharField(max_length=10, choices=METHODS, default='cash')
    reference      = models.CharField(max_length=60, blank=True, help_text="MoMo / bank transaction ID")
    recorded_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='payments_recorded')
    date           = models.DateField(auto_now_add=True)
    receipt_number = models.CharField(max_length=30, unique=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = f"RCP-{timezone.now():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} | Receipt #{self.receipt_number}"


# ── Timetable ─────────────────────────────────────────────
class Timetable(models.Model):
    DAYS = (
        ('monday',    'Monday'),
        ('tuesday',   'Tuesday'),
        ('wednesday', 'Wednesday'),
        ('thursday',  'Thursday'),
        ('friday',    'Friday'),
    )
    class_name = models.ForeignKey(Class, on_delete=models.CASCADE)
    subject    = models.ForeignKey(Subject, on_delete=models.CASCADE)
    day        = models.CharField(max_length=10, choices=DAYS)
    start_time = models.TimeField()
    end_time   = models.TimeField()

    class Meta:
        unique_together = ('class_name', 'day', 'start_time')

    def clean(self):
        if self.start_time and self.end_time and self.end_time <= self.start_time:
            raise ValidationError("End time must be after start time.")
        if self.subject_id and self.class_name_id and self.subject.class_name_id != self.class_name_id:
            raise ValidationError("That subject belongs to a different class.")
        if self.subject_id and self.subject.teacher_id and self.day and self.start_time and self.end_time:
            clash = Timetable.objects.filter(
                subject__teacher=self.subject.teacher, day=self.day,
                start_time__lt=self.end_time, end_time__gt=self.start_time,
            ).exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError(f"The teacher already has a lesson at that time: {clash.first()}")

    def __str__(self):
        return f"{self.class_name} | {self.subject.name} | {self.get_day_display()} {self.start_time:%H:%M}–{self.end_time:%H:%M}"


# ── Academic Session ──────────────────────────────────────
class AcademicSession(models.Model):
    name         = models.CharField(max_length=20, unique=True)      # e.g. "2026/2027"
    current_term = models.CharField(max_length=10, choices=Grade.TERMS, default='term1')
    is_current   = models.BooleanField(default=False)

    class Meta:
        ordering = ['-name']

    def save(self, *args, **kwargs):
        if self.is_current:
            AcademicSession.objects.exclude(pk=self.pk).update(is_current=False)
        super().save(*args, **kwargs)

    @classmethod
    def current(cls):
        return cls.objects.filter(is_current=True).first()

    def __str__(self):
        return f"{self.name}{' (current)' if self.is_current else ''}"


# ══════════════════════════════════════════════════════════
#   SECURITY
# ══════════════════════════════════════════════════════════
class SchoolSettings(models.Model):
    """One row of school-wide settings, edited on the Security & settings page."""
    school_name          = models.CharField(max_length=120, default='ScAdmin School')
    school_motto         = models.CharField(max_length=160, blank=True, default='Every learner, accounted for.')
    payment_instructions = models.TextField(
        blank=True, default='Pay at the bursar\'s office or by Mobile Money to the school number. '
                            'Your receipt appears here as soon as the payment is recorded.')
    require_2fa_staff    = models.BooleanField(
        default=False, verbose_name='Require 2-step sign-in for staff',
        help_text='Admins, teachers and accountants must set up an authenticator app.')
    require_2fa_parents  = models.BooleanField(default=False, verbose_name='Require 2-step sign-in for parents')
    require_id_staff     = models.BooleanField(
        default=True, verbose_name='Require Ghana Card verification for staff',
        help_text='Staff can\'t use the system until their Ghana Card is verified. Superusers are exempt so you can never lock yourself out.')
    lockout_threshold    = models.PositiveIntegerField(default=5, validators=[MinValueValidator(3), MaxValueValidator(20)],
                                                       verbose_name='Lock account after this many failed sign-ins')
    lockout_minutes      = models.PositiveIntegerField(default=15, validators=[MinValueValidator(1), MaxValueValidator(1440)])
    session_timeout_minutes = models.PositiveIntegerField(default=30, validators=[MinValueValidator(5), MaxValueValidator(720)],
                                                          verbose_name='Sign out after this many idle minutes')

    class Meta:
        verbose_name_plural = 'School settings'

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return self.school_name


class BackupCode(models.Model):
    """One-time codes for when the authenticator app isn't available. Stored hashed."""
    user      = models.ForeignKey(User, on_delete=models.CASCADE, related_name='backup_codes')
    code_hash = models.CharField(max_length=128)
    used_at   = models.DateTimeField(blank=True, null=True)


class AuditLog(models.Model):
    LEVELS = (('info', 'Info'), ('warning', 'Warning'), ('danger', 'Danger'))
    actor      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_entries')
    action     = models.CharField(max_length=80)
    detail     = models.CharField(max_length=255, blank=True)
    level      = models.CharField(max_length=10, choices=LEVELS, default='info')
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor or 'Unknown'}: {self.action}"


class IdentityVerification(models.Model):
    PENDING, VERIFIED, REVIEW, REJECTED = 'pending', 'verified', 'review', 'rejected'
    STATUS = (
        (PENDING,  'Pending'),
        (VERIFIED, 'Verified'),
        (REVIEW,   'Needs review'),
        (REJECTED, 'Rejected'),
    )
    user          = models.OneToOneField(User, on_delete=models.CASCADE, related_name='identity')
    card_number   = models.CharField(max_length=15, validators=[ghana_card_validator])
    date_of_birth = models.DateField(blank=True, null=True)
    card_front    = models.ImageField(upload_to='identity/', storage=private_storage)
    card_back     = models.ImageField(upload_to='identity/', storage=private_storage, blank=True)
    selfie        = models.ImageField(upload_to='identity/', storage=private_storage, blank=True)
    consent_at    = models.DateTimeField()
    status        = models.CharField(max_length=10, choices=STATUS, default=PENDING)
    provider      = models.CharField(max_length=20, blank=True)
    checks        = models.JSONField(default=dict, blank=True)   # e.g. {"card_found": true, "name_match": false}
    provider_note = models.CharField(max_length=255, blank=True)
    reason        = models.CharField(max_length=255, blank=True, help_text='Shown to the user when rejected')
    reviewed_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reviewed_at   = models.DateTimeField(blank=True, null=True)
    submitted_at  = models.DateTimeField(auto_now_add=True)
    updated_at    = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    @property
    def masked_number(self):
        n = self.card_number or ''
        return f"{n[:8]}•••••-{n[-1:]}" if len(n) == 15 else n

    def __str__(self):
        return f"{self.user.display_name} · {self.masked_number} · {self.get_status_display()}"


# ══════════════════════════════════════════════════════════
#   COMMUNICATION & LEARNING
# ══════════════════════════════════════════════════════════
class Announcement(models.Model):
    AUDIENCES = (
        ('all',      'Everyone'),
        ('staff',    'All staff'),
        ('teachers', 'Teachers'),
        ('students', 'Students'),
        ('parents',  'Parents'),
    )
    title      = models.CharField(max_length=140)
    body       = models.TextField()
    audience   = models.CharField(max_length=10, choices=AUDIENCES, default='all')
    pinned     = models.BooleanField(default=False)
    author     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='announcements')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-pinned', '-created_at']

    @classmethod
    def for_user(cls, user):
        audiences = {'all'}
        if user.role in User.STAFF_ROLES:
            audiences.add('staff')
        audiences.add({'teacher': 'teachers', 'student': 'students', 'parent': 'parents'}.get(user.role, ''))
        if user.role == 'admin':
            return cls.objects.all()
        return cls.objects.filter(audience__in=audiences)

    def __str__(self):
        return self.title


class Assignment(models.Model):
    subject      = models.ForeignKey(Subject, on_delete=models.CASCADE, related_name='assignments')
    title        = models.CharField(max_length=140)
    instructions = models.TextField(blank=True)
    due_date     = models.DateField()
    max_score    = models.PositiveIntegerField(default=20)
    attachment   = models.FileField(upload_to='assignments/', blank=True)
    created_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-due_date']

    @property
    def is_overdue(self):
        return self.due_date < timezone.localdate()

    def __str__(self):
        return f"{self.title} · {self.subject}"


class Submission(models.Model):
    assignment   = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name='submissions')
    student      = models.ForeignKey(Student, on_delete=models.CASCADE, related_name='submissions')
    text         = models.TextField(blank=True)
    file         = models.FileField(upload_to='submissions/', blank=True)
    submitted_at = models.DateTimeField(auto_now=True)
    score        = models.DecimalField(max_digits=5, decimal_places=1, blank=True, null=True)
    feedback     = models.TextField(blank=True)

    class Meta:
        unique_together = ('assignment', 'student')

    def __str__(self):
        return f"{self.student} · {self.assignment.title}"


class Message(models.Model):
    sender     = models.ForeignKey(User, on_delete=models.CASCADE, related_name='sent_messages')
    recipient  = models.ForeignKey(User, on_delete=models.CASCADE, related_name='received_messages')
    subject    = models.CharField(max_length=140)
    body       = models.TextField()
    reply_to   = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='replies')
    created_at = models.DateTimeField(auto_now_add=True)
    read_at    = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.sender} → {self.recipient}: {self.subject}"
