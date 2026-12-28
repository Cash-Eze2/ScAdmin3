from django.conf import settings
from django.urls import reverse

from .models import PLAN_FEATURES
from django.utils import timezone
from .models import CURRENCY_SYMBOLS, SchoolSettings, Message, IdentityVerification


def _nav(user):
    """Sidebar groups for each role: (group, [(label, url, icon, active-url-names)])."""
    r = reverse
    if user.role == 'platform':
        return [
            ('Platform', [
                ('Schools', r('platform_home'), 'grid', ['platform_home', 'platform_school']),
                ('Plans', r('platform_plans'), 'card', ['platform_plans', 'platform_plan_edit', 'platform_plan_new']),
                ('Audit log', r('platform_audit'), 'shield', ['platform_audit']),
                ('Backups', r('platform_backups'), 'lock', ['platform_backups']),
            ]),
        ]
    if user.role == 'admin':
        return [
            ('Overview', [('Dashboard', r('admin_dashboard'), 'home', ['admin_dashboard'])]),
            ('People', [
                ('Students', r('record_list', args=['students']), 'users', ['students']),
                ('Student records', r('student_directory'), 'clip', ['student_directory', 'student_profile']),
                ('Teachers', r('record_list', args=['teachers']), 'teacher', ['teachers']),
                ('Parents', r('record_list', args=['parents']), 'family', ['parents']),
                ('Accountants', r('record_list', args=['accountants']), 'wallet', ['accountants']),
            ]),
            ('Academics', [
                ('Classes', r('record_list', args=['classes']), 'grid', ['classes']),
                ('Subjects', r('record_list', args=['subjects']), 'book', ['subjects']),
                ('Enrollments', r('record_list', args=['enrollments']), 'clip', ['enrollments']),
                ('Promotion', r('promotion_list'), 'chart', ['promotion_list', 'promotion_detail', 'promotion_new']),
                ('Attendance', r('attendance_home'), 'check', ['attendance_home', 'class_register', 'mark_attendance']),
                ('Grades', r('subjects_overview'), 'chart', ['subjects_overview', 'enter_grades']),
                ('Results', r('results'), 'check', ['results', 'result_sheet']),
                ('Term reports', r('term_report'), 'clip', ['term_report']),
                ('Timetable', r('timetable_week'), 'calendar', ['timetable', 'timetable_week']),
            ]),
            ('Operations', [
                ('Fees', r('fees_overview'), 'wallet', ['fees_overview', 'fee-structures', 'payments', 'payment_void']),
                ('Waivers', r('waivers'), 'card', ['waivers', 'waiver_new']),
                ('Expenses', r('expenses'), 'clip', ['expenses', 'expense_new']),
                ('Salary scales', r('salary_scales'), 'card', ['salary_scales', 'salary_scale_new', 'salary_scale_edit']),
                ('Approvals', r('approvals'), 'check', ['approvals', 'approval_detail']),
                ('Reports', r('reports'), 'chart', ['reports']),
                ('Debtor aging', r('debtors'), 'clock', ['debtors']),
                ('Announcements', r('announcements'), 'megaphone', ['announcements', 'announcement_new']),
                ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
            ]),
            ('Settings', [
                ('School & plan', r('school_settings'), 'cog', ['school_settings']),
                ('Identity checks', r('identity_queue'), 'shield', ['identity_queue', 'identity_review']),
                ('Security & audit', r('security_settings'), 'lock', ['security_settings']),
                ('Audit trail', r('audit_trail'), 'shield', ['audit_trail']),
                ('Academic years', r('record_list', args=['sessions']), 'calendar', ['sessions']),
                ('Term dates', r('record_list', args=['terms']), 'calendar', ['terms']),
                ('Grading set-up', r('grading_setup'), 'chart', ['grading_setup', 'component_new', 'component_edit']),
                ('Leadership', r('record_list', args=['leaders']), 'users', ['leaders']),
                ('Staff permissions', r('staff_permissions'), 'lock', ['staff_permissions', 'user_permissions']),
            ]),
        ]
    if user.role in ('owner', 'head', 'coordinator'):
        return _leader_nav(user)
    if user.role == 'teacher':
        extra = []
        if user.can('dashboard.school'):
            extra = [('Leadership', [('School overview', r('leadership_dashboard'), 'chart', ['leadership_dashboard']),
                                     ('Promotion', r('promotion_list'), 'chart', ['promotion_list', 'promotion_detail'])]
                      + ([('Results', r('results'), 'check', ['results', 'result_sheet'])]
                         if user.can('results.approve') or user.can('results.publish') else []))]
        return extra + [
            ('Today', [('Dashboard', r('teacher_dashboard'), 'home', ['teacher_dashboard'])]),
            ('Teaching', [
                ('Attendance', r('attendance_home'), 'check', ['attendance_home', 'class_register', 'mark_attendance']),
                ('My classes', r('subjects_overview'), 'book', ['subjects_overview', 'enter_grades']),
                ('My students', r('my_students'), 'users', ['my_students']),
                ('Student records', r('student_directory'), 'clip', ['student_directory', 'student_profile']),
                ('Assignments', r('assignments'), 'clip', ['assignments', 'assignment_new', 'assignment_detail']),
                ('Timetable', r('timetable_week'), 'calendar', ['timetable_week']),
            ]),
            ('Communicate', [
                ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
                ('Announcements', r('announcements'), 'megaphone', ['announcements', 'announcement_new']),
            ]),
        ]
    if user.role == 'accountant':
        return [
            ('Overview', [('Dashboard', r('fees_overview'), 'home', ['fees_overview'])]),
            ('Fees', [
                ('Payments', r('record_list', args=['payments']), 'wallet', ['payments']),
                ('Fee structures', r('record_list', args=['fee-structures']), 'clip', ['fee-structures']),
                ('Waivers', r('waivers'), 'card', ['waivers', 'waiver_new']),
                ('Expenses', r('expenses'), 'clip', ['expenses', 'expense_new']),
                ('Salary scales', r('salary_scales'), 'card', ['salary_scales', 'salary_scale_new', 'salary_scale_edit']),
                ('My requests', r('approvals'), 'check', ['approvals', 'approval_detail']),
                ('Balances report', r('reports'), 'chart', ['reports']),
                ('Debtor aging', r('debtors'), 'clock', ['debtors']),
            ]),
            ('Communicate', [
                ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
                ('Announcements', r('announcements'), 'megaphone', ['announcements']),
            ]),
        ]
    if user.role == 'parent':
        return [
            ('My children', [
                ('Home', r('parent_dashboard'), 'home', ['parent_dashboard']),
                ('Grades', r('my_grades'), 'chart', ['my_grades', 'report_card']),
                ('Full history', r('my_history'), 'clip', ['my_history']),
                ('Attendance', r('my_attendance'), 'check', ['my_attendance']),
                ('Fees', r('my_fees'), 'wallet', ['my_fees', 'receipt']),
                ('Homework', r('homework'), 'clip', ['homework']),
            ]),
            ('Communicate', [
                ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
                ('Announcements', r('announcements'), 'megaphone', ['announcements']),
            ]),
        ]
    return [  # student
        ('Today', [('Dashboard', r('student_dashboard'), 'home', ['student_dashboard'])]),
        ('Learning', [
            ('Timetable', r('timetable_week'), 'calendar', ['timetable_week']),
            ('Homework', r('homework'), 'clip', ['homework', 'submit_assignment']),
            ('Results', r('my_grades'), 'chart', ['my_grades', 'report_card']),
            ('My history', r('my_history'), 'clip', ['my_history']),
            ('Attendance', r('my_attendance'), 'check', ['my_attendance']),
            ('Fees', r('my_fees'), 'wallet', ['my_fees', 'receipt']),
        ]),
        ('Communicate', [
            ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
            ('Announcements', r('announcements'), 'megaphone', ['announcements']),
        ]),
    ]


def _leader_nav(user):
    """Owner, headteacher and coordinator: links follow their permissions, not their title."""
    r = reverse
    can = user.can
    groups = [('Overview', [('Dashboard', r('leadership_dashboard'), 'home', ['leadership_dashboard'])])]
    academics = []
    if can('students.view_all') or can('students.view_section'):
        academics.append(('Students', r('student_directory'), 'users', ['student_directory', 'student_profile']))
    if can('promotion.manage') or can('promotion.approve'):
        academics.append(('Promotion', r('promotion_list'), 'chart', ['promotion_list', 'promotion_detail', 'promotion_new']))
    if can('results.approve') or can('results.publish'):
        academics.append(('Results', r('results'), 'check', ['results', 'result_sheet']))
    if can('reports.academic') or can('results.approve') or can('results.publish'):
        academics.append(('Term reports', r('term_report'), 'clip', ['term_report']))
    if can('grading.manage'):
        academics.append(('Grading set-up', r('grading_setup'), 'chart', ['grading_setup', 'component_new', 'component_edit']))
    if academics:
        groups.append(('Academics', academics))
    money = []
    if can('finance.approve'):
        money.append(('Approvals', r('approvals'), 'check', ['approvals', 'approval_detail']))
    if can('fees.view') or can('fees.manage'):
        money.append(('Fees', r('fees_overview'), 'wallet', ['fees_overview']))
        money.append(('Waivers', r('waivers'), 'card', ['waivers', 'waiver_new']))
    if can('reports.financial'):
        money.append(('Reports', r('reports'), 'chart', ['reports']))
        money.append(('Debtor aging', r('debtors'), 'clock', ['debtors']))
    if can('reports.financial') or can('expenses.request') or can('finance.approve'):
        money.append(('Expenses', r('expenses'), 'clip', ['expenses', 'expense_new']))
    if can('salary.manage') or can('finance.approve'):
        money.append(('Salary scales', r('salary_scales'), 'card', ['salary_scales', 'salary_scale_edit', 'salary_scale_new']))
    if money:
        groups.append(('Finance', money))
    people = []
    if can('staff.manage') or can('users.permissions'):
        people.append(('Staff permissions', r('staff_permissions'), 'lock', ['staff_permissions', 'user_permissions']))
    if can('leadership.appoint'):
        people.append(('Leadership', r('record_list', args=['leaders']), 'users', ['leaders']))
    if can('audit.view'):
        people.append(('Audit trail', r('audit_trail'), 'shield', ['audit_trail']))
    if people:
        groups.append(('Oversight', people))
    groups.append(('Communicate', [
        ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
        ('Announcements', r('announcements'), 'megaphone', ['announcements', 'announcement_new']),
    ]))
    return groups


# Sidebar links that only show when the school's plan includes the feature
GATED_LINKS = {'Assignments': 'homework', 'Homework': 'homework'}


def _gate(groups, school):
    if school is None:
        return groups
    out = []
    for group, links in groups:
        links = [l for l in links if l[0] not in GATED_LINKS or school.has_feature(GATED_LINKS[l[0]])]
        if links:
            out.append((group, links))
    return out


def _banner(user, school):
    """A line at the top of every page about the school's subscription."""
    if school is None:
        return None
    status = school.effective_status
    is_admin = user.role == 'admin'
    if status == 'read_only':
        return ('error', f"{school.name} is read-only: the subscription hasn't been paid. "
                         + ("Pay from School & plan to keep using ScAdmin." if is_admin else "Please tell the school office."))
    days = school.trial_days_left
    if is_admin and days is not None and days <= 7:
        when = 'today' if days <= 0 else f"in {days} day{'s' if days != 1 else ''}"
        return ('warning', f"Your free trial ends {when}. Choose a plan in School & plan to keep everything running.")
    return None


def _bottom_nav(user, groups):
    """Up to 4 shortcuts for the mobile tab bar, plus a 'More' button that opens the drawer."""
    items = [item for _, links in groups for item in links]
    wanted = {
        'admin': ['Dashboard', 'Students', 'Fees', 'Messages'],
        'owner': ['Dashboard', 'Approvals', 'Fees', 'Audit trail'],
        'head': ['Dashboard', 'Students', 'Promotion', 'Messages'],
        'coordinator': ['Dashboard', 'Students', 'Reports', 'Messages'],
        'teacher': ['Dashboard', 'Attendance', 'My classes', 'Messages'],
        'accountant': ['Dashboard', 'Payments', 'Balances report', 'Messages'],
        'parent': ['Home', 'Grades', 'Fees', 'Messages'],
        'student': ['Dashboard', 'Timetable', 'Homework', 'Results'],
        'platform': ['Schools', 'Plans', 'Audit log'],
    }.get(user.role, [])
    return [i for name in wanted for i in items if i[0] == name]


_ASSETS = ('css/style.css', 'js/app.js')
_asset_cache = {}


def asset_version():
    """A short fingerprint of the stylesheet and script, added to their links as ?v=...

    Every school has its own address, and browsers keep a separate copy of
    style.css for each one. Without this, a school address you had opened
    before an update could keep showing the old styles. When either file
    changes, the link changes, so every browser fetches the new file.
    """
    import hashlib
    import os
    from django.contrib.staticfiles import finders
    paths = [finders.find(name) for name in _ASSETS]
    key = tuple((p, os.path.getmtime(p)) if p and os.path.exists(p) else (p, None) for p in paths)
    if _asset_cache.get('key') != key:
        digest = hashlib.sha256()
        for p, _ in key:
            if p and os.path.exists(p):
                with open(p, 'rb') as fh:
                    digest.update(fh.read())
        _asset_cache.update(key=key, value=digest.hexdigest()[:10])
    return _asset_cache['value']


def app_context(request):
    user = getattr(request, 'user', None)
    tenant = getattr(request, 'school', None)
    school = SchoolSettings.load()
    ctx = {'school': school, 'tenant': tenant, 'currency_symbol': CURRENCY_SYMBOLS['GHS'],
           'platform_domain': settings.PLATFORM_DOMAIN, 'asset_version': asset_version(),
           # What the school's plan includes, for hiding links: {% if 'homework' in plan_features %}
           'plan_features': tenant.plan.features if tenant else [f for f, _, _ in PLAN_FEATURES]}
    if not (user and user.is_authenticated):
        return ctx
    groups = _gate(_nav(user), tenant)
    match = request.resolver_match
    current = ''
    if match:
        current = match.kwargs.get('kind') or match.url_name
    hour = timezone.localtime().hour
    ctx.update({
        'greeting': 'Good morning' if hour < 12 else 'Good afternoon' if hour < 17 else 'Good evening',
        'currency_symbol': CURRENCY_SYMBOLS.get(user.currency, ''),
        'nav_groups': groups,
        'bottom_nav': _bottom_nav(user, groups),
        'nav_current': current,
        'tenant_banner': _banner(user, tenant),
        'unread_count': Message.objects.filter(recipient=user, read_at__isnull=True).count(),
        'pending_reviews': IdentityVerification.objects.filter(status=IdentityVerification.REVIEW).count()
                           if user.role == 'admin' else 0,
    })
    return ctx
