"""Numbers and IDs the school doesn't have to type.

  Admission number  AHA/2026/0007   school initials / year admitted / running number
  Student ID        STU-7K3M-9QX2   random, never reused, safe to print on ID cards
  Staff ID          AHA-T-4K8P2M    school initials - T (teacher) or A (accountant) - random

Letters that are easy to misread (0/O, 1/I/L) are left out of the random parts.
Each one is checked against the school's existing records before it is used.
"""
import re
import secrets

from django.utils import timezone

from .tenancy import unscoped

ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'


def random_part(length):
    return ''.join(secrets.choice(ALPHABET) for _ in range(length))


def school_code(school):
    """Initials of the school's name, e.g. Accra Hills Academy -> AHA (2 to 4 letters)."""
    words = [w for w in re.split(r'[^A-Za-z]+', getattr(school, 'name', '') or '') if w]
    skip = {'OF', 'THE', 'AND', 'FOR'}
    code = ''.join(w[0] for w in words if w.upper() not in skip).upper()[:4]
    if len(code) < 2:
        code = re.sub(r'[^A-Za-z]', '', getattr(school, 'slug', '') or 'SCH').upper()[:3] or 'SCH'
    return code


def _taken(model, school_id, field, value):
    with unscoped():
        return model.objects.filter(school_id=school_id, **{field: value}).exists()


def unique_random(model, school_id, field, make, tries=20):
    for _ in range(tries):
        value = make()
        if not _taken(model, school_id, field, value):
            return value
    raise RuntimeError(f'Could not find a free {field}; try again.')


def new_student_id(model, school):
    return unique_random(model, school.pk, 'student_id', lambda: f'STU-{random_part(4)}-{random_part(4)}')


def new_staff_id(model, school, letter):
    code = school_code(school)
    return unique_random(model, school.pk, 'employee_id', lambda: f'{code}-{letter}-{random_part(6)}')


def new_admission_number(model, school, year=None):
    """The next free running number for this school and year, e.g. AHA/2026/0008."""
    year = year or timezone.localdate().year
    prefix = f'{school_code(school)}/{year}/'
    with unscoped():
        existing = model.objects.filter(school_id=school.pk, admission_number__startswith=prefix) \
                                .values_list('admission_number', flat=True)
        numbers = [int(m.group(1)) for v in existing if (m := re.fullmatch(re.escape(prefix) + r'(\d+)', v))]
    n = max(numbers, default=0) + 1
    while _taken(model, school.pk, 'admission_number', f'{prefix}{n:04d}'):
        n += 1
    return f'{prefix}{n:04d}'
