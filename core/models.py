import re
import uuid
from decimal import Decimal
from django.db import models
from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.utils import timezone

from .structure import SECTIONS as CLASS_SECTIONS
from .tenancy import TenantModel, TenantQuerySet, TenantUserManager, current_school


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


# ══════════════════════════════════════════════════════════
#   PLATFORM: plans and schools (the paying customers)
# ══════════════════════════════════════════════════════════
# Features a plan can include. "live" ones are switched on and off by the plan today;
# the others are listed on plan cards and arrive in later phases.
PLAN_FEATURES = (
    ('sis',             'Students, classes and enrolment',  True),
    ('attendance',      'Daily and lesson attendance',      True),
    ('fees',            'Fees, receipts and balances',      True),
    ('parent_portal',   'Parent and student portals',       True),
    ('homework',        'Homework and submissions',         True),
    ('report_cards',    'Report cards',                     True),
    ('online_payments', 'Online fee payment (soon)',        False),
    ('sms',             'SMS alerts to parents (soon)',     False),
    ('priority_support', 'Priority support',                False),
)
FEATURE_LABELS = {key: label for key, label, _ in PLAN_FEATURES}

GHANA_REGIONS = (
    'Ahafo', 'Ashanti', 'Bono', 'Bono East', 'Central', 'Eastern', 'Greater Accra', 'North East',
    'Northern', 'Oti', 'Savannah', 'Upper East', 'Upper West', 'Volta', 'Western', 'Western North',
)

# Addresses no school can take, e.g. www.scadmin.app
RESERVED_SLUGS = {
    'www', 'app', 'api', 'admin', 'platform', 'mail', 'email', 'smtp', 'static', 'media', 'help',
    'support', 'billing', 'pay', 'blog', 'status', 'docs', 'signup', 'login', 'auth', 'cdn', 'assets',
    'scadmin', 'demo-admin', 'staging', 'dev',
}
slug_validator = RegexValidator(
    r'^[a-z0-9](?:[a-z0-9-]{1,28}[a-z0-9])$',
    '3 to 30 lowercase letters, numbers or hyphens. It can\'t start or end with a hyphen.')
color_validator = RegexValidator(r'^#[0-9A-Fa-f]{6}$', 'Use a colour like #1E1B4B.')


class Plan(models.Model):
    """A subscription plan, e.g. Basic, Standard, Premium. Edited by the platform owner."""
    code        = models.SlugField(max_length=20, unique=True)
    name        = models.CharField(max_length=40)
    tagline     = models.CharField(max_length=80, blank=True)
    price_term  = models.DecimalField(max_digits=10, decimal_places=2, help_text='Price per term in GH₵')
    price_year  = models.DecimalField(max_digits=10, decimal_places=2, help_text='Price per year in GH₵')
    max_pupils  = models.PositiveIntegerField(blank=True, null=True, help_text='Leave empty for unlimited')
    features    = models.JSONField(default=list, blank=True)
    is_public   = models.BooleanField(default=True, help_text='Shown on the sign-up page')
    highlighted = models.BooleanField(default=False, help_text='Marked "Most popular"')
    sort_order  = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['sort_order', 'price_term']

    def has(self, feature):
        return feature in (self.features or [])

    @property
    def feature_labels(self):
        return [FEATURE_LABELS[f] for f, _, _ in PLAN_FEATURES if f in (self.features or [])]

    @property
    def pupil_limit_label(self):
        return f'Up to {self.max_pupils:,} pupils' if self.max_pupils else 'Unlimited pupils'

    def __str__(self):
        return self.name


def school_logo_path(instance, filename):
    return f'schools/{instance.slug}/logo/{filename}'


class School(models.Model):
    """One paying customer. Everything else in the database belongs to a school."""
    TRIAL, ACTIVE, PAST_DUE, SUSPENDED = 'trial', 'active', 'past_due', 'suspended'
    STATUS = (
        (TRIAL,     'Trial'),
        (ACTIVE,    'Active'),
        (PAST_DUE,  'Past due'),
        (SUSPENDED, 'Suspended'),
    )
    CYCLES = (('term', 'Termly'), ('year', 'Yearly'))

    name          = models.CharField(max_length=120)
    slug          = models.CharField(max_length=30, unique=True, validators=[slug_validator],
                                     help_text='The school\'s web address, e.g. accrahills')
    region        = models.CharField(max_length=30, blank=True)
    levels        = models.JSONField(default=list, blank=True)        # e.g. ["kg", "primary", "jhs"]
    expected_pupils = models.PositiveIntegerField(blank=True, null=True)
    phone         = models.CharField(max_length=20, blank=True)
    email         = models.EmailField(blank=True)
    logo          = models.ImageField(upload_to=school_logo_path, blank=True)
    brand_color   = models.CharField(max_length=7, default='#1E1B4B', validators=[color_validator])

    plan          = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name='schools')
    billing_cycle = models.CharField(max_length=4, choices=CYCLES, default='term')
    status        = models.CharField(max_length=10, choices=STATUS, default=TRIAL)
    status_changed_at = models.DateTimeField(default=timezone.now)
    trial_ends    = models.DateField(blank=True, null=True)
    notes         = models.TextField(blank=True, help_text='Only the platform owner sees this')
    created_at    = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.slug = (self.slug or '').lower()
        if self.pk:
            old = School.objects.filter(pk=self.pk).values_list('status', flat=True).first()
            if old and old != self.status:
                self.status_changed_at = timezone.now()
        super().save(*args, **kwargs)

    # ── Status ──
    @property
    def trial_days_left(self):
        if self.status != self.TRIAL or not self.trial_ends:
            return None
        return (self.trial_ends - timezone.localdate()).days

    @property
    def effective_status(self):
        """What the school can do right now:
           trial / active  -> everything
           read_only       -> can sign in and look, can't change anything (unpaid, inside the grace period)
           suspended       -> nobody can sign in
        """
        grace = getattr(settings, 'BILLING_GRACE_DAYS', 7)
        today = timezone.localdate()
        if self.status == self.SUSPENDED:
            return 'suspended'
        if self.status == self.TRIAL and self.trial_ends and today > self.trial_ends:
            return 'read_only' if (today - self.trial_ends).days <= grace else 'suspended'
        if self.status == self.PAST_DUE:
            since = timezone.localdate(self.status_changed_at) if self.status_changed_at else today
            return 'read_only' if (today - since).days <= grace else 'suspended'
        return self.status

    @property
    def is_read_only(self):
        return self.effective_status == 'read_only'

    # ── Plan ──
    def has_feature(self, feature):
        return self.plan.has(feature)

    def pupil_count(self):
        from .tenancy import unscoped
        with unscoped():
            return Student.objects.filter(school=self, user__is_active=True,
                                          status__in=Student.ON_ROLL).count()

    def can_add_pupils(self, n=1):
        limit = self.plan.max_pupils
        return not limit or self.pupil_count() + n <= limit

    def url(self, path='/', request=None):
        """Full web address of this school, e.g. http://accrahills.localhost:8000/"""
        domain = settings.PLATFORM_DOMAIN
        scheme, port = 'https', ''
        if request is not None:
            scheme = request.scheme
            host = request.get_host()
            if ':' in host:
                port = ':' + host.rsplit(':', 1)[1]
        elif settings.DEBUG:
            scheme = 'http'
        return f'{scheme}://{self.slug}.{domain}{port}{path}'

    @property
    def brand_color_2(self):
        """A slightly lighter version of the brand colour for hovers."""
        c = self.brand_color.lstrip('#')
        r, g, b = (int(c[i:i + 2], 16) for i in (0, 2, 4))
        mix = lambda v: int(v + (255 - v) * 0.12)
        return '#%02X%02X%02X' % (mix(r), mix(g), mix(b))


# School files are kept in a folder per school.
def _school_folder(instance):
    return f"schools/{instance.school_id or 'platform'}"


def _safe_name(filename):
    # A random prefix so file addresses can't be guessed and uploads never overwrite each other.
    import os, secrets
    from django.utils.text import get_valid_filename
    return f'{secrets.token_hex(8)}-{get_valid_filename(os.path.basename(filename))[-80:]}'


def profile_pic_path(instance, filename):
    return f'{_school_folder(instance)}/profile_pics/{_safe_name(filename)}'


def identity_path(instance, filename):
    return f'{_school_folder(instance)}/identity/{_safe_name(filename)}'


def assignment_path(instance, filename):
    return f'{_school_folder(instance)}/assignments/{_safe_name(filename)}'


def submission_path(instance, filename):
    return f'{_school_folder(instance)}/submissions/{_safe_name(filename)}'


# ── Custom User ──────────────────────────────────────────
class User(AbstractUser, TenantModel):
    ROLES = (
        ('admin',       'School administrator'),
        ('owner',       'School owner / Proprietor'),
        ('head',        'Headteacher'),
        ('coordinator', 'Academic coordinator / Head of department'),
        ('teacher',     'Teacher'),
        ('accountant',  'Accountant / Bursar'),
        ('student',     'Student'),
        ('parent',      'Parent / Guardian'),
        ('platform',    'Platform owner'),
    )
    STAFF_ROLES = ('admin', 'owner', 'head', 'coordinator', 'teacher', 'accountant')
    LEADERSHIP_ROLES = ('owner', 'head', 'coordinator')

    # Usernames only need to be unique inside one school (see Meta below).
    username       = models.CharField(
        max_length=150, help_text='Letters, numbers and @/./+/-/_ only. Unique within your school.',
        validators=[AbstractUser.username_validator])
    # Empty only for platform owners, who sign in on the main address.
    school         = models.ForeignKey('core.School', on_delete=models.CASCADE, related_name='users',
                                       null=True, blank=True, editable=False)
    role           = models.CharField(max_length=20, choices=ROLES, default='student')
    address        = models.TextField(max_length=200, blank=True, null=True)
    phone_number   = models.CharField(max_length=15, blank=True, null=True)
    profile_pic    = models.ImageField(upload_to=profile_pic_path, blank=True, null=True)
    currency       = models.CharField(max_length=3, choices=CURRENCIES, default='GHS')

    # Sign-in security
    failed_login_count = models.PositiveIntegerField(default=0)
    locked_until       = models.DateTimeField(blank=True, null=True)
    totp_secret        = models.CharField(max_length=64, blank=True)
    two_factor_enabled = models.BooleanField(default=False)

    objects = TenantUserManager()

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['school', 'username'], name='unique_username_per_school',
                                    violation_error_message='That username is already taken in this school.'),
        ]

    def save(self, *args, **kwargs):
        self._fill_school()
        # A superuser with no school (made with `createsuperuser`) is the platform owner.
        # A superuser inside a school (the person who signed the school up) is that school's admin.
        if self.is_superuser:
            self.role = 'admin' if self.school_id else 'platform'
        super().save(*args, **kwargs)

    def _may_have_no_school(self):
        return self.role == 'platform'

    @property
    def is_platform_owner(self):
        return self.role == 'platform' and self.school_id is None

    @property
    def currency_symbol(self):
        return CURRENCY_SYMBOLS.get(self.currency, '')

    @property
    def is_school_staff(self):
        return self.role in self.STAFF_ROLES

    @property
    def is_leader(self):
        return self.role in self.LEADERSHIP_ROLES

    def can(self, code):
        """Whether this user holds a school permission, e.g. user.can('students.view_all').
        See core/permissions.py."""
        from .permissions import has_perm
        return has_perm(self, code)

    @property
    def role_label(self):
        """The title the school uses, e.g. 'Headmistress' or 'Principal', else the role name."""
        leader = getattr(self, 'leader', None) if self.role in self.LEADERSHIP_ROLES else None
        return (leader.title if leader and leader.title else '') or self.get_role_display()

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
class Teacher(TenantModel):
    user            = models.OneToOneField(User, on_delete=models.CASCADE)
    employee_id     = models.CharField('Staff ID', max_length=20, blank=True, null=True)
    qualification   = models.CharField(max_length=100, blank=True, null=True)
    date_joined     = models.DateField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['school', 'employee_id'], name='unique_teacher_id_per_school',
            violation_error_message='Another teacher in your school already has this staff ID.')]

    def save(self, *args, **kwargs):
        self._fill_school()
        if not self.employee_id and self.school_id:
            from .ids import new_staff_id
            self.employee_id = new_staff_id(Teacher, self.school, 'T')
        super().save(*args, **kwargs)

    def __str__(self):
        return self.user.display_name


# ── Accountant / Bursar Profile ───────────────────────────
class Accountant(TenantModel):
    user        = models.OneToOneField(User, on_delete=models.CASCADE)
    employee_id = models.CharField('Staff ID', max_length=20, blank=True, null=True)
    date_joined = models.DateField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['school', 'employee_id'], name='unique_accountant_id_per_school',
            violation_error_message='Another accountant in your school already has this staff ID.')]

    def save(self, *args, **kwargs):
        self._fill_school()
        if not self.employee_id and self.school_id:
            from .ids import new_staff_id
            self.employee_id = new_staff_id(Accountant, self.school, 'A')
        super().save(*args, **kwargs)

    def __str__(self):
        return self.user.display_name


# ── School leadership profile ─────────────────────────────
class Leader(TenantModel):
    """A school owner, headteacher or academic coordinator whose main job is leadership.
    The position sets their role (and so their default permissions). The title is only
    what the school calls them: Headmaster, Headmistress and Principal have the same access."""
    POSITIONS = (
        ('owner',       'School owner / Proprietor'),
        ('head',        'Headteacher (Headmaster, Headmistress or Principal)'),
        ('coordinator', 'Academic coordinator / Head of department'),
    )
    HEAD_TITLES = ('Headmaster', 'Headmistress', 'Principal', 'Head teacher')

    user        = models.OneToOneField(User, on_delete=models.CASCADE)
    position    = models.CharField(max_length=20, choices=POSITIONS)
    title       = models.CharField(max_length=60, blank=True,
                                   help_text='What the school calls this person, e.g. Headmistress or Principal.')
    department  = models.CharField(max_length=80, blank=True, help_text='For a head of department, e.g. Sciences.')
    sections    = models.JSONField(default=list, blank=True,
                                   help_text='Sections a coordinator looks after, e.g. ["lower_primary"].')
    employee_id = models.CharField('Staff ID', max_length=20, blank=True, null=True)
    date_joined = models.DateField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['school', 'employee_id'], name='unique_leader_id_per_school',
            violation_error_message='Another member of staff in your school already has this staff ID.')]

    def save(self, *args, **kwargs):
        self._fill_school()
        if not self.employee_id and self.school_id:
            from .ids import new_staff_id
            self.employee_id = new_staff_id(Leader, self.school, 'L')
        super().save(*args, **kwargs)

    @property
    def section_labels(self):
        from .structure import SECTION_LABELS
        return [SECTION_LABELS.get(s, s) for s in (self.sections or [])]

    def __str__(self):
        return self.user.display_name


# ── Student Profile ───────────────────────────────────────
class Student(TenantModel):
    GENDERS = (('female', 'Female'), ('male', 'Male'))
    # Where the pupil is in their school life. Their identity (name, IDs) never changes;
    # where they are enrolled each year is kept separately in Enrollment.
    APPLICANT, ACTIVE, PROMOTED, REPEATING = 'applicant', 'active', 'promoted', 'repeating'
    TRANSFERRED, WITHDRAWN, GRADUATED, SUSPENDED, ARCHIVED = 'transferred', 'withdrawn', 'graduated', 'suspended', 'archived'
    STATUSES = (
        (APPLICANT,   'Applicant'),
        (ACTIVE,      'Active'),
        (PROMOTED,    'Promoted'),
        (REPEATING,   'Repeating'),
        (TRANSFERRED, 'Transferred'),
        (WITHDRAWN,   'Withdrawn'),
        (GRADUATED,   'Graduated / Completed'),
        (SUSPENDED,   'Suspended'),
        (ARCHIVED,    'Archived'),
    )
    ON_ROLL = (ACTIVE, PROMOTED, REPEATING, SUSPENDED)       # counts as a pupil of the school
    IN_CLASS = (ACTIVE, PROMOTED, REPEATING)                 # shows on class lists and registers
    LEFT = (TRANSFERRED, WITHDRAWN, GRADUATED)               # has left; records are kept
    BLOOD_GROUPS = [(g, g) for g in ('A+', 'A-', 'B+', 'B-', 'AB+', 'AB-', 'O+', 'O-')]

    user             = models.OneToOneField(User, on_delete=models.PROTECT)
    # Both are made automatically when the pupil is admitted (see core/ids.py).
    student_id       = models.CharField('Student ID', max_length=20, blank=True, editable=False)
    admission_number = models.CharField(max_length=20, blank=True)
    date_admitted    = models.DateField(auto_now_add=True)

    # Personal details
    other_names      = models.CharField('Other names', max_length=100, blank=True)
    gender           = models.CharField(max_length=10, choices=GENDERS, blank=True)
    date_of_birth    = models.DateField(blank=True, null=True)
    nationality      = models.CharField(max_length=50, blank=True, default='Ghanaian')
    hometown         = models.CharField(max_length=80, blank=True)
    religion         = models.CharField(max_length=40, blank=True)
    home_address     = models.CharField('Home address', max_length=200, blank=True,
                                        help_text='House number, street, town or digital address')
    previous_school  = models.CharField('Previous school', max_length=120, blank=True)

    # Guardian
    guardian_name    = models.CharField(max_length=100, blank=True, null=True)
    guardian_relationship = models.CharField('Relationship', max_length=30, blank=True,
                                             help_text='e.g. Mother, Father, Aunt')
    guardian_phone   = models.CharField(max_length=15, blank=True, null=True)
    guardian_email   = models.EmailField('Guardian email', blank=True)
    guardian_occupation = models.CharField('Guardian occupation', max_length=100, blank=True)
    guardian_address = models.CharField('Guardian address', max_length=200, blank=True)

    # Emergency and health
    emergency_contact_name  = models.CharField('Emergency contact', max_length=100, blank=True,
                                               help_text='Someone other than the guardian, if possible')
    emergency_contact_phone = models.CharField('Emergency phone', max_length=15, blank=True)
    blood_group      = models.CharField(max_length=3, choices=BLOOD_GROUPS, blank=True)
    allergies        = models.CharField('Allergies', max_length=200, blank=True)
    medical_notes    = models.TextField('Medical notes', blank=True,
                                        help_text='Conditions, medication or anything a teacher should know')

    # Lifecycle. Changing status never deletes anything; every change is kept in StudentStatusChange.
    status             = models.CharField(max_length=12, choices=STATUSES, default=ACTIVE, db_index=True)
    status_changed_at  = models.DateTimeField(blank=True, null=True)
    left_on            = models.DateField('Date left', blank=True, null=True,
                                          help_text='Transfer, withdrawal or completion date')
    leaving_reason     = models.CharField(max_length=200, blank=True)
    destination_school = models.CharField('Destination school', max_length=120, blank=True)
    final_class        = models.ForeignKey('core.Class', on_delete=models.SET_NULL, null=True, blank=True,
                                           related_name='+', help_text='Last class, for leavers and graduates')
    archived_at        = models.DateTimeField(blank=True, null=True)
    archived_by        = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['school', 'admission_number'], name='unique_admission_number_per_school',
                violation_error_message='Another pupil in your school already has this admission number.'),
            models.UniqueConstraint(
                fields=['school', 'student_id'], name='unique_student_id_per_school',
                violation_error_message='Another pupil in your school already has this student ID.'),
        ]

    def save(self, *args, **kwargs):
        self._fill_school()
        if self.school_id:
            from .ids import new_admission_number, new_student_id
            if not self.student_id:
                self.student_id = new_student_id(Student, self.school)
            if not self.admission_number:
                self.admission_number = new_admission_number(Student, self.school)
        super().save(*args, **kwargs)

    def clean(self):
        # The school's plan sets how many pupils it can have.
        school = self.school if self.school_id else current_school()
        if not self.pk and school is not None and not school.can_add_pupils():
            raise ValidationError(
                f"Your {school.plan.name} plan allows {school.plan.max_pupils:,} pupils and the school has reached it. "
                "Change plan in School settings to add more.")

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

    @property
    def is_on_roll(self):
        return self.status in self.ON_ROLL

    @property
    def has_left(self):
        return self.status in self.LEFT or self.status == self.ARCHIVED

    def __str__(self):
        return f"{self.user.display_name} ({self.admission_number})"


# ── Parent / Guardian Profile ─────────────────────────────
class Parent(TenantModel):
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


class Class(TenantModel):
    """A class in one school. Its name is made from the standard structure in core/structure.py
    (section, class level, stream). A class can belong to one academic year; classes created
    before academic years were added have none and are used across years."""
    LEVELS = CLASS_LEVELS
    LEVEL_ORDER = {key: i for i, (key, _) in enumerate(LEVELS)}
    SECTIONS = CLASS_SECTIONS

    name          = models.CharField(max_length=50)        # e.g. "JHS 2"
    level         = models.CharField(max_length=10, choices=LEVELS, default='',
                                     help_text="JHS classes also take attendance per subject.")
    grade_level   = models.IntegerField(help_text="Year within the level, e.g. 2 for KG 2 or JHS 2.")
    class_teacher = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True,
                                      help_text="Takes the daily morning register.")
    section       = models.CharField(max_length=20, choices=SECTIONS, blank=True, editable=False)
    stream        = models.CharField(max_length=10, blank=True)
    academic_session = models.ForeignKey('core.AcademicSession', on_delete=models.PROTECT, null=True, blank=True,
                                         related_name='classes', verbose_name='Academic year')
    room          = models.CharField('Classroom', max_length=40, blank=True)
    capacity      = models.PositiveIntegerField(blank=True, null=True)
    is_active     = models.BooleanField('Active', default=True,
                                        help_text='Inactive classes keep their history but are hidden from new work.')

    class Meta:
        verbose_name_plural = "Classes"
        constraints = [models.UniqueConstraint(
            fields=['school', 'academic_session', 'name'], name='unique_class_name_per_school_year',
            violation_error_message='Your school already has a class with this name in this academic year.')]
        # Creche → Nursery → KG → Primary → JHS, then year, then name
        ordering = [models.Case(*[models.When(level=key, then=i) for i, (key, _) in enumerate(CLASS_LEVELS)],
                                output_field=models.IntegerField()), 'grade_level', 'name']

    @property
    def is_jhs(self):
        return self.level == 'jhs'

    @property
    def sort_key(self):
        return (self.LEVEL_ORDER.get(self.level, 99), self.grade_level, self.name)

    @property
    def level_code(self):
        from .structure import code_for
        return code_for(self.level, self.grade_level)

    @property
    def journey_order(self):
        from .structure import order_of
        return order_of(self.level, self.grade_level)

    @property
    def label(self):
        """Name plus academic year, for lists where several years appear: 'JHS 1A · 2026/2027'."""
        if self.academic_session_id:
            return f"{self.name} · {self.academic_session.name}"
        return self.name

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
        from .structure import section_for
        if not self.level:
            self.level = self.guess_level(self.name)
        self.section = section_for(self.level, self.grade_level)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


# ── Subject ───────────────────────────────────────────────
class Subject(TenantModel):
    name       = models.CharField(max_length=100)
    code       = models.CharField(max_length=10)
    class_name = models.ForeignKey(Class, on_delete=models.PROTECT, related_name='subjects')
    teacher    = models.ForeignKey(Teacher, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['school', 'code'], name='unique_subject_code_per_school',
            violation_error_message='Another subject in your school already uses this code.')]

    def __str__(self):
        return f"{self.name} · {self.class_name}"


# ── Enrollment (Student ↔ Class) ──────────────────────────
class Enrollment(TenantModel):
    """One pupil in one class for one academic year. A new year means a new row: promotion
    never overwrites the class a pupil was in before."""
    ACTIVE, PROMOTED, REPEATED, COMPLETED = 'active', 'promoted', 'repeated', 'completed'
    TRANSFERRED, WITHDRAWN, MOVED = 'transferred', 'withdrawn', 'moved'
    STATUSES = (
        (ACTIVE,      'Enrolled'),
        (PROMOTED,    'Promoted'),
        (REPEATED,    'Repeating the class'),
        (MOVED,       'Moved to another class'),
        (COMPLETED,   'Completed school'),
        (TRANSFERRED, 'Transferred out'),
        (WITHDRAWN,   'Withdrawn'),
    )
    LEFT = (TRANSFERRED, WITHDRAWN)          # left during the year: off the class list

    student       = models.ForeignKey(Student, on_delete=models.PROTECT)
    class_name    = models.ForeignKey(Class, on_delete=models.PROTECT)
    session       = models.CharField(max_length=20)        # e.g. "2026/2027"
    date_enrolled = models.DateField(auto_now_add=True)
    status        = models.CharField(max_length=12, choices=STATUSES, default=ACTIVE, db_index=True)
    ended_on      = models.DateField(blank=True, null=True)
    outcome_note  = models.CharField(max_length=200, blank=True)
    promoted_from = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='next_enrollments')
    decided_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        unique_together = ('student', 'class_name', 'session')

    def clean(self):
        if self.class_name_id and self.class_name.academic_session_id and self.session \
                and self.session != self.class_name.academic_session.name:
            raise ValidationError(f"{self.class_name.name} is a class for {self.class_name.academic_session.name}, "
                                  f"so the academic year must be {self.class_name.academic_session.name}.")

    def __str__(self):
        return f"{self.student} → {self.class_name} ({self.session})"


# ── Attendance ────────────────────────────────────────────
ATTENDANCE_STATUS = (
    ('present', 'Present'),
    ('absent',  'Absent'),
    ('late',    'Late'),
    ('excused', 'Excused'),
)


class DailyAttendance(TenantModel):
    """The morning class register, taken once a day for every class (Creche to JHS 3)."""
    STATUS     = ATTENDANCE_STATUS
    student    = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='daily_attendance')
    class_name = models.ForeignKey(Class, on_delete=models.PROTECT, related_name='daily_attendance')
    date       = models.DateField()
    status     = models.CharField(max_length=10, choices=STATUS, default='present')
    note       = models.CharField(max_length=120, blank=True)
    # Who took it first, and who changed it last. Every change is also kept in AttendanceChange.
    recorded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='registers_recorded')
    recorded_at = models.DateTimeField(null=True, blank=True)
    marked_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='registers_marked', verbose_name='last edited by')
    marked_at  = models.DateTimeField(auto_now=True, verbose_name='last edited at')
    correction_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ('student', 'date')
        ordering = ['-date']
        verbose_name = 'Daily register entry'
        verbose_name_plural = 'Daily register'

    def __str__(self):
        return f"{self.student} | {self.class_name} | {self.date} — {self.status}"


class Attendance(TenantModel):
    """Lesson attendance for one subject (JHS 1–3 only), taken by that subject's teacher."""
    STATUS    = ATTENDANCE_STATUS
    student   = models.ForeignKey(Student, on_delete=models.PROTECT)
    subject   = models.ForeignKey(Subject, on_delete=models.PROTECT)
    date      = models.DateField()
    status    = models.CharField(max_length=10, choices=STATUS, default='present')
    note      = models.CharField(max_length=120, blank=True)
    recorded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                    related_name='lessons_recorded')
    recorded_at = models.DateTimeField(null=True, blank=True)
    marked_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                  related_name='lessons_marked', verbose_name='last edited by')
    marked_at = models.DateTimeField(auto_now=True, verbose_name='last edited at')
    correction_reason = models.CharField(max_length=200, blank=True)

    class Meta:
        unique_together = ('student', 'subject', 'date')
        verbose_name = 'Lesson attendance'
        verbose_name_plural = 'Lesson attendance'

    def __str__(self):
        return f"{self.student} | {self.subject} | {self.date} — {self.status}"


class AttendanceChange(TenantModel):
    """One change to a saved attendance entry: what it was, what it became, who changed it,
    when and why. Rows are only ever added, never edited, so history can't be quietly rewritten."""
    KINDS = (('register', 'Morning register'), ('lesson', 'Lesson'))
    kind       = models.CharField(max_length=10, choices=KINDS)
    daily      = models.ForeignKey(DailyAttendance, on_delete=models.PROTECT, null=True, blank=True, related_name='changes')
    lesson     = models.ForeignKey(Attendance, on_delete=models.PROTECT, null=True, blank=True, related_name='changes')
    old_status = models.CharField(max_length=10, choices=ATTENDANCE_STATUS)
    new_status = models.CharField(max_length=10, choices=ATTENDANCE_STATUS)
    old_note   = models.CharField(max_length=120, blank=True)
    new_note   = models.CharField(max_length=120, blank=True)
    reason     = models.CharField(max_length=200, blank=True)
    changed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='attendance_changes')
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at', '-pk']
        constraints = [models.CheckConstraint(
            name='attchange_one_entry',
            condition=(models.Q(kind='register', daily__isnull=False, lesson__isnull=True)
                       | models.Q(kind='lesson', lesson__isnull=False, daily__isnull=True)))]

    def __str__(self):
        return f"{self.get_old_status_display()} → {self.get_new_status_display()} ({self.changed_at:%d %b %Y})"


class AttendanceCorrection(TenantModel):
    """A teacher asking the school admin to correct an entry they can no longer edit."""
    PENDING, APPROVED, DECLINED = 'pending', 'approved', 'declined'
    STATES = ((PENDING, 'Waiting'), (APPROVED, 'Approved'), (DECLINED, 'Declined'))
    kind             = models.CharField(max_length=10, choices=AttendanceChange.KINDS)
    daily            = models.ForeignKey(DailyAttendance, on_delete=models.PROTECT, null=True, blank=True, related_name='corrections')
    lesson           = models.ForeignKey(Attendance, on_delete=models.PROTECT, null=True, blank=True, related_name='corrections')
    requested_status = models.CharField(max_length=10, choices=ATTENDANCE_STATUS)
    reason           = models.CharField(max_length=200)
    requested_by     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='attendance_requests')
    requested_at     = models.DateTimeField(auto_now_add=True)
    state            = models.CharField(max_length=10, choices=STATES, default=PENDING)
    reviewed_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='attendance_reviews')
    reviewed_at      = models.DateTimeField(null=True, blank=True)
    review_note      = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-requested_at', '-pk']
        constraints = [models.CheckConstraint(
            name='attcorrection_one_entry',
            condition=(models.Q(kind='register', daily__isnull=False, lesson__isnull=True)
                       | models.Q(kind='lesson', lesson__isnull=False, daily__isnull=True)))]

    @property
    def record(self):
        return self.daily if self.kind == 'register' else self.lesson


# ── Grade ─────────────────────────────────────────────────
class Grade(TenantModel):
    TERMS = (
        ('term1', 'Term 1'),
        ('term2', 'Term 2'),
        ('term3', 'Term 3'),
    )
    # Scores are percentages (0-100). Different kinds of assessment are kept apart and never
    # averaged together.
    ASSESSMENT_TYPES = (
        ('term',        'Term result'),
        ('class_score', 'Class score (continuous assessment)'),
        ('exercise',    'Class exercise'),
        ('homework',    'Homework / assignment'),
        ('quiz',        'Quiz'),
        ('test',        'Class test'),
        ('project',     'Project / practical'),
        ('mid_term',    'Mid-term test'),
        ('exam',        'End-of-term examination'),
        ('mock',        'Mock examination'),
    )
    EXAM_TYPES = ('exam', 'mock')
    student      = models.ForeignKey(Student, on_delete=models.PROTECT)
    subject      = models.ForeignKey(Subject, on_delete=models.PROTECT)
    term         = models.CharField(max_length=10, choices=TERMS)
    score        = models.DecimalField(
        max_digits=5, decimal_places=2,
        validators=[MinValueValidator(0), MaxValueValidator(100)]
    )
    grade_letter = models.CharField(max_length=2, blank=True)
    remarks      = models.TextField(blank=True)
    # The academic year and class the result belongs to, kept on the result itself so it
    # stays right after the pupil moves on. Empty session = recorded before years were kept.
    session         = models.CharField('Academic year', max_length=20, blank=True, db_index=True)
    class_name      = models.ForeignKey(Class, on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='grades_recorded', verbose_name='Class')
    assessment_type = models.CharField(max_length=12, choices=ASSESSMENT_TYPES, default='term')
    recorded_by     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at      = models.DateTimeField(auto_now=True, null=True)
    # A mark for one assessment the school set up (see AssessmentComponent): the raw mark and what
    # it was out of are kept, and `score` is the percentage. Empty for results entered as a
    # single score. component_key is '' or the component's id, so a pupil has one mark per component.
    component     = models.ForeignKey('core.AssessmentComponent', on_delete=models.PROTECT, null=True, blank=True,
                                      related_name='marks')
    component_key = models.CharField(max_length=12, blank=True, default='', editable=False)
    raw_score     = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    out_of        = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)

    class Meta:
        unique_together = ('student', 'subject', 'term', 'session', 'assessment_type', 'component_key')
        constraints = [models.CheckConstraint(
            condition=models.Q(score__gte=0) & models.Q(score__lte=100), name='grade_score_0_to_100')]

    def save(self, *args, **kwargs):
        if self.subject_id and not self.class_name_id:
            self.class_name_id = self.subject.class_name_id
        if not self.session and self.subject_id:
            klass = self.subject.class_name
            if klass.academic_session_id:
                self.session = klass.academic_session.name
            else:
                current = AcademicSession.current()
                self.session = current.name if current else ''
        self.component_key = str(self.component_id) if self.component_id else ''
        self._fill_school()
        # The letter comes from the school's grading scale for this class's section, or the
        # built-in A+ to F scale when the school hasn't set one (see GradingScale).
        klass = self.class_name if self.class_name_id else (self.subject.class_name if self.subject_id else None)
        self.grade_letter = GradingScale.letter_for(self.score, self.school_id, klass.section if klass else '')
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} | {self.subject} | {self.term} — {self.grade_letter}"


# ── Fee Structure ─────────────────────────────────────────
class FeeStructure(TenantModel):
    class_name  = models.ForeignKey(Class, on_delete=models.PROTECT)
    term        = models.CharField(max_length=10, choices=Grade.TERMS)
    amount      = models.DecimalField(max_digits=10, decimal_places=2)
    description = models.TextField(blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount__gte=0), name='fee_amount_not_negative')]

    def __str__(self):
        return f"{self.class_name} · {self.get_term_display()} · {self.amount:,.2f}"


# ── Fee Payment ───────────────────────────────────────────
class FeePaymentQuerySet(TenantQuerySet):
    def valid(self):
        """Payments that count: not voided."""
        return self.filter(voided_at__isnull=True)


class FeePayment(TenantModel):
    """A receipt. Receipts are never deleted or re-priced: a mistake is put right by voiding
    the receipt (with a reason) and, for a wrong amount, issuing a corrected receipt that
    points back to it. See core/approvals.py."""
    METHODS = (
        ('cash',   'Cash'),
        ('momo',   'Mobile Money'),
        ('bank',   'Bank transfer'),
        ('cheque', 'Cheque'),
    )
    student        = models.ForeignKey(Student, on_delete=models.PROTECT)
    fee_structure  = models.ForeignKey(FeeStructure, on_delete=models.PROTECT)
    amount_paid    = models.DecimalField(max_digits=10, decimal_places=2)
    method         = models.CharField(max_length=10, choices=METHODS, default='cash')
    reference      = models.CharField(max_length=60, blank=True, help_text="MoMo / bank transaction ID")
    recorded_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                       related_name='payments_recorded')
    date           = models.DateField(auto_now_add=True)
    receipt_number = models.CharField(max_length=30, unique=True, blank=True)
    # The academic year the payment is for, so this year's totals never add up older years.
    # Empty only for old payments whose year couldn't be worked out (see migration 0015).
    session        = models.CharField('Academic year', max_length=20, blank=True)
    # Voiding keeps the receipt, marked void, and takes it out of every total.
    voided_at      = models.DateTimeField(blank=True, null=True)
    voided_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    void_reason    = models.CharField(max_length=200, blank=True)
    corrects       = models.ForeignKey('self', on_delete=models.PROTECT, null=True, blank=True,
                                       related_name='corrections', help_text='The voided receipt this one replaces')

    objects = models.Manager.from_queryset(FeePaymentQuerySet)()

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(amount_paid__gte=0),
                                              name='payment_amount_not_negative')]

    @property
    def is_void(self):
        return self.voided_at is not None

    @property
    def status_label(self):
        return 'Void' if self.is_void else ('Correction' if self.corrects_id else 'Valid')

    def save(self, *args, **kwargs):
        if not self.receipt_number:
            self.receipt_number = f"RCP-{timezone.now():%Y%m%d}-{uuid.uuid4().hex[:6].upper()}"
        if not self.session and self.student_id and self.fee_structure_id:
            self.session = payment_session(self.student_id, self.fee_structure.class_name_id)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.student} | Receipt #{self.receipt_number}{' (void)' if self.is_void else ''}"


def payment_session(student_id, class_id):
    """The academic year a payment for this pupil and class belongs to: their enrolment in that
    class in the current year if there is one, else their latest enrolment in it."""
    enrolled = Enrollment.objects.filter(student_id=student_id, class_name_id=class_id)
    current = AcademicSession.current()
    if current and enrolled.filter(session=current.name).exists():
        return current.name
    latest = enrolled.order_by('-session').values_list('session', flat=True).first()
    return latest or (current.name if current else '')


# ── Timetable ─────────────────────────────────────────────
class Timetable(TenantModel):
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
class AcademicSession(TenantModel):
    name         = models.CharField(max_length=20)      # e.g. "2026/2027"
    current_term = models.CharField(max_length=10, choices=Grade.TERMS, default='term1')
    is_current   = models.BooleanField(default=False)
    start_date   = models.DateField(blank=True, null=True)
    end_date     = models.DateField(blank=True, null=True)

    class Meta:
        ordering = ['-name']
        constraints = [models.UniqueConstraint(
            fields=['school', 'name'], name='unique_session_name_per_school',
            violation_error_message='Your school already has a session with this name.')]

    def save(self, *args, **kwargs):
        self._fill_school()
        if self.is_current:
            AcademicSession.objects.filter(school_id=self.school_id).exclude(pk=self.pk).update(is_current=False)
        super().save(*args, **kwargs)

    @classmethod
    def current(cls):
        return cls.objects.filter(is_current=True).first()

    def clean(self):
        if self.start_date and self.end_date and self.end_date <= self.start_date:
            raise ValidationError('The academic year must end after it starts.')

    def __str__(self):
        return f"{self.name}{' (current)' if self.is_current else ''}"


class AcademicTerm(TenantModel):
    """The dates of one term in an academic year. Optional: when dates are set, attendance is
    shown term by term in a student's history."""
    session    = models.ForeignKey(AcademicSession, on_delete=models.CASCADE, related_name='terms',
                                   verbose_name='Academic year')
    term       = models.CharField(max_length=10, choices=Grade.TERMS)
    start_date = models.DateField()
    end_date   = models.DateField()

    class Meta:
        ordering = ['-session__name', 'term']
        unique_together = ('session', 'term')
        constraints = [models.CheckConstraint(condition=models.Q(end_date__gte=models.F('start_date')),
                                              name='term_ends_after_it_starts')]

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError('The term must end after it starts.')
        if self.session_id and self.start_date and self.end_date:
            s = self.session
            if (s.start_date and self.start_date < s.start_date) or (s.end_date and self.end_date > s.end_date):
                raise ValidationError(f'The term must fall inside the {s.name} academic year.')
            clash = AcademicTerm.objects.filter(session=s, start_date__lte=self.end_date,
                                                end_date__gte=self.start_date).exclude(pk=self.pk)
            if clash.exists():
                raise ValidationError(f'These dates overlap {clash.first().get_term_display()}.')

    def __str__(self):
        return f"{self.session.name} · {self.get_term_display()}"


# ══════════════════════════════════════════════════════════
#   SECURITY
# ══════════════════════════════════════════════════════════
class SchoolSettings(TenantModel):
    """One row of settings per school, edited on the Security & settings page.
    The row with no school holds the platform's own sign-in settings."""
    school               = models.OneToOneField('core.School', on_delete=models.CASCADE, related_name='settings',
                                                null=True, blank=True, editable=False)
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

    # Promotion rules (used to suggest a decision; staff always decide)
    promotion_pass_mark  = models.PositiveIntegerField(
        default=50, validators=[MaxValueValidator(100)], verbose_name='Promotion pass mark (%)',
        help_text='A pupil whose average term result for the year is at least this is suggested for promotion.')
    promotion_min_attendance = models.PositiveIntegerField(
        default=0, validators=[MaxValueValidator(100)], verbose_name='Minimum attendance for promotion (%)',
        help_text='0 means attendance is not used.')
    require_promotion_approval = models.BooleanField(
        default=True, verbose_name='Promotion lists need approval',
        help_text='Someone with the "Approve promotion lists" permission, other than the person who prepared the list, must approve it.')
    # Financial controls (changed only by the proprietor, on the Approvals page)
    require_finance_approval = models.BooleanField(
        default=True, verbose_name='Financial changes need the proprietor\'s approval',
        help_text='Fee waivers, fee-structure changes, voided receipts, salary scales and large expenses '
                  'wait for someone with the "Approve" permission. Applies only once the school has a proprietor.')
    expense_approval_threshold = models.DecimalField(
        max_digits=10, decimal_places=2, default=1000, validators=[MinValueValidator(0)],
        verbose_name='Expenses above this amount need approval',
        help_text='Smaller expenses are recorded straight away and still appear in the audit trail. 0 means every expense.')
    # Data retention (records are archived, never deleted automatically)
    archive_leavers_after_years = models.PositiveIntegerField(
        blank=True, null=True, validators=[MaxValueValidator(100)], verbose_name='Archive leavers after (years)',
        help_text='Leave empty to keep leavers\' records unarchived.')
    retention_review_after_years = models.PositiveIntegerField(
        blank=True, null=True, validators=[MaxValueValidator(100)], verbose_name='Review archived records after (years)',
        help_text='Archived records older than this are listed for a retention review. Nothing is deleted automatically.')

    class Meta:
        verbose_name_plural = 'School settings'

    def save(self, *args, **kwargs):
        self._fill_school()
        super().save(*args, **kwargs)
        # Keep the school's name in step with the name set here
        if self.school_id and self.school.name != self.school_name:
            School.objects.filter(pk=self.school_id).update(name=self.school_name)

    @classmethod
    def load(cls):
        school = current_school()
        obj = cls.objects.filter(school=school).first()
        if obj is None:
            defaults = {'school_name': school.name} if school else {'school_name': 'ScAdmin'}
            obj = cls.objects.create(school=school, **defaults)
        return obj

    def __str__(self):
        return self.school_name


class BackupCode(TenantModel):
    """One-time codes for when the authenticator app isn't available. Stored hashed."""
    school    = models.ForeignKey('core.School', on_delete=models.CASCADE, related_name='+',
                                  null=True, blank=True, editable=False)
    user      = models.ForeignKey(User, on_delete=models.CASCADE, related_name='backup_codes')
    code_hash = models.CharField(max_length=128)
    used_at   = models.DateTimeField(blank=True, null=True)

    def _fill_school(self):
        if self.school_id is None and self.user_id:
            self.school_id = self.user.school_id     # a code belongs to its user's school
        super()._fill_school()

    def _may_have_no_school(self):
        return self.user_id is not None and self.user.school_id is None     # the platform owner's codes


class AuditLog(TenantModel):
    # Empty school = something the platform owner did
    def _may_have_no_school(self):
        return True

    school     = models.ForeignKey('core.School', on_delete=models.CASCADE, related_name='+',
                                   null=True, blank=True, editable=False)
    LEVELS = (('info', 'Info'), ('warning', 'Warning'), ('danger', 'Danger'))
    actor      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='audit_entries')
    action     = models.CharField(max_length=80)
    detail     = models.CharField(max_length=255, blank=True)
    level      = models.CharField(max_length=10, choices=LEVELS, default='info')
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Before and after values for a change, e.g. {"amount": ["1800.00", "1500.00"]}
    changes    = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        # The audit trail is add-only: an entry can't be rewritten once saved.
        if self.pk and not self._state.adding:
            raise ValidationError('Audit entries cannot be changed.')
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.created_at:%Y-%m-%d %H:%M} {self.actor or 'Unknown'}: {self.action}"


class IdentityVerification(TenantModel):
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
    card_front    = models.ImageField(upload_to=identity_path, storage=private_storage)
    card_back     = models.ImageField(upload_to=identity_path, storage=private_storage, blank=True)
    selfie        = models.ImageField(upload_to=identity_path, storage=private_storage, blank=True)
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
class Announcement(TenantModel):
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


class Assignment(TenantModel):
    subject      = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name='assignments')
    title        = models.CharField(max_length=140)
    instructions = models.TextField(blank=True)
    due_date     = models.DateField()
    max_score    = models.PositiveIntegerField(default=20)
    attachment   = models.FileField(upload_to=assignment_path, blank=True)
    created_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at   = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-due_date']

    @property
    def is_overdue(self):
        return self.due_date < timezone.localdate()

    def __str__(self):
        return f"{self.title} · {self.subject}"


class Submission(TenantModel):
    assignment   = models.ForeignKey(Assignment, on_delete=models.PROTECT, related_name='submissions')
    student      = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='submissions')
    text         = models.TextField(blank=True)
    file         = models.FileField(upload_to=submission_path, blank=True)
    submitted_at = models.DateTimeField(auto_now=True)
    score        = models.DecimalField(max_digits=5, decimal_places=1, blank=True, null=True)
    feedback     = models.TextField(blank=True)

    class Meta:
        unique_together = ('assignment', 'student')

    def __str__(self):
        return f"{self.student} · {self.assignment.title}"


class Message(TenantModel):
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


# ══════════════════════════════════════════════════════════
#   PERMISSIONS (see core/permissions.py)
# ══════════════════════════════════════════════════════════
class StaffResponsibility(TenantModel):
    """An extra responsibility held by a member of staff, e.g. a teacher who is also Head of
    Lower Primary. Ending it keeps the row, so it is clear who held it and when."""
    KINDS = (
        ('owner',       'School owner / Proprietor'),
        ('head',        'Headteacher (Headmaster, Headmistress or Principal)'),
        ('coordinator', 'Academic coordinator / Head of department'),
        ('bursar',      'Bursar duties'),
    )
    user       = models.ForeignKey(User, on_delete=models.CASCADE, related_name='responsibilities')
    kind       = models.CharField(max_length=20, choices=KINDS)
    title      = models.CharField(max_length=60, blank=True, help_text='e.g. Head of Lower Primary')
    sections   = models.JSONField(default=list, blank=True)
    is_active  = models.BooleanField(default=True)
    granted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    granted_at = models.DateTimeField(auto_now_add=True)
    ended_at   = models.DateTimeField(blank=True, null=True)
    ended_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['-is_active', '-granted_at']
        verbose_name_plural = 'Staff responsibilities'

    def __str__(self):
        return f"{self.user.display_name} · {self.title or self.get_kind_display()}"


class PermissionGrant(TenantModel):
    """A permission the school gave (allow) or withheld (deny) for one person, on top of
    their role and responsibilities."""
    user       = models.ForeignKey(User, on_delete=models.CASCADE, related_name='permission_grants')
    code       = models.CharField(max_length=40)
    allow      = models.BooleanField(default=True)
    reason     = models.CharField(max_length=200, blank=True)
    granted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ('user', 'code')

    def __str__(self):
        return f"{self.user.display_name}: {'+' if self.allow else '−'}{self.code}"


# ══════════════════════════════════════════════════════════
#   STUDENT LIFECYCLE AND ACADEMIC RECORDS
# ══════════════════════════════════════════════════════════
class StudentStatusChange(TenantModel):
    """One change to a pupil's status. Rows are only added, never edited."""
    student        = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='status_changes')
    old_status     = models.CharField(max_length=12, choices=Student.STATUSES)
    new_status     = models.CharField(max_length=12, choices=Student.STATUSES)
    effective_date = models.DateField()
    reason         = models.CharField(max_length=200, blank=True)
    destination_school = models.CharField(max_length=120, blank=True)
    changed_by     = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    changed_at     = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at', '-pk']

    def __str__(self):
        return f"{self.student} · {self.get_old_status_display()} → {self.get_new_status_display()}"


class PromotionBatch(TenantModel):
    """A promotion list for one class, from one academic year to the next.
    Draft → submitted → approved (applied) or returned."""
    DRAFT, SUBMITTED, APPLIED, RETURNED = 'draft', 'submitted', 'applied', 'returned'
    STATES = ((DRAFT, 'Draft'), (SUBMITTED, 'Waiting for approval'), (APPLIED, 'Approved and applied'),
              (RETURNED, 'Returned for changes'))
    from_session = models.ForeignKey(AcademicSession, on_delete=models.PROTECT, related_name='+')
    to_session   = models.ForeignKey(AcademicSession, on_delete=models.PROTECT, related_name='+')
    from_class   = models.ForeignKey(Class, on_delete=models.PROTECT, related_name='promotion_batches')
    state        = models.CharField(max_length=10, choices=STATES, default=DRAFT)
    note         = models.CharField(max_length=200, blank=True)
    created_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at   = models.DateTimeField(auto_now_add=True)
    submitted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    submitted_at = models.DateTimeField(blank=True, null=True)
    approved_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    approved_at  = models.DateTimeField(blank=True, null=True)
    review_note  = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        verbose_name_plural = 'Promotion batches'

    @property
    def editable(self):
        return self.state in (self.DRAFT, self.RETURNED)

    def __str__(self):
        return f"{self.from_class.name} · {self.from_session.name} → {self.to_session.name}"


class PromotionDecision(TenantModel):
    PROMOTE, REPEAT, MOVE, GRADUATE, LEAVE = 'promote', 'repeat', 'move', 'graduate', 'leave'
    DECISIONS = (
        (PROMOTE,  'Promote'),
        (REPEAT,   'Repeat the class'),
        (MOVE,     'Move to another class (skip or change)'),
        (GRADUATE, 'Completed school (graduate)'),
        (LEAVE,    'Not continuing (withdrawn)'),
    )
    batch          = models.ForeignKey(PromotionBatch, on_delete=models.CASCADE, related_name='decisions')
    student        = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='promotion_decisions')
    enrollment     = models.ForeignKey(Enrollment, on_delete=models.PROTECT, related_name='+')
    recommendation = models.CharField(max_length=10, choices=DECISIONS, blank=True)
    recommendation_reason = models.CharField(max_length=200, blank=True)
    average        = models.DecimalField(max_digits=5, decimal_places=1, blank=True, null=True)
    attendance     = models.PositiveIntegerField(blank=True, null=True)
    decision       = models.CharField(max_length=10, choices=DECISIONS, blank=True)
    target_class   = models.ForeignKey(Class, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    note           = models.CharField(max_length=200, blank=True)
    new_enrollment = models.ForeignKey(Enrollment, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        unique_together = ('batch', 'student')

    def __str__(self):
        return f"{self.student} · {self.get_decision_display() or 'undecided'}"


class StudentTermReport(TenantModel):
    """Comments for one pupil for one term, and their class position where the school records it."""
    student      = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='term_reports')
    session      = models.CharField('Academic year', max_length=20)
    term         = models.CharField(max_length=10, choices=Grade.TERMS)
    class_name   = models.ForeignKey(Class, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    teacher_comment = models.TextField('Class teacher\'s comment', blank=True)
    head_comment    = models.TextField('Headteacher\'s comment', blank=True)
    conduct      = models.CharField(max_length=80, blank=True)
    position     = models.PositiveIntegerField('Class position', blank=True, null=True)
    position_out_of = models.PositiveIntegerField('Out of', blank=True, null=True)
    recorded_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    updated_at   = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = ('student', 'session', 'term')
        ordering = ['-session', '-term']

    def clean(self):
        if self.position and self.position_out_of and self.position > self.position_out_of:
            raise ValidationError('The position can\'t be more than the class size.')


class StudentAward(TenantModel):
    CATEGORIES = (('academic', 'Academic'), ('sports', 'Sports'), ('arts', 'Arts & culture'),
                  ('leadership', 'Leadership'), ('conduct', 'Conduct'), ('other', 'Other'))
    student     = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='awards')
    title       = models.CharField(max_length=120)
    category    = models.CharField(max_length=12, choices=CATEGORIES, default='academic')
    awarded_on  = models.DateField()
    session     = models.CharField('Academic year', max_length=20, blank=True)
    description = models.CharField(max_length=255, blank=True)
    recorded_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-awarded_on', '-pk']

    def __str__(self):
        return f"{self.student} · {self.title}"


# ══════════════════════════════════════════════════════════
#   UPLOADED FILES: remove them with their record
# ══════════════════════════════════════════════════════════
# Without this, Ghana Card photos, pupils' photos and homework stay on disk after the person
# or record is deleted, or after a new photo replaces the old one.
from django.db import transaction                                      # noqa: E402
from django.db.models.signals import post_delete, pre_save            # noqa: E402
from django.dispatch import receiver                                    # noqa: E402

FILE_FIELDS = {
    'User': ('profile_pic',),
    'IdentityVerification': ('card_front', 'card_back', 'selfie'),
    'Assignment': ('attachment',),
    'Submission': ('file',),
    'School': ('logo',),
}


def _remove_file_later(storage, name):
    # Only once the database change is saved, so a failed save never loses a file.
    if name:
        transaction.on_commit(lambda: storage.exists(name) and storage.delete(name))


@receiver(post_delete)
def _delete_files_with_record(sender, instance, **kwargs):
    for name in FILE_FIELDS.get(sender.__name__, ()):
        f = getattr(instance, name, None)
        if f:
            _remove_file_later(f.storage, f.name)


@receiver(pre_save)
def _delete_replaced_files(sender, instance, **kwargs):
    names = FILE_FIELDS.get(sender.__name__)
    if not names or not instance.pk:
        return
    old = sender._base_manager.filter(pk=instance.pk).values(*names).first()
    if not old:
        return
    for name in names:
        new = getattr(instance, name)
        if old[name] and old[name] != (new.name if new else ''):
            _remove_file_later(getattr(instance, name).storage, old[name])


# ══════════════════════════════════════════════════════════
#   FINANCIAL CONTROLS AND APPROVALS (see core/approvals.py)
# ══════════════════════════════════════════════════════════
class ApprovalRequest(TenantModel):
    """A financial change waiting for the proprietor. The person who asks can never approve
    their own request. Requests are kept after they are decided."""
    WAIVER, FEE_CHANGE, EXPENSE, SALARY, VOID, CORRECTION = (
        'waiver', 'fee_change', 'expense', 'salary_scale', 'payment_void', 'payment_correction')
    KINDS = (
        (WAIVER,     'Fee waiver or scholarship'),
        (FEE_CHANGE, 'Fee-structure change'),
        (EXPENSE,    'Expense'),
        (SALARY,     'Salary-scale change'),
        (VOID,       'Void a receipt'),
        (CORRECTION, 'Correct a receipt amount'),
    )
    PENDING, APPROVED, REJECTED, CANCELLED = 'pending', 'approved', 'rejected', 'cancelled'
    STATES = ((PENDING, 'Waiting for approval'), (APPROVED, 'Approved'), (REJECTED, 'Rejected'),
              (CANCELLED, 'Withdrawn'))
    kind         = models.CharField(max_length=20, choices=KINDS)
    state        = models.CharField(max_length=10, choices=STATES, default=PENDING)
    summary      = models.CharField(max_length=200)
    reason       = models.CharField(max_length=300, blank=True)
    amount       = models.DecimalField(max_digits=12, decimal_places=2, blank=True, null=True)
    payload      = models.JSONField(default=dict, blank=True)
    student      = models.ForeignKey(Student, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    payment      = models.ForeignKey(FeePayment, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='approval_requests')
    requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    requested_at = models.DateTimeField(auto_now_add=True)
    decided_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    decided_at   = models.DateTimeField(blank=True, null=True)
    decision_note = models.CharField(max_length=300, blank=True)
    # True when it was applied straight away (no approver needed, or the approver asked)
    auto_applied = models.BooleanField(default=False)

    class Meta:
        ordering = ['-requested_at', '-pk']

    @property
    def is_pending(self):
        return self.state == self.PENDING

    def __str__(self):
        return f"{self.get_kind_display()} · {self.summary}"


class FeeWaiver(TenantModel):
    """A reduction to what a pupil owes for one academic year: a waiver, scholarship or discount.
    It counts only once approved. Ending it keeps the row."""
    KINDS = (('waiver', 'Fee waiver'), ('scholarship', 'Scholarship'), ('discount', 'Discount'),
             ('staff_child', 'Staff child discount'), ('sibling', 'Sibling discount'))
    PENDING, APPROVED, REJECTED, REVOKED = 'pending', 'approved', 'rejected', 'revoked'
    STATES = ((PENDING, 'Waiting for approval'), (APPROVED, 'Approved'), (REJECTED, 'Rejected'),
              (REVOKED, 'Ended'))
    student       = models.ForeignKey(Student, on_delete=models.PROTECT, related_name='fee_waivers')
    session       = models.CharField('Academic year', max_length=20)
    fee_structure = models.ForeignKey(FeeStructure, on_delete=models.PROTECT, null=True, blank=True,
                                      related_name='waivers', help_text='Leave empty for every term this year')
    kind          = models.CharField(max_length=20, choices=KINDS, default='waiver')
    percent       = models.DecimalField(max_digits=5, decimal_places=2, blank=True, null=True,
                                        validators=[MinValueValidator(0), MaxValueValidator(100)])
    amount        = models.DecimalField(max_digits=10, decimal_places=2, blank=True, null=True,
                                        validators=[MinValueValidator(0)])
    reason        = models.CharField(max_length=300)
    status        = models.CharField(max_length=10, choices=STATES, default=PENDING)
    request       = models.OneToOneField(ApprovalRequest, on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='waiver')
    created_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at    = models.DateTimeField(auto_now_add=True)
    approved_by   = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    approved_at   = models.DateTimeField(blank=True, null=True)
    ended_by      = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    ended_at      = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['-created_at', '-pk']

    def clean(self):
        if (self.percent is None) == (self.amount is None):
            raise ValidationError('Give either a percentage or an amount.')
        if self.amount is not None and not self.fee_structure_id:
            raise ValidationError('A fixed amount must be for one term\'s fee. Use a percentage for the whole year.')

    def applies_to(self, fs):
        return self.fee_structure_id is None or self.fee_structure_id == fs.pk

    def value_for(self, fs):
        """How much this waiver takes off one term's fee."""
        from decimal import Decimal
        if not self.applies_to(fs):
            return Decimal('0')
        if self.percent is not None:
            return (fs.amount * self.percent / Decimal('100')).quantize(Decimal('0.01'))
        return min(self.amount, fs.amount)

    @property
    def describe(self):
        size = f"{self.percent.normalize():f}%" if self.percent is not None else f"{self.amount:,.2f}"
        scope = (f"{self.fee_structure.class_name} · {self.fee_structure.get_term_display()}"
                 if self.fee_structure_id else f"all terms {self.session}")
        return f"{self.get_kind_display()} {size} · {scope}"

    def __str__(self):
        return f"{self.student} · {self.describe}"


class Expense(TenantModel):
    """Money the school spends. Above the school's threshold it waits for the proprietor."""
    CATEGORIES = (
        ('utilities', 'Utilities (light, water, internet)'), ('repairs', 'Repairs and maintenance'),
        ('supplies', 'Teaching and office supplies'), ('feeding', 'Feeding'), ('transport', 'Transport and fuel'),
        ('salaries', 'Salaries and allowances'), ('events', 'Events and PTA'), ('other', 'Other'),
    )
    PENDING, APPROVED, REJECTED = 'pending', 'approved', 'rejected'
    STATES = ((PENDING, 'Waiting for approval'), (APPROVED, 'Approved'), (REJECTED, 'Rejected'))
    date         = models.DateField(default=timezone.localdate)
    category     = models.CharField(max_length=20, choices=CATEGORIES, default='other')
    payee        = models.CharField(max_length=120)
    amount       = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(0.01)])
    description  = models.CharField(max_length=300)
    status       = models.CharField(max_length=10, choices=STATES, default=PENDING)
    request      = models.OneToOneField(ApprovalRequest, on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name='expense')
    requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    created_at   = models.DateTimeField(auto_now_add=True)
    approved_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    approved_at  = models.DateTimeField(blank=True, null=True)

    class Meta:
        ordering = ['-date', '-pk']

    def __str__(self):
        return f"{self.date} · {self.payee} · {self.amount:,.2f}"


class SalaryScale(TenantModel):
    """A salary grade, e.g. 'Teacher grade 2 · GH₵ 2,400 a month'. New scales and changes to
    the amount wait for the proprietor. Assigning staff to scales comes later."""
    name           = models.CharField(max_length=80)
    monthly_amount = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(0)])
    description    = models.CharField(max_length=200, blank=True)
    is_active      = models.BooleanField(default=True)
    updated_at     = models.DateTimeField(auto_now=True)
    approved_by    = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['school', 'name'], name='unique_salary_scale_per_school',
                                               violation_error_message='Your school already has a scale with this name.')]

    def __str__(self):
        return f"{self.name} · {self.monthly_amount:,.2f}/month"


# ── Grading set-up, result approval and mark history ──────
BUILT_IN_BANDS = ((90, 'A+', 'Excellent'), (80, 'A', 'Very good'), (70, 'B', 'Good'),
                  (60, 'C', 'Credit'), (50, 'D', 'Pass'), (0, 'F', 'Fail'))


class GradingScale(TenantModel):
    """Turns a percentage into a grade letter. A school can keep one scale for every class or
    give a section its own (e.g. JHS on a 1-9 scale). With no scale at all, the built-in
    A+ to F scale is used, so nothing changes for a school until it sets one up."""
    name       = models.CharField(max_length=60)
    section    = models.CharField(max_length=20, choices=CLASS_SECTIONS, blank=True,
                                  help_text='Leave empty to use it for every section without its own scale.')
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['section', 'name']
        constraints = [models.UniqueConstraint(fields=['school', 'section'], name='one_grading_scale_per_section')]

    def __str__(self):
        return self.name

    @classmethod
    def for_section(cls, school_id, section=''):
        scales = {s.section: s for s in cls._base_manager.filter(school_id=school_id, section__in=(section or '', ''))}
        return scales.get(section or '') or scales.get('')

    @classmethod
    def bands_for(cls, school_id, section=''):
        """[(min_score, letter, remark), ...] from the highest band down."""
        scale = cls.for_section(school_id, section) if school_id else None
        if scale:
            bands = [(float(b.min_score), b.letter, b.remark) for b in scale.bands.all()]
            if bands:
                return bands
        return [(float(m), l, r) for m, l, r in BUILT_IN_BANDS]

    @classmethod
    def letter_for(cls, score, school_id, section=''):
        score = float(score)
        for minimum, letter, _ in cls.bands_for(school_id, section):
            if score >= minimum:
                return letter
        return ''


class GradeBand(TenantModel):
    scale     = models.ForeignKey(GradingScale, on_delete=models.CASCADE, related_name='bands')
    min_score = models.DecimalField(max_digits=5, decimal_places=2,
                                    validators=[MinValueValidator(0), MaxValueValidator(100)])
    letter    = models.CharField(max_length=4)
    remark    = models.CharField(max_length=40, blank=True)

    class Meta:
        ordering = ['-min_score']
        unique_together = (('scale', 'min_score'), ('scale', 'letter'))
        constraints = [models.CheckConstraint(condition=models.Q(min_score__gte=0) & models.Q(min_score__lte=100),
                                              name='band_min_0_to_100')]

    def __str__(self):
        return f"{self.letter} from {self.min_score:g}"


class AssessmentComponent(TenantModel):
    """One part of a term's result, e.g. "Class exercises" worth 15% marked out of 20, or the
    end-of-term exam worth 70%. The weights of the parts that count must total 100% before
    results can be published. Mock exams usually don't count towards the term result."""
    KINDS = tuple(k for k in Grade.ASSESSMENT_TYPES if k[0] != 'term')
    name           = models.CharField(max_length=60)
    kind           = models.CharField(max_length=12, choices=KINDS)
    section        = models.CharField(max_length=20, choices=CLASS_SECTIONS, blank=True,
                                      help_text='Leave empty to use it in every section.')
    weight         = models.DecimalField('Weight (%)', max_digits=5, decimal_places=2, default=0,
                                         validators=[MinValueValidator(0), MaxValueValidator(100)])
    out_of         = models.DecimalField('Marked out of', max_digits=6, decimal_places=2, default=100,
                                         validators=[MinValueValidator(Decimal('0.5'))])
    counts_to_term = models.BooleanField('Counts towards the term result', default=True)
    is_active      = models.BooleanField(default=True)
    order          = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['section', 'order', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['school', 'section', 'name'], name='unique_component_name'),
            models.CheckConstraint(condition=models.Q(weight__gte=0) & models.Q(weight__lte=100), name='component_weight_0_to_100'),
            models.CheckConstraint(condition=models.Q(out_of__gt=0), name='component_out_of_positive'),
        ]

    def __str__(self):
        return f"{self.name} ({self.weight:g}%)" if self.counts_to_term else f"{self.name} (not counted)"


class ResultSheet(TenantModel):
    """The results for one subject, term and academic year, and how far they've got:
    draft (teacher entering) -> submitted -> approved -> published. Students and parents only
    ever see published results. Marks can only change while the sheet is a draft."""
    DRAFT, SUBMITTED, APPROVED, PUBLISHED = 'draft', 'submitted', 'approved', 'published'
    STATUSES = ((DRAFT, 'Draft'), (SUBMITTED, 'Submitted for approval'), (APPROVED, 'Approved'), (PUBLISHED, 'Published'))
    subject      = models.ForeignKey(Subject, on_delete=models.PROTECT, related_name='result_sheets')
    session      = models.CharField('Academic year', max_length=20, blank=True)
    term         = models.CharField(max_length=10, choices=Grade.TERMS)
    status       = models.CharField(max_length=10, choices=STATUSES, default=DRAFT, db_index=True)
    was_submitted = models.BooleanField(default=False, help_text='Changes after a first submission need a reason.')
    submitted_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    approved_at  = models.DateTimeField(null=True, blank=True)
    published_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    published_at = models.DateTimeField(null=True, blank=True)
    # The weights and scale used when the sheet was approved, kept for the record.
    scheme       = models.JSONField(default=dict, blank=True)
    legacy       = models.BooleanField(default=False, help_text='Published before ScAdmin kept result approval.')

    class Meta:
        ordering = ['-session', 'term', 'subject__name']
        unique_together = ('subject', 'session', 'term')

    def __str__(self):
        return f"{self.subject} · {self.get_term_display()} {self.session}"

    @property
    def is_locked(self):
        return self.status != self.DRAFT


class ResultSheetEvent(TenantModel):
    """Every move of a result sheet between statuses: who, when, and the note they left."""
    sheet       = models.ForeignKey(ResultSheet, on_delete=models.PROTECT, related_name='events')
    from_status = models.CharField(max_length=10, choices=ResultSheet.STATUSES)
    to_status   = models.CharField(max_length=10, choices=ResultSheet.STATUSES)
    note        = models.TextField(blank=True)
    by          = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    at          = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-at', '-pk']


class GradeChange(TenantModel):
    """A mark that changed after it was first saved: the old and new values, who, when and why.
    Nobody can edit or delete these."""
    grade       = models.ForeignKey(Grade, on_delete=models.PROTECT, related_name='changes')
    old_score   = models.DecimalField(max_digits=6, decimal_places=2, null=True)
    new_score   = models.DecimalField(max_digits=6, decimal_places=2, null=True)
    old_letter  = models.CharField(max_length=4, blank=True)
    new_letter  = models.CharField(max_length=4, blank=True)
    reason      = models.TextField(blank=True)
    changed_by  = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name='+')
    changed_at  = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-changed_at', '-pk']

    def save(self, *args, **kwargs):
        if self.pk:
            raise ValueError('Mark changes are a permanent record and cannot be edited.')
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Mark changes are a permanent record and cannot be deleted.')


# ── Backups and restores (platform owner only, never visible to schools) ──
class BackupRun(models.Model):
    """One backup: what it covered, where the encrypted file went, and whether it checked out.
    The file itself never sits under MEDIA_ROOT or anywhere the web server serves."""
    FULL, SCHOOL = 'full', 'school'
    KINDS = ((FULL, 'Whole platform'), (SCHOOL, 'One school'))
    RUNNING, OK, LOCAL_ONLY, FAILED = 'running', 'ok', 'local_only', 'failed'
    STATUSES = ((RUNNING, 'Running'), (OK, 'Completed'), (LOCAL_ONLY, 'Completed, not copied off-site'),
                (FAILED, 'Failed'))
    kind          = models.CharField(max_length=10, choices=KINDS, default=FULL)
    school        = models.ForeignKey('core.School', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    school_slug   = models.CharField(max_length=63, blank=True)
    tiers         = models.CharField(max_length=60, blank=True, help_text='daily, weekly, monthly, hourly, manual or pre-migrate')
    status        = models.CharField(max_length=12, choices=STATUSES, default=RUNNING, db_index=True)
    started_at    = models.DateTimeField(default=timezone.now, db_index=True)
    finished_at   = models.DateTimeField(null=True, blank=True)
    filename      = models.CharField(max_length=200, blank=True)
    local_path    = models.CharField(max_length=500, blank=True)
    offsite_key   = models.CharField(max_length=500, blank=True)
    size_bytes    = models.BigIntegerField(default=0)
    sha256        = models.CharField('Encrypted file SHA-256', max_length=64, blank=True)
    content_sha256 = models.CharField('Archive SHA-256 before encryption', max_length=64, blank=True)
    manifest      = models.JSONField(default=dict, blank=True)
    verified_at   = models.DateTimeField(null=True, blank=True)
    verify_ok     = models.BooleanField(null=True)
    verify_note   = models.TextField(blank=True)
    error         = models.TextField(blank=True)
    note          = models.CharField(max_length=200, blank=True)
    created_by    = models.CharField(max_length=150, blank=True, help_text='Person or "scheduler"')
    pruned_at     = models.DateTimeField(null=True, blank=True, help_text='When retention removed the files')

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return f"{self.get_kind_display()} {self.school_slug or ''} {self.started_at:%Y-%m-%d %H:%M}".replace('  ', ' ')

    @property
    def succeeded(self):
        return self.status in (self.OK, self.LOCAL_ONLY)


class RestoreRun(models.Model):
    """Every restoration, including practice restores into staging: who authorised it, why,
    where it went and what happened. Rows are never edited after they finish or deleted."""
    PLATFORM, SCHOOL_ALL, SCHOOL_MISSING, RECORDS = 'platform', 'school', 'missing', 'records'
    MODES = ((PLATFORM, 'Whole platform into an empty database'), (SCHOOL_ALL, 'One school into a database without it'),
             (SCHOOL_MISSING, "One school's missing records"), (RECORDS, 'Named records of one school'))
    backup        = models.ForeignKey(BackupRun, on_delete=models.PROTECT, null=True, blank=True, related_name='restores')
    backup_file   = models.CharField(max_length=500)
    mode          = models.CharField(max_length=10, choices=MODES)
    school_slug   = models.CharField(max_length=63, blank=True)
    target        = models.CharField('Target database', max_length=100)
    is_production = models.BooleanField(default=False)
    dry_run       = models.BooleanField(default=True)
    authorized_by = models.CharField(max_length=150)
    reason        = models.TextField()
    run_by        = models.CharField(max_length=150, blank=True)
    status        = models.CharField(max_length=10, default='running',
                                     choices=(('running', 'Running'), ('ok', 'Completed'), ('refused', 'Refused'),
                                              ('failed', 'Failed')))
    started_at    = models.DateTimeField(default=timezone.now)
    finished_at   = models.DateTimeField(null=True, blank=True)
    summary       = models.JSONField(default=dict, blank=True)
    log           = models.TextField(blank=True)
    pre_restore_backup = models.ForeignKey(BackupRun, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['-started_at']

    def __str__(self):
        return f"{self.get_mode_display()} · {self.school_slug or 'all schools'} → {self.target}"
