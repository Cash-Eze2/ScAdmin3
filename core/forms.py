import re
from django import forms
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.text import slugify
from .models import (
    User, Student, Teacher, Accountant, Parent, Class, Subject, Enrollment,
    FeeStructure, FeePayment, Timetable, AcademicSession, AcademicTerm, Leader, StaffResponsibility,
    StudentTermReport, StudentAward, FeeWaiver, Expense, SalaryScale,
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
            # A friendly first option instead of Django's "---------".
            if isinstance(w, forms.Select) and not isinstance(w, forms.SelectMultiple):
                if getattr(field, 'empty_label', None) == '---------':
                    field.empty_label = 'Choose…'
                elif hasattr(field, 'choices') and not hasattr(field, 'queryset'):
                    field.choices = [(v, 'Choose…' if v == '' and l == '---------' else l) for v, l in field.choices]
            # Browsers otherwise fill these boxes with the signed-in admin's own saved
            # name, username and password, which looks like "old names" in a new form.
            if isinstance(w, forms.PasswordInput):
                w.attrs.setdefault('autocomplete', 'new-password')
            elif not isinstance(w, (forms.CheckboxInput, forms.ClearableFileInput)):
                w.attrs.setdefault('autocomplete', 'off')

    # Optional: [('Heading', ['field', ...]), ...] to show the form in titled groups.
    sections = None

    def grouped(self):
        if not self.sections:
            return None
        seen, groups = set(), []
        for title, names in self.sections:
            fields = [self[n] for n in names if n in self.fields and not self.fields[n].widget.is_hidden]
            seen.update(names)
            if fields:
                groups.append((title, fields))
        rest = [bf for bf in self.visible_fields() if bf.name not in seen]
        if rest:
            groups.append(('Other details', rest))
        return groups


# ── Person forms: create the login (User) and the profile together ──
class PersonForm(StyledFormMixin, forms.ModelForm):
    first_name = forms.CharField(max_length=150)
    last_name  = forms.CharField(max_length=150)
    email      = forms.EmailField(required=False)
    phone_number = forms.CharField(max_length=15, required=False)
    username   = forms.CharField(max_length=150, required=False,
                                 help_text="Leave blank to make one from the name, e.g. ama.mensah")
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
        username = (self.cleaned_data.get('username') or '').strip()
        if not username:
            if self.instance.pk:
                return self.instance.user.username
            return self.suggest_username()
        qs = User.objects.filter(username=username)
        if self.instance.pk:
            qs = qs.exclude(pk=self.instance.user_id)
        if qs.exists():
            raise forms.ValidationError("That username is already taken.")
        return username

    def suggest_username(self):
        first = slugify(self.data.get(self.add_prefix('first_name'), '')).replace('-', '')
        last = slugify(self.data.get(self.add_prefix('last_name'), '')).replace('-', '')
        base = '.'.join(p for p in (first, last) if p)[:140] or self.role
        name, n = base, 1
        while User.objects.filter(username=name).exists():
            n += 1
            name = f"{base}{n}"
        return name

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


LOGIN_FIELDS = ['username', 'password', 'email', 'phone_number']


class StudentForm(PersonForm):
    role = 'student'
    # On a new pupil the form also enrols them in a class.
    class_name = forms.ModelChoiceField(queryset=Class.objects.none(), required=False, label='Class',
                                        help_text='The class the pupil joins.')
    session = forms.CharField(max_length=20, required=False, label='Academic year', help_text='e.g. 2026/2027')
    require_class = False

    sections = [
        ('Pupil', ['first_name', 'other_names', 'last_name', 'gender', 'date_of_birth', 'nationality',
                   'hometown', 'religion', 'home_address', 'previous_school']),
        ('Admission', ['class_name', 'session', 'admission_number']),
        ('Parent or guardian', ['guardian_name', 'guardian_relationship', 'guardian_phone', 'guardian_email',
                                'guardian_occupation', 'guardian_address']),
        ('Emergency and health', ['emergency_contact_name', 'emergency_contact_phone', 'blood_group',
                                  'allergies', 'medical_notes']),
        ('Sign-in for the pupil', LOGIN_FIELDS),
    ]

    class Meta:
        model  = Student
        fields = ['admission_number', 'other_names', 'gender', 'date_of_birth', 'nationality', 'hometown',
                  'religion', 'home_address', 'previous_school',
                  'guardian_name', 'guardian_relationship', 'guardian_phone', 'guardian_email',
                  'guardian_occupation', 'guardian_address',
                  'emergency_contact_name', 'emergency_contact_phone', 'blood_group', 'allergies', 'medical_notes']
        widgets = {'date_of_birth': forms.DateInput(attrs={'type': 'date'}),
                   'medical_notes': forms.Textarea(attrs={'rows': 2})}
        help_texts = {'admission_number': 'Leave blank and ScAdmin makes one, e.g. AHA/2026/0007.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            # Moving class is done on Enrollments, so the history is kept.
            del self.fields['class_name'], self.fields['session']
            self.fields['admission_number'].help_text = ''
            self.fields['admission_number'].required = True
        else:
            self.fields['class_name'].queryset = Class.objects.filter(is_active=True)
            self.fields['class_name'].required = self.require_class
            current = AcademicSession.current()
            self.fields['session'].initial = current.name if current else ''
        self.fields['date_of_birth'].widget.attrs['max'] = timezone.localdate().isoformat()

    def clean_admission_number(self):
        return (self.cleaned_data.get('admission_number') or '').strip().upper()

    def clean_date_of_birth(self):
        dob = self.cleaned_data.get('date_of_birth')
        if dob and dob > timezone.localdate():
            raise forms.ValidationError("The date of birth can't be in the future.")
        return dob

    def clean(self):
        data = super().clean()
        klass = data.get('class_name')
        if not self.instance.pk and klass and not (data.get('session') or '').strip():
            self.add_error('session', 'Enter the academic year, e.g. 2026/2027.')
        elif klass and klass.academic_session_id and (data.get('session') or '').strip() != klass.academic_session.name:
            self.add_error('session', f'{klass.name} is a class for {klass.academic_session.name}.')
        return data

    @transaction.atomic
    def save(self, commit=True):
        student = super().save(commit)
        klass = self.cleaned_data.get('class_name')
        if klass and 'class_name' in self.fields:
            Enrollment.objects.get_or_create(student=student, class_name=klass,
                                             session=self.cleaned_data['session'].strip())
        return student


class AdmissionForm(StudentForm):
    """Enrolling a brand-new pupil: their details, the class, and their sign-in, in one go."""
    require_class = True


STAFF_ID_HELP = 'Leave blank and ScAdmin makes one, e.g. AHA-T-4K8P2M.'


class TeacherForm(PersonForm):
    role = 'teacher'
    sections = [('Teacher', ['first_name', 'last_name', 'employee_id', 'qualification']),
                ('Sign-in', LOGIN_FIELDS)]

    class Meta:
        model  = Teacher
        fields = ['employee_id', 'qualification']
        help_texts = {'employee_id': STAFF_ID_HELP}


class AccountantForm(PersonForm):
    role = 'accountant'
    sections = [('Accountant', ['first_name', 'last_name', 'employee_id']), ('Sign-in', LOGIN_FIELDS)]

    class Meta:
        model  = Accountant
        fields = ['employee_id']
        help_texts = {'employee_id': STAFF_ID_HELP}


def section_field(label='Sections', help_text=''):
    from .structure import SECTIONS
    return forms.MultipleChoiceField(choices=SECTIONS, required=False, label=label,
                                     widget=forms.CheckboxSelectMultiple, help_text=help_text)


class LeaderForm(PersonForm):
    """School owner, headteacher or coordinator. Their position decides their role and default
    permissions; the title (Headmaster, Headmistress, Principal...) is only a name."""
    sections = [('Leadership', ['first_name', 'last_name', 'position', 'title', 'department',
                                'leader_sections', 'employee_id']),
                ('Sign-in', LOGIN_FIELDS)]
    leader_sections = section_field('Sections looked after', 'For coordinators: the sections they oversee.')

    class Meta:
        model  = Leader
        fields = ['position', 'title', 'department', 'employee_id']
        help_texts = {'employee_id': STAFF_ID_HELP}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields['leader_sections'].initial = self.instance.sections
        self._style()

    @property
    def role(self):
        return self.cleaned_data.get('position') or 'head'

    def clean(self):
        data = super().clean()
        if data.get('position') == 'coordinator' and not data.get('leader_sections') and not data.get('department'):
            self.add_error('leader_sections', 'Choose the sections this coordinator looks after.')
        return data

    @transaction.atomic
    def save(self, commit=True):
        self.instance.sections = list(self.cleaned_data.get('leader_sections') or [])
        profile = super().save(commit)
        if profile.user.role != profile.position:
            profile.user.role = profile.position
            profile.user.save(update_fields=['role'])
        return profile


class ResponsibilityForm(StyledFormMixin, forms.ModelForm):
    sections_field = section_field('Sections', 'For coordinators: the sections this covers.')

    class Meta:
        model = StaffResponsibility
        fields = ['kind', 'title']
        labels = {'kind': 'Responsibility'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()

    def save(self, commit=True):
        self.instance.sections = list(self.cleaned_data.get('sections_field') or [])
        return super().save(commit)


class LifecycleForm(StyledFormMixin, forms.Form):
    action = forms.ChoiceField()
    effective_date = forms.DateField(widget=forms.DateInput(attrs={'type': 'date'}), required=False,
                                     help_text='Leave empty for today.')
    reason = forms.CharField(max_length=200, required=False)
    destination_school = forms.CharField(max_length=120, required=False, help_text='For transfers.')

    def __init__(self, *args, actions=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['action'].choices = list(actions)
        self._style()

    def clean_effective_date(self):
        day = self.cleaned_data.get('effective_date')
        if day and day > timezone.localdate():
            raise forms.ValidationError("The date can't be in the future.")
        return day


class TermReportForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = StudentTermReport
        fields = ['session', 'term', 'conduct', 'teacher_comment', 'head_comment', 'position', 'position_out_of']
        widgets = {'teacher_comment': forms.Textarea(attrs={'rows': 2}), 'head_comment': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, can_head=False, **kwargs):
        super().__init__(*args, **kwargs)
        if not can_head:
            del self.fields['head_comment']
        self._style()


class AwardForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model = StudentAward
        fields = ['title', 'category', 'awarded_on', 'session', 'description']
        widgets = {'awarded_on': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()

    def clean_awarded_on(self):
        day = self.cleaned_data.get('awarded_on')
        if day and day > timezone.localdate():
            raise forms.ValidationError("The date can't be in the future.")
        return day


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


# The class structure lives in core/structure.py; these names are kept for existing imports.
from .structure import LEVEL_NAMES, LEVEL_YEARS, class_name_for  # noqa: E402,F401


class ClassForm(StyledFormMixin, forms.ModelForm):
    stream = forms.CharField(max_length=10, required=False, label='Stream',
                             help_text='Optional, e.g. A, B or Gold, when a year has more than one class.')

    class Meta:
        model  = Class
        fields = ['level', 'grade_level', 'stream', 'name', 'academic_session', 'class_teacher',
                  'room', 'capacity', 'is_active']
        labels = {'grade_level': 'Year', 'name': 'Class name'}
        help_texts = {
            'level': 'JHS classes also take attendance per subject.',
            'grade_level': 'Creche 1 · Nursery 1–2 · KG 1–2 · Basic 1–6 · JHS 1–3',
            'name': 'Leave blank and ScAdmin names it from the level, year and stream, e.g. JHS 1A.',
            'academic_session': 'Leave empty to use this class every year.',
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['level'].choices = [('', 'Choose a level')] + list(Class.LEVELS)
        self.fields['grade_level'].required = False
        self.fields['grade_level'].widget.attrs.update({'min': 1, 'max': 6})
        self.fields['name'].required = False
        self.fields['class_teacher'].queryset = Teacher.objects.select_related('user').order_by('user__last_name')
        self.fields['class_teacher'].help_text = 'Takes the daily morning register.'
        self.fields['academic_session'].required = False
        self.fields['academic_session'].empty_label = 'Every year'
        for f in ('level', 'grade_level', 'stream', 'name'):
            self.fields[f].widget.attrs['data-class-part'] = f
        self._style()

    def clean(self):
        data = super().clean()
        level = data.get('level')
        if not level:
            return data
        years = LEVEL_YEARS[level]
        year = data.get('grade_level') or (1 if years == 1 else None)
        if year is None:
            self.add_error('grade_level', f'Enter the year (1 to {years}).')
            return data
        if not 1 <= year <= years:
            self.add_error('grade_level', f"{dict(Class.LEVELS)[level]} runs from year 1 to {years}."
                           if years > 1 else f"{dict(Class.LEVELS)[level]} has one year, so use 1.")
            return data
        data['grade_level'] = year
        data['stream'] = (data.get('stream') or '').strip().upper()
        name = (data.get('name') or '').strip() or class_name_for(level, year, data.get('stream'))
        data['name'] = name
        same = Class.objects.filter(name__iexact=name, academic_session=data.get('academic_session'))
        if same.exclude(pk=self.instance.pk).exists():
            self.add_error('name', f'Your school already has a class called {name}. Add a stream, e.g. {name}B.'
                           if not data.get('stream') else f'Your school already has a class called {name}.')
        return data


class SubjectForm(StyledFormMixin, forms.ModelForm):
    """A new subject can go to several classes at once (one subject per class)."""
    classes = forms.ModelMultipleChoiceField(
        queryset=Class.objects.none(), required=False, widget=forms.CheckboxSelectMultiple, label='Classes',
        help_text='Tick every class that takes this subject. Each gets its own subject and code.')

    class Meta:
        model  = Subject
        fields = ['name', 'code', 'class_name', 'teacher']
        labels = {'name': 'Subject', 'class_name': 'Class'}
        help_texts = {'code': 'Leave blank and ScAdmin makes one, e.g. MAT-JHS1A.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['code'].required = False
        self.fields['teacher'].queryset = Teacher.objects.select_related('user').order_by('user__last_name')
        if self.instance.pk:
            del self.fields['classes']
        else:
            del self.fields['class_name']
            self.fields['classes'].queryset = Class.objects.all()
            self.fields['classes'].required = True
            self.order_fields(['name', 'classes', 'teacher', 'code'])
        self.created = []
        self._style()

    @staticmethod
    def make_code(name, klass, wanted='', taken=()):
        """e.g. Mathematics in JHS 1A -> MAT-JHS1A (10 characters at most, never reused)."""
        base = wanted or re.sub(r'[^A-Za-z]', '', name).upper()[:3] or 'SUB'
        code = f"{base}-{re.sub(r'[^A-Za-z0-9]', '', klass.name).upper()}"[:10]
        candidate, n = code, 1
        while candidate in taken or Subject.objects.filter(code=candidate).exists():
            n += 1
            candidate = f"{code[:10 - len(str(n))]}{n}"
        return candidate

    def clean(self):
        data = super().clean()
        name = (data.get('name') or '').strip()
        code = (data.get('code') or '').strip().upper()
        data['code'] = code
        targets = list(data.get('classes') or []) if 'classes' in self.fields else \
            ([data['class_name']] if data.get('class_name') else [])
        for klass in targets:
            clash = Subject.objects.filter(class_name=klass, name__iexact=name).exclude(pk=self.instance.pk)
            if name and clash.exists():
                self.add_error('classes' if 'classes' in self.fields else 'name',
                               f'{klass} already has {name}.')
        if 'classes' in self.fields and code and len(targets) == 1 and Subject.objects.filter(code=code).exists():
            self.add_error('code', 'Another subject in your school already uses this code.')
        return data

    def _post_clean(self):
        if 'classes' in self.fields:
            return        # new subjects are checked in clean() and created one per class in save()
        if not self.cleaned_data.get('code'):
            self.cleaned_data['code'] = self.instance.code    # keep the code it already had
        super()._post_clean()

    @transaction.atomic
    def save(self, commit=True):
        if self.instance.pk:
            return super().save(commit)
        name, teacher = self.cleaned_data['name'].strip(), self.cleaned_data.get('teacher')
        classes = list(self.cleaned_data['classes'])
        wanted = self.cleaned_data.get('code')
        taken = set()
        for klass in classes:
            code = wanted if (wanted and len(classes) == 1) else self.make_code(name, klass, wanted, taken)
            taken.add(code)
            self.created.append(Subject.objects.create(name=name, code=code, class_name=klass, teacher=teacher))
        self.instance = self.created[0]
        return self.instance


class EnrollmentForm(StyledFormMixin, forms.ModelForm):
    """Put a pupil who is already in ScAdmin into a class, e.g. promotion to the next year."""
    class Meta:
        model  = Enrollment
        fields = ['student', 'class_name', 'session']
        labels = {'student': 'Pupil', 'class_name': 'Class', 'session': 'Academic year'}
        help_texts = {'session': 'e.g. 2026/2027'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = Student.objects.select_related('user').order_by(
            'user__last_name', 'user__first_name')
        self.fields['student'].empty_label = 'Choose a pupil'
        self.fields['class_name'].empty_label = 'Choose a class'
        self.fields['class_name'].queryset = Class.objects.filter(is_active=True).select_related('academic_session')
        self.fields['class_name'].label_from_instance = lambda c: c.label
        if not self.instance.pk:
            current = AcademicSession.current()
            self.fields['session'].initial = current.name if current else ''
        self._style()
FeeStructureForm    = simple_form(FeeStructure, ['class_name', 'term', 'amount', 'description'],
                                  {'description': forms.Textarea(attrs={'rows': 2})})
AcademicSessionForm = simple_form(AcademicSession, ['name', 'start_date', 'end_date', 'current_term', 'is_current'],
                                  {'start_date': forms.DateInput(attrs={'type': 'date'}),
                                   'end_date': forms.DateInput(attrs={'type': 'date'})})
AcademicTermForm    = simple_form(AcademicTerm, ['session', 'term', 'start_date', 'end_date'],
                                  {'start_date': forms.DateInput(attrs={'type': 'date'}),
                                   'end_date': forms.DateInput(attrs={'type': 'date'})})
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
            from .finance import remaining_for
            remaining = remaining_for(student, fs, exclude_payment=self.instance if self.instance.pk else None)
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
                  'session_timeout_minutes', 'payment_instructions',
                  'promotion_pass_mark', 'promotion_min_attendance', 'require_promotion_approval',
                  'archive_leavers_after_years', 'retention_review_after_years']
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


LOGO_FORMATS = {'PNG': 'png', 'JPEG': 'jpg', 'WEBP': 'webp'}     # what Pillow calls them → file ending
LOGO_MAX_BYTES = 2 * 1024 * 1024
LOGO_MIN_SIDE, LOGO_MAX_SIDE = 32, 4000


class BrandingForm(StyledFormMixin, forms.ModelForm):
    """What a school admin can change about their own school."""
    school_motto = forms.CharField(max_length=200, required=False, label='Motto')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['logo'].widget.attrs.setdefault('class', 'form-file')
        self.fields['brand_color'].widget.attrs.setdefault('class', 'form-control form-color')
        self._style()

    class Meta:
        model = School
        fields = ['name', 'logo', 'brand_color', 'phone', 'email']
        labels = {'name': 'School name', 'brand_color': 'Brand colour'}
        widgets = {
            'brand_color': forms.TextInput(attrs={'type': 'color'}),
            # Plain file box: removing the logo is its own button, so it's logged.
            'logo': forms.FileInput(attrs={'accept': 'image/png,image/jpeg,image/webp', 'data-logo-input': ''}),
        }
        help_texts = {'logo': 'PNG, JPG or WebP, up to 2 MB and at least 32 × 32 pixels. '
                              'Shown on the sign-in page, sidebar and receipts.'}

    def clean_logo(self):
        """Check the picture itself, not just its name: real PNG/JPG/WebP, small enough,
        sensible size. The file is saved under a new random name."""
        import secrets
        from django.core.files.uploadedfile import UploadedFile
        from PIL import Image, UnidentifiedImageError

        logo = self.cleaned_data.get('logo')
        if not logo or not isinstance(logo, UploadedFile):
            return logo                          # nothing new uploaded
        if logo.size > LOGO_MAX_BYTES:
            raise forms.ValidationError('The logo must be 2 MB or smaller.')
        ext = logo.name.rsplit('.', 1)[-1].lower() if '.' in logo.name else ''
        if ext not in ('png', 'jpg', 'jpeg', 'webp'):
            raise forms.ValidationError('Upload a PNG, JPG or WebP picture.')
        try:
            logo.seek(0)
            img = Image.open(logo)
            fmt, (w, h) = img.format, img.size
            img.verify()                          # catches broken or disguised files
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
            raise forms.ValidationError("That file isn't a picture we can read. Upload a PNG, JPG or WebP.")
        finally:
            logo.seek(0)
        if fmt not in LOGO_FORMATS:
            raise forms.ValidationError('Upload a PNG, JPG or WebP picture.')
        if min(w, h) < LOGO_MIN_SIDE:
            raise forms.ValidationError(f'The logo is too small ({w} × {h}). Use one at least 32 × 32 pixels.')
        if max(w, h) > LOGO_MAX_SIDE:
            raise forms.ValidationError(f'The logo is too large ({w} × {h}). Use one under 4000 pixels wide.')
        logo.name = f'logo-{secrets.token_hex(6)}.{LOGO_FORMATS[fmt]}'
        return logo


# ══════════════════════════════════════════════════════════
#   FINANCIAL CONTROLS AND APPROVALS
# ══════════════════════════════════════════════════════════
class FeePaymentEditForm(StyledFormMixin, forms.ModelForm):
    """Editing a receipt: only how it was paid. The amount, pupil and fee can't be changed;
    use "Void or correct" instead, so the old and new figures stay on record."""
    class Meta:
        model  = FeePayment
        fields = ['method', 'reference']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class PaymentVoidForm(StyledFormMixin, forms.Form):
    ACTIONS = (('void', 'Void this receipt (the money was not received, or it was recorded twice)'),
               ('correct', 'Correct the amount (void it and issue a corrected receipt)'))
    action     = forms.ChoiceField(choices=ACTIONS, widget=forms.RadioSelect, initial='void')
    new_amount = forms.DecimalField(required=False, min_value=0.01, max_digits=10, decimal_places=2,
                                    label='Correct amount', help_text='Only for a correction.')
    reason     = forms.CharField(max_length=200, widget=forms.Textarea(attrs={'rows': 2}),
                                 help_text='Kept with the receipt and in the audit trail.')

    def __init__(self, *args, payment=None, **kwargs):
        self.payment = payment
        super().__init__(*args, **kwargs)
        self._style()

    def clean(self):
        data = super().clean()
        if data.get('action') == 'correct':
            amount = data.get('new_amount')
            if amount is None:
                self.add_error('new_amount', 'Enter the correct amount.')
            elif self.payment is not None and amount == self.payment.amount_paid:
                self.add_error('new_amount', 'That is the amount already on the receipt.')
        return data


class FeeWaiverForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = FeeWaiver
        fields = ['student', 'session', 'kind', 'fee_structure', 'percent', 'amount', 'reason']
        labels = {'fee_structure': 'Term fee', 'percent': 'Percentage off', 'amount': 'Or a fixed amount off'}
        help_texts = {'percent': 'e.g. 50 for half fees. Use either a percentage or an amount.'}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['student'].queryset = Student.objects.select_related('user').order_by('user__last_name', 'user__first_name')
        self.fields['fee_structure'].queryset = FeeStructure.objects.select_related('class_name').order_by('class_name__name', 'term')
        self.fields['fee_structure'].required = False
        self.fields['fee_structure'].empty_label = 'Every term this year'
        if not self.instance.pk and not self.initial.get('session'):
            current = AcademicSession.current()
            self.fields['session'].initial = current.name if current else ''
        self._style()

    def clean(self):
        data = super().clean()
        student, fs = data.get('student'), data.get('fee_structure')
        if student and fs and not Enrollment.objects.filter(student=student, class_name=fs.class_name,
                                                            session=data.get('session')).exists():
            self.add_error('fee_structure', f'{student} is not enrolled in {fs.class_name} for {data.get("session")}.')
        return data


class ExpenseForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model   = Expense
        fields  = ['date', 'category', 'payee', 'amount', 'description']
        widgets = {'date': forms.DateInput(attrs={'type': 'date'})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class SalaryScaleForm(StyledFormMixin, forms.ModelForm):
    reason = forms.CharField(max_length=300, required=False, help_text='Why the change is needed.')

    class Meta:
        model  = SalaryScale
        fields = ['name', 'monthly_amount', 'description', 'is_active']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()


class FinanceSettingsForm(StyledFormMixin, forms.ModelForm):
    class Meta:
        model  = SchoolSettings
        fields = ['require_finance_approval', 'expense_approval_threshold']

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()
