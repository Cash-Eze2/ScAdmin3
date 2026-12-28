"""
Permission-based access inside a school.

A user's role (User.role) still decides which dashboard they land on, but what they may
see and do is decided by permissions:

    effective permissions = the preset for their role
                          + the presets of any extra responsibilities they hold
                            (e.g. a teacher who is also Head of Department)
                          + permissions the school granted them
                          - permissions the school withheld from them

So a school can rename a role ("Headmistress", "Principal") without touching security,
give a headteacher school-wide academic access without making them an administrator,
and let one person hold several responsibilities.

Platform owners hold no school permissions: they run the SaaS platform and never get
automatic access to a school's private records.
"""
from functools import wraps

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied

# code, label, group
PERMISSIONS = (
    ('school.settings',        'Change school settings and plan',                    'School'),
    ('staff.manage',           'Register and edit staff accounts',                   'School'),
    ('users.permissions',      'Assign responsibilities and permissions',            'School'),
    ('leadership.appoint',     'Appoint or remove school leadership',                'School'),
    ('dashboard.school',       'See school-wide dashboards',                         'School'),
    ('audit.view',             'See the audit trail (read-only)',                    'School'),

    ('academics.manage',       'Manage classes, subjects, academic years and terms', 'Academics'),
    ('students.manage',        'Admit students and manage enrolments',               'Academics'),
    ('students.lifecycle',     'Transfer, withdraw, graduate, suspend or archive students', 'Academics'),
    ('promotion.manage',       'Prepare promotion lists',                            'Academics'),
    ('promotion.approve',      'Approve promotion lists',                            'Academics'),
    ('reports.academic',       'See academic and attendance reports',                'Academics'),
    ('grading.manage',         'Set up grading scales and assessment weights',       'Academics'),
    ('results.approve',        'Approve or return submitted results',                'Academics'),
    ('results.publish',        'Publish approved results to students and parents',   'Academics'),

    ('students.view_all',      'See every student\'s academic history',              'Student records'),
    ('students.view_section',  'See academic history for assigned sections',         'Student records'),
    ('students.view_assigned', 'See academic history for students they teach',       'Student records'),
    ('students.comment',       'Write term comments',                                'Student records'),
    ('students.awards',        'Record awards and achievements',                     'Student records'),
    ('records.view_archived',  'Open archived student records',                      'Student records'),
    ('records.export',         'Export student transcripts',                         'Student records'),

    ('fees.manage',            'Record fees and payments',                           'Finance'),
    ('fees.view',              'See fee information',                                'Finance'),
    ('reports.financial',      'See financial reports',                              'Finance'),
    ('waivers.request',        'Propose fee waivers and scholarships',               'Finance'),
    ('expenses.request',       'Request expenses',                                   'Finance'),
    ('salary.manage',          'Propose salary-scale changes',                       'Finance'),
    ('finance.approve',        'Approve waivers, fee changes, expenses, salary scales and voided receipts', 'Finance'),
)
CODES = frozenset(code for code, _, _ in PERMISSIONS)
LABELS = {code: label for code, label, _ in PERMISSIONS}


def grouped():
    groups = {}
    for code, label, group in PERMISSIONS:
        groups.setdefault(group, []).append((code, label))
    return list(groups.items())


# Only the proprietor holds these once the school has one (see OWNER_ONLY below).
# Separation of duties: the people who run the school day to day and collect fees can't
# approve their own financial changes or change who leads the school.
OWNER_ONLY = frozenset({'leadership.appoint', 'finance.approve'})
# Only someone holding 'leadership.appoint' can give or take these from another person.
SENSITIVE = ('leadership.appoint', 'users.permissions', 'school.settings', 'finance.approve')

# What each role, or each extra responsibility, includes by default.
PRESETS = {
    # Runs the school day to day: everything inside the school except the owner-only
    # permissions. Until the school has a proprietor, the administrator also holds those,
    # so a school without an owner is never stuck (see _compute).
    'admin': CODES - OWNER_ONLY,
    # Oversees the school account: operational and financial information, leadership.
    'owner': frozenset({
        'dashboard.school', 'staff.manage', 'users.permissions', 'leadership.appoint',
        'students.view_all', 'records.view_archived', 'records.export',
        'promotion.approve', 'reports.academic', 'reports.financial', 'fees.view',
        'audit.view', 'finance.approve',
    }),
    # Headmaster / Headmistress / Principal: the academic leader. The same permissions
    # whatever the title. No school settings, subscriptions or fee changes.
    'head': frozenset({
        'dashboard.school', 'reports.academic', 'students.view_all', 'records.view_archived',
        'records.export', 'promotion.manage', 'promotion.approve', 'students.comment', 'students.awards',
        'grading.manage', 'results.approve', 'results.publish',
    }),
    # Academic coordinator / Head of department: their sections only.
    'coordinator': frozenset({'dashboard.school', 'reports.academic', 'students.view_section', 'students.comment',
                              'results.approve'}),
    'teacher': frozenset({'students.view_assigned', 'students.comment'}),
    'accountant': frozenset({'fees.manage', 'fees.view', 'reports.financial', 'waivers.request',
                             'expenses.request', 'salary.manage'}),
    'parent': frozenset(),
    'student': frozenset(),
    'platform': frozenset(),
}
# Extra responsibilities a staff member can hold on top of their own role.
RESPONSIBILITY_PRESETS = {
    'owner': PRESETS['owner'],
    'head': PRESETS['head'],
    'coordinator': PRESETS['coordinator'],
    'bursar': PRESETS['accountant'],
}
# Giving or taking these needs 'leadership.appoint' as well as 'users.permissions'.
LEADERSHIP_KINDS = ('owner', 'head')


def _compute(user):
    if not getattr(user, 'is_authenticated', False) or not user.is_active or user.school_id is None:
        return frozenset()
    perms = set(PRESETS.get(user.role, ()))
    from .models import PermissionGrant, StaffResponsibility
    if user.role == 'admin' and not school_has_owner(user.school_id):
        perms |= OWNER_ONLY
    for kind in StaffResponsibility.objects.filter(user=user, is_active=True).values_list('kind', flat=True):
        perms |= RESPONSIBILITY_PRESETS.get(kind, frozenset())
    for code, allow in PermissionGrant.objects.filter(user=user).values_list('code', 'allow'):
        if code not in CODES:
            continue
        if allow:
            perms.add(code)
        else:
            perms.discard(code)
    return frozenset(perms)


def owners(school_id=None):
    """Active proprietors: users with the owner role, or an active owner responsibility."""
    from django.db.models import Q
    from .models import User
    qs = User.objects.filter(is_active=True).filter(
        Q(role='owner') | Q(responsibilities__kind='owner', responsibilities__is_active=True))
    if school_id is not None:
        qs = qs.filter(school_id=school_id)
    return qs.distinct()


def school_has_owner(school_id=None):
    return owners(school_id).exists()


def is_owner(user):
    if not getattr(user, 'is_authenticated', False) or user.school_id is None:
        return False
    return owners(user.school_id).filter(pk=user.pk).exists()


def effective_permissions(user):
    """The user's permissions, worked out once per request (cached on the user object)."""
    cached = getattr(user, '_school_perms', None)
    if cached is None:
        cached = _compute(user)
        try:
            user._school_perms = cached
        except AttributeError:
            pass
    return cached


def forget(user):
    """Call after changing someone's permissions in the same request."""
    if hasattr(user, '_school_perms'):
        del user._school_perms


def has_perm(user, code):
    return code in effective_permissions(user)


def has_any(user, *codes):
    perms = effective_permissions(user)
    return any(c in perms for c in codes)


def permission_required(*codes):
    """Like @login_required, but the user also needs at least one of these permissions."""
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if not has_any(request.user, *codes):
                raise PermissionDenied
            return view(request, *args, **kwargs)
        return wrapper
    return decorator


def sections_for(user):
    """Sections (see core/structure.py) a coordinator looks after. Empty means none assigned."""
    from .models import Leader, StaffResponsibility
    sections = set()
    leader = Leader.objects.filter(user=user).first()
    if leader:
        sections.update(leader.sections or [])
    for s in StaffResponsibility.objects.filter(user=user, is_active=True).values_list('sections', flat=True):
        sections.update(s or [])
    return sections
