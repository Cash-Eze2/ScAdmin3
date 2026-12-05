from django import forms
from django.db import transaction
from django.db.models import Sum
from .models import (
    User, Student, Teacher, Class, Subject, Enrollment,
    FeeStructure, FeePayment, Timetable, AcademicSession,
)


class StyledFormMixin:
    """Adds Bootstrap's form-control class to every field."""
    def _style(self):
        for field in self.fields.values():
            css = 'form-check-input' if isinstance(field.widget, forms.CheckboxInput) else 'form-control'
            if isinstance(field.widget, forms.Select):
                css = 'form-select'
            field.widget.attrs.setdefault('class', css)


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


ClassForm           = simple_form(Class, ['name', 'grade_level', 'class_teacher'])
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
        fields = ['student', 'fee_structure', 'amount_paid']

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
        fields = ['first_name', 'last_name', 'email', 'phone_number', 'address', 'profile_pic']
        widgets = {'address': forms.Textarea(attrs={'rows': 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._style()
