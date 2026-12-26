"""
The standard Ghanaian basic-school class structure, kept in one place.

Every part of ScAdmin that needs a section, a class level, a class name or "the class
after this one" reads it from here, so class names are never typed out in other files.

    Kindergarten        KG1, KG2
    Lower Primary       Basic 1, Basic 2, Basic 3
    Upper Primary       Basic 4, Basic 5, Basic 6
    Junior High School  JHS1, JHS2, JHS3

Creche and Nursery come before KG for schools that run them. They were already supported
before this structure was added, so existing classes and registers keep working.
"""

# (code, label) in school order. Lower and Upper Primary are separate sections.
SECTIONS = (
    ('pre_school',    'Pre-school (Creche & Nursery)'),
    ('kg',            'Kindergarten'),
    ('lower_primary', 'Lower Primary'),
    ('upper_primary', 'Upper Primary'),
    ('jhs',           'Junior High School'),
)
SECTION_LABELS = dict(SECTIONS)
# The Ghanaian basic-school sections (pre-school is optional).
BASIC_SECTIONS = ('kg', 'lower_primary', 'upper_primary', 'jhs')

# Every class level in school order:
#   code, label, section, level (the Class.level value), year within the level (Class.grade_level)
CLASS_LEVELS = (
    ('CR1',  'Creche',    'pre_school',    'creche',  1),
    ('N1',   'Nursery 1', 'pre_school',    'nursery', 1),
    ('N2',   'Nursery 2', 'pre_school',    'nursery', 2),
    ('KG1',  'KG1',       'kg',            'kg',      1),
    ('KG2',  'KG2',       'kg',            'kg',      2),
    ('B1',   'Basic 1',   'lower_primary', 'primary', 1),
    ('B2',   'Basic 2',   'lower_primary', 'primary', 2),
    ('B3',   'Basic 3',   'lower_primary', 'primary', 3),
    ('B4',   'Basic 4',   'upper_primary', 'primary', 4),
    ('B5',   'Basic 5',   'upper_primary', 'primary', 5),
    ('B6',   'Basic 6',   'upper_primary', 'primary', 6),
    ('JHS1', 'JHS1',      'jhs',           'jhs',     1),
    ('JHS2', 'JHS2',      'jhs',           'jhs',     2),
    ('JHS3', 'JHS3',      'jhs',           'jhs',     3),
)
LEVEL_CODES = [c[0] for c in CLASS_LEVELS]
_BY_CODE = {c[0]: c for c in CLASS_LEVELS}
_BY_LEVEL = {(c[3], c[4]): c for c in CLASS_LEVELS}

# How each level is written in a class name, and how many years it has.
LEVEL_NAMES = {'creche': 'Creche', 'nursery': 'Nursery', 'kg': 'KG', 'primary': 'Basic', 'jhs': 'JHS'}
LEVEL_YEARS = {'creche': 1, 'nursery': 2, 'kg': 2, 'primary': 6, 'jhs': 3}

FINAL_CODE = 'JHS3'     # completing this class completes basic school


def level_choices(sections=None):
    return [(c[0], c[1]) for c in CLASS_LEVELS if sections is None or c[2] in sections]


def info(code):
    """{'code', 'label', 'section', 'level', 'grade'} for a level code such as 'B4', or None."""
    c = _BY_CODE.get(code)
    return dict(zip(('code', 'label', 'section', 'level', 'grade'), c)) if c else None


def code_for(level, grade):
    c = _BY_LEVEL.get((level, grade))
    return c[0] if c else None


def section_for(level, grade):
    """Section of a class from its level and year, e.g. ('primary', 4) -> 'upper_primary'."""
    c = _BY_LEVEL.get((level, grade))
    if c:
        return c[2]
    if level == 'primary':
        return 'lower_primary' if (grade or 1) <= 3 else 'upper_primary'
    return {'creche': 'pre_school', 'nursery': 'pre_school', 'kg': 'kg', 'jhs': 'jhs'}.get(level, '')


def order_of(level, grade):
    """Position in the school journey, used to sort and compare classes (KG1 < Basic 1 < JHS3)."""
    c = _BY_LEVEL.get((level, grade))
    return LEVEL_CODES.index(c[0]) if c else 99


def next_level(level, grade):
    """(level, grade) of the class that follows, or None after JHS3."""
    c = _BY_LEVEL.get((level, grade))
    if not c:
        return None
    i = LEVEL_CODES.index(c[0])
    if i + 1 >= len(LEVEL_CODES):
        return None
    n = CLASS_LEVELS[i + 1]
    return n[3], n[4]


def is_final(level, grade):
    return code_for(level, grade) == FINAL_CODE


def class_name_for(level, year, stream=''):
    """e.g. ('jhs', 1, 'A') -> 'JHS 1A'; ('creche', 1, '') -> 'Creche'."""
    label = LEVEL_NAMES.get(level, '')
    stream = (stream or '').strip().upper()
    if LEVEL_YEARS.get(level, 1) == 1:
        return f"{label} {stream}".strip()
    return f"{label} {year}{stream}"


def stream_from_name(level, year, name):
    """The stream letters at the end of a generated name ('JHS 1A' -> 'A'), or ''.
    Used only to read existing class names; never guesses beyond the exact pattern."""
    base = class_name_for(level, year, '')
    name = (name or '').strip()
    compact = base.replace(' ', '')
    for prefix in (base, compact):
        if prefix and name.upper().startswith(prefix.upper()):
            rest = name[len(prefix):].strip()
            if rest.isalpha() and len(rest) <= 10:
                return rest.upper()
            return ''
    return ''
