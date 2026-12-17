from django import forms
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from .models import (
    User, Student, Teacher, Accountant, Parent, Class, Subject, Enrollment,
    FeeStructure, FeePayment, Timetable, AcademicSession,
    SchoolSettings, IdentityVerification, Announcement, Assignment, Submission, Message,
    ghana_card_validator,
)


class StyledFormMixin:
    """Adds the design system's input classes to every field."""
    def _style(self):
        for field in self.fields.values():
            w = field.widget
            if isinstance(w, forms.CheckboxInput):
                css = 'form-check-input'
            elif isinstance(w, (forms.CheckboxSelectMultiple, forms.RadioSelect)):
                css = 'choice-list'
            elif isinstance(w, (forms.Select, forms.SelectMultiple)):
                css = 'form-select'
            elif isinstance(w, forms.ClearableFileInput):
                css = 'form-file'
            else:
                css = 'form-control'
            w.attrs.setdefault('class', css)


# ── Person forms: create the login (User) and the profile together ──
class PersonForm(StyledFormMixin, forms.ModelForm):
    first_name = forms.CharField(max_length=150)
    last_name  = forms.CharField(max_length=150)
    email      = forms.EmailField(required=False)
    phone_number = forms.CharField(max_length=15, required=False)
    username   = forms.CharField(max_length=150)
    password   = forms.CharField(
        widget=forms.PasswordInput, required=False,
        help_text="Leave blank to keep the current password.",
    )
    role = None   # set in subclasses
    field_order = ['first_name', 'last_name', 'username', 'password', 'email', 'phone_number']
    USER_FIELDS = ('first_name', 'last_name', 'email', 'phone_number', 'username')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            for f in self.USER_FIELDS:
                self.fields[f].initial = getattr(self.instance.user, f)
        else:
            self.fields['password'].required = True
            self.fields['password'].help_text = ''
        self._style()

    def clean_username(self):
        username = self.cleaned_data['username']
        qs = User.objects.filter(username=username)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.user_id)
        if qs.exists():
            raise forms.ValidationError("That username is already taken.")
        return username

    @transaction.atomic
    def save(self, commit=True):
        profile = super().save(commit=False)
        user = profile.user if profile.pk else User(role=self.role)
        for f in self.USER_FIELDS:
            setattr(user, f, self.cleaned_data[f])
        if self.cleaned_data.get('password'):
            user.set_password(self.cleaned_data['password'])
        user.save()
        profile.user = user
        profile.save()
        return profile


class StudentForm(PersonForm):
    role = 'student'

    class Meta:
        model  = Student
        fields = ['admission_number', 'date_of_birth', 'guardian_name', 'guardian_phone']
        widgets = {'date_of_birth': forms.DateInput(attrs={'type': 'date'})}


class TeacherForm(PersonForm):
    role = 'teacher'

    class Meta:
        model  = Teacher
        fields = ['employee_id', 'qualification']


class AccountantForm(PersonForm):
    role = 'accountant'

    class Meta:
        model  = Accountant
        fields = ['employee_id']


class ParentForm(PersonForm):
    role = 'parent'

    class Meta:
        model  = Parent
        fields = ['relationship', 'occupation', 'children']
        widgets = {'children': forms.SelectMultiple(attrs={'size': 6})}
        help_texts = {'children': 'Hold Ctrl (Cmd on Mac) to pick more than one child.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['children'].queryset = Student.objects.select_related('user').order_by('user__last_name')

    @transaction.atomic
    def save(self, commit=True):
        profile = super().save(commit)
        self.save_m2m()
        return profile


# ── Simple model forms ──
def simple_form(model_cls, field_list, widget_map=None):
    class _Form(StyledFormMixin, forms.ModelForm):
        class Meta:
            model   = model_cls
            fields  = field_list
            widgets = widget_map or {}

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._style()
    _Form.__name__ = f"{model_cls.__name__}Form"
    return _Form


ClassForm           = simple_form(Class, ['name', 'level', 'grade_level', 'class_teacher'])
SubjectForm         = simple_form(Subject, ['name', 'code', 'class_name', 'teacher'])
EnrollmentForm      = simple_form(Enrollment, ['student', 'class_name', 'session'])
FeeStructureForm    = simple_form(FeeStructure, ['class_name', 'term', 'amount', 'description'],
                                  {'description': forms.Textarea(attrs={'rows': 2})})
AcademicSessionForm = simple_form(AcademicSession, ['name', 'current_term', 'is_current'])
TimetableForm       = simple_form(Timetable, ['class_name', 'subject', 'day', 'start_time', 'end_time'],
                                  {'start_time': forms.TimeInput(attrs={'type': 'time'}),
                                   'end_time':   forms.TimeInput(attrs={'type': 'time'})})


class FeePaymentForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = FeePayment
        fields = ['student', 'fee_structure', 'amount_paid', 'method', 'reference']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()

    def clean(self):
        data = super().clean()
        student, fs, amount = data.get('student'), data.get('fee_structure'), data.get('amount_paid')
        if student and fs and amount is not None:
            if amount <= 0:
                raise forms.ValidationError("Amount must be greater than zero.")
            paid = (FeePayment.objects.filter(student=student, fee_structure=fs)
                    .exclude(pk=self.instance.pk)
                    .aggregate(t=Sum('amount_paid'))['t'] or 0)
            remaining = fs.amount - paid
            if amount > remaining:
                raise forms.ValidationError(f"This is more than the remaining balance ({remaining}).")
        return data


class ProfileForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = User
        fields = ['first_name', 'last_name', 'email', 'phone_number', 'address', 'currency', 'profile_pic']
        widgets = {'address': forms.Textarea(attrs={'rows': 2})}
        help_texts = {'currency': 'How money amounts are shown to you. Amounts are not converted.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


# ══════════════════════════════════════════════════════════
#   SECURITY & IDENTITY
# ══════════════════════════════════════════════════════════

    def clean_profile_pic(self):
        return check_upload(self.cleaned_data.get('profile_pic'), max_mb=5, extensions=('jpg', 'jpeg', 'png', 'webp'))


class SchoolSettingsForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = SchoolSettings
        fields = ['school_name', 'school_motto', 'require_2fa_staff', 'require_2fa_parents',
                  'require_id_staff', 'lockout_threshold', 'lockout_minutes',
                  'session_timeout_minutes', 'payment_instructions']
        widgets = {'payment_instructions': forms.Textarea(attrs={'rows': 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class IdentityForm(StyledFormMixin, forms.ModelForm):
    consent = forms.BooleanField(
        label="I consent to the school checking my Ghana Card details with the National "
              "Identification Authority, in line with the Data Protection Act, 2012 (Act 843).")

    class Meta:
        model  = IdentityVerification
        fields = ['card_number', 'date_of_birth', 'card_front', 'card_back', 'selfie']
        labels = {'card_number': 'Ghana Card number', 'card_front': 'Front of card',
                  'card_back': 'Back of card', 'selfie': 'Selfie'}
        widgets = {
            'card_number': forms.TextInput(attrs={'placeholder': 'GHA-123456789-0', 'autocomplete': 'off',
                                                  'data-ghana-card': '', 'maxlength': '15',
                                                  'pattern': r'GHA-\d{9}-\d', 'inputmode': 'text'}),
            'date_of_birth': forms.DateInput(attrs={'type': 'date'}),
            'card_front': forms.ClearableFileInput(attrs={'accept': 'image/*', 'capture': 'environment'}),
            'card_back': forms.ClearableFileInput(attrs={'accept': 'image/*', 'capture': 'environment'}),
            'selfie': forms.ClearableFileInput(attrs={'accept': 'image/*', 'capture': 'user'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Photos are required the first time; a resubmission may keep the photos already on file.
        for name in ('card_front', 'card_back', 'selfie'):
            self.fields[name].required = not getattr(self.instance, name, None)
        self._style()

    def clean_card_number(self):
        number = self.cleaned_data['card_number'].strip().upper().replace(' ', '')
        ghana_card_validator(number)
        taken = IdentityVerification.objects.filter(card_number=number)
        if self.instance.user_id:
            taken = taken.exclude(user_id=self.instance.user_id)
        if taken.exists():
            raise forms.ValidationError("This Ghana Card is already linked to another account.")
        return number

    def clean(self):
        data = super().clean()
        for name in ('card_front', 'card_back', 'selfie'):
            f = data.get(name)
            if f and hasattr(f, 'size') and f.size > 6 * 1024 * 1024:
                self.add_error(name, 'Photo is too large (max 6 MB).')
        return data


class RejectForm(StyledFormMixin, forms.Form):
    reason = forms.CharField(max_length=255, widget=forms.TextInput(
        attrs={'placeholder': 'e.g. Selfie does not match the card photo'}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


# ══════════════════════════════════════════════════════════
#   COMMUNICATION & LEARNING
# ══════════════════════════════════════════════════════════
class AnnouncementForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = Announcement
        fields = ['title', 'body', 'audience', 'pinned']
        widgets = {'body': forms.Textarea(attrs={'rows': 5})}

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user is not None and user.role == 'teacher':
            self.fields['audience'].choices = [c for c in Announcement.AUDIENCES if c[0] in ('students', 'parents')]
            del self.fields['pinned']
        self._style()


# ── Upload checks ────────────────────────────────────────
UPLOAD_EXTENSIONS = ('pdf', 'doc', 'docx', 'ppt', 'pptx', 'xls', 'xlsx', 'txt', 'jpg', 'jpeg', 'png')
UPLOAD_MAX_MB = 10


def check_upload(f, max_mb=UPLOAD_MAX_MB, extensions=UPLOAD_EXTENSIONS):
    """Only common school file types, and not too big."""
    if not f or not hasattr(f, 'size'):
        return f
    ext = f.name.rsplit('.', 1)[-1].lower() if '.' in f.name else ''
    if ext not in extensions:
        raise forms.ValidationError(f"That file type isn't allowed. Use one of: {', '.join(extensions)}.")
    if f.size > max_mb * 1024 * 1024:
        raise forms.ValidationError(f'Files can be up to {max_mb} MB.')
    return f


class AssignmentForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = Assignment
        fields = ['subject', 'title', 'instructions', 'due_date', 'max_score', 'attachment']
        widgets = {'instructions': forms.Textarea(attrs={'rows': 4}),
                   'due_date': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, subjects=None, **kwargs):
        super().__init__(*args, **kwargs)
        if subjects is not None:
            self.fields['subject'].queryset = subjects
        self._style()

    def clean_attachment(self):
        return check_upload(self.cleaned_data.get('attachment'))

    def clean_due_date(self):
        due = self.cleaned_data['due_date']
        if not self.instance.pk and due < timezone.localdate():
            raise forms.ValidationError("The due date can't be in the past.")
        return due


class SubmissionForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = Submission
        fields = ['text', 'file']
        labels = {'text': 'Your answer', 'file': 'Attach a file (optional)'}
        widgets = {'text': forms.Textarea(attrs={'rows': 6})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()

    def clean_file(self):
        return check_upload(self.cleaned_data.get('file'))

    def clean(self):
        data = super().clean()
        if not data.get('text') and not data.get('file') and not self.instance.file:
            raise forms.ValidationError("Write an answer or attach a file.")
        return data


class MessageEditForm(StyledFormMixin, forms.ModelForm):
    """Fix a message after sending: subject and text only, the people stay the same."""
    class Meta:
        model  = Message
        fields = ['subject', 'body']
        widgets = {'body': forms.Textarea(attrs={'rows': 6})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class MessageForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = Message
        fields = ['recipient', 'subject', 'body']
        labels = {'recipient': 'To'}
        widgets = {'body': forms.Textarea(attrs={'rows': 6})}

    def __init__(self, *args, recipients=None, **kwargs):
        super().__init__(*args, **kwargs)
        if recipients is not None:
            self.fields['recipient'].queryset = recipients
        self.fields['recipient'].label_from_instance = lambda u: f"{u.display_name} · {u.get_role_display()}"
        self._style()


# ══════════════════════════════════════════════════════════
#   SCHOOLS ON THE PLATFORM: sign-up, plans, branding
# ══════════════════════════════════════════════════════════
from django.contrib.auth import password_validation  # noqa: E402

from .models import (  # noqa: E402
    CLASS_LEVELS, GHANA_REGIONS, PLAN_FEATURES, RESERVED_SLUGS, Plan, School, slug_validator,
)

SIGNUP_LEVELS = CLASS_LEVELS


def clean_school_slug(value, exclude_pk=None):
    value = (value or '').strip().lower()
    slug_validator(value)
    if value in RESERVED_SLUGS:
        raise forms.ValidationError('That address is reserved. Please choose another.')
    qs = School.objects.filter(slug=value)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    if qs.exists():
        raise forms.ValidationError('Another school already uses that address.')
    return value


class SignupSchoolForm(forms.Form):
    name = forms.CharField(label='School name', max_length=120,
                           widget=forms.TextInput(attrs={'placeholder': 'Accra Hills Academy', 'autofocus': True}))
    slug = forms.CharField(label='School web address', max_length=30,
                           help_text='Lowercase letters, numbers and hyphens.',
                           widget=forms.TextInput(attrs={'placeholder': 'accrahills', 'autocapitalize': 'none',
                                                         'spellcheck': 'false', 'data-slug': '1'}))
    region = forms.ChoiceField(choices=[('', 'Choose a region')] + [(r, r) for r in GHANA_REGIONS])
    levels = forms.MultipleChoiceField(label='Levels you teach', choices=SIGNUP_LEVELS,
                                       widget=forms.CheckboxSelectMultiple)
    expected_pupils = forms.IntegerField(label='About how many pupils?', min_value=1, max_value=20000)
    phone = forms.CharField(label='School phone', max_length=20, required=False)

    def clean_slug(self):
        return clean_school_slug(self.cleaned_data.get('slug'))


class SignupPlanForm(forms.Form):
    plan = forms.ModelChoiceField(queryset=Plan.objects.none(), widget=forms.RadioSelect, empty_label=None)
    billing_cycle = forms.ChoiceField(choices=School.CYCLES, initial='term', widget=forms.RadioSelect)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['plan'].queryset = Plan.objects.filter(is_public=True)


class SignupAdminForm(forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField(help_text='Sign-in alerts and password resets go here.')
    username = forms.CharField(max_length=150, help_text='You sign in with this.',
                               widget=forms.TextInput(attrs={'autocapitalize': 'none'}))
    password1 = forms.CharField(label='Password', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))
    password2 = forms.CharField(label='Repeat password', widget=forms.PasswordInput(attrs={'autocomplete': 'new-password'}))
    agree = forms.BooleanField(label='I agree to the ScAdmin terms and confirm I may manage this school\'s data.')

    def clean_username(self):
        value = self.cleaned_data['username'].strip()
        User.username_validator(value)
        return value

    def clean(self):
        data = super().clean()
        p1, p2 = data.get('password1'), data.get('password2')
        if p1 and p2 and p1 != p2:
            self.add_error('password2', 'The two passwords don\'t match.')
        elif p1:
            try:
                password_validation.validate_password(
                    p1, User(username=data.get('username', ''), email=data.get('email', ''),
                             first_name=data.get('first_name', ''), last_name=data.get('last_name', '')))
            except forms.ValidationError as e:
                self.add_error('password1', e)
        return data


class PlanForm(forms.ModelForm):
    features = forms.MultipleChoiceField(choices=[(k, l) for k, l, _ in PLAN_FEATURES],
                                         widget=forms.CheckboxSelectMultiple, required=False)

    class Meta:
        model = Plan
        fields = ['name', 'code', 'tagline', 'price_term', 'price_year', 'max_pupils', 'features',
                  'sort_order', 'is_public', 'highlighted']


class SchoolAccountForm(forms.ModelForm):
    """What the platform owner can change about a school."""
    class Meta:
        model = School
        fields = ['name', 'plan', 'billing_cycle', 'status', 'trial_ends', 'notes']
        widgets = {'trial_ends': forms.DateInput(attrs={'type': 'date'}),
                   'notes': forms.Textarea(attrs={'rows': 3})}


class BrandingForm(forms.ModelForm):
    """What a school admin can change about their own school."""
    school_motto = forms.CharField(max_length=200, required=False, label='Motto')

    class Meta:
        model = School
        fields = ['name', 'logo', 'brand_color', 'phone', 'email']
        labels = {'name': 'School name', 'brand_color': 'Brand colour'}
        widgets = {'brand_color': forms.TextInput(attrs={'type': 'color'})}
        help_texts = {'logo': 'PNG or JPG, up to 2 MB. Shown on the sign-in page, sidebar and receipts.'}

    def clean_logo(self):
        logo = self.cleaned_data.get('logo')
        if logo and hasattr(logo, 'size') and logo.size > 2 * 1024 * 1024:
            raise forms.ValidationError('The logo must be 2 MB or smaller.')
        return logo
