from django.urls import reverse
from django.utils import timezone
from .models import CURRENCY_SYMBOLS, SchoolSettings, Message, IdentityVerification


def _nav(user):
    """Sidebar groups for each role: (group, [(label, url, icon, active-url-names)])."""
    r = reverse
    if user.role == 'admin':
        return [
            ('Overview', [('Dashboard', r('admin_dashboard'), 'home', ['admin_dashboard'])]),
            ('People', [
                ('Students', r('record_list', args=['students']), 'users', ['students']),
                ('Teachers', r('record_list', args=['teachers']), 'teacher', ['teachers']),
                ('Parents', r('record_list', args=['parents']), 'family', ['parents']),
                ('Accountants', r('record_list', args=['accountants']), 'wallet', ['accountants']),
            ]),
            ('Academics', [
                ('Classes', r('record_list', args=['classes']), 'grid', ['classes']),
                ('Subjects', r('record_list', args=['subjects']), 'book', ['subjects']),
                ('Enrollments', r('record_list', args=['enrollments']), 'clip', ['enrollments']),
                ('Attendance', r('attendance_home'), 'check', ['attendance_home', 'class_register', 'mark_attendance']),
                ('Grades', r('subjects_overview'), 'chart', ['subjects_overview', 'enter_grades']),
                ('Timetable', r('timetable_week'), 'calendar', ['timetable', 'timetable_week']),
            ]),
            ('Operations', [
                ('Fees', r('fees_overview'), 'wallet', ['fees_overview', 'fee-structures', 'payments']),
                ('Reports', r('reports'), 'chart', ['reports']),
                ('Announcements', r('announcements'), 'megaphone', ['announcements', 'announcement_new']),
                ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
            ]),
            ('Settings', [
                ('Identity checks', r('identity_queue'), 'shield', ['identity_queue', 'identity_review']),
                ('Security & audit', r('security_settings'), 'lock', ['security_settings']),
                ('Sessions', r('record_list', args=['sessions']), 'cog', ['sessions']),
            ]),
        ]
    if user.role == 'teacher':
        return [
            ('Today', [('Dashboard', r('teacher_dashboard'), 'home', ['teacher_dashboard'])]),
            ('Teaching', [
                ('Attendance', r('attendance_home'), 'check', ['attendance_home', 'class_register', 'mark_attendance']),
                ('My classes', r('subjects_overview'), 'book', ['subjects_overview', 'enter_grades']),
                ('My students', r('my_students'), 'users', ['my_students']),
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
                ('Balances report', r('reports'), 'chart', ['reports']),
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
            ('Attendance', r('my_attendance'), 'check', ['my_attendance']),
            ('Fees', r('my_fees'), 'wallet', ['my_fees', 'receipt']),
        ]),
        ('Communicate', [
            ('Messages', r('inbox'), 'mail', ['inbox', 'message_new', 'message_detail']),
            ('Announcements', r('announcements'), 'megaphone', ['announcements']),
        ]),
    ]


def _bottom_nav(user, groups):
    """Up to 4 shortcuts for the mobile tab bar, plus a 'More' button that opens the drawer."""
    items = [item for _, links in groups for item in links]
    wanted = {
        'admin': ['Dashboard', 'Students', 'Fees', 'Messages'],
        'teacher': ['Dashboard', 'Attendance', 'My classes', 'Messages'],
        'accountant': ['Dashboard', 'Payments', 'Balances report', 'Messages'],
        'parent': ['Home', 'Grades', 'Fees', 'Messages'],
        'student': ['Dashboard', 'Timetable', 'Homework', 'Results'],
    }.get(user.role, [])
    return [i for name in wanted for i in items if i[0] == name]


def app_context(request):
    user = getattr(request, 'user', None)
    school = SchoolSettings.load()
    ctx = {'school': school, 'currency_symbol': CURRENCY_SYMBOLS['GHS']}
    if not (user and user.is_authenticated):
        return ctx
    groups = _nav(user)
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
        'unread_count': Message.objects.filter(recipient=user, read_at__isnull=True).count(),
        'pending_reviews': IdentityVerification.objects.filter(status=IdentityVerification.REVIEW).count()
                           if user.role == 'admin' else 0,
    })
    return ctx
