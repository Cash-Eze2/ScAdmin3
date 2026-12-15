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
