from django.urls import path
from django.contrib.auth import views as auth_views
from . import views, auth_views as sign_in, platform_views as platform, school_views, attendance_views
from . import academic_views as academic
from . import finance_views as finance
from . import result_views as resultpages

urlpatterns = [
    # ── Sign in / out ──
    # On a school's address the root page is its sign-in; on the main address it's the landing page.
    path('',                 sign_in.user_login,        name='login'),
    path('sign-in/<str:role>/', sign_in.role_login,    name='role_login'),
    path('login/verify/',    sign_in.two_factor_verify, name='two_factor_verify'),
    path('logout/',          sign_in.user_logout,       name='logout'),

    # ── Main address only: sign-up and the platform owner's console ──
    path('signup/',                  platform.signup,      name='signup'),
    path('signup/step/<int:step>/',  platform.signup,      name='signup_step'),
    path('signup/check-address/',    platform.check_slug,  name='signup_check_slug'),
    path('signup/done/',             platform.signup_done, name='signup_done'),
    path('find-school/',             platform.find_school, name='find_school'),
    path('platform/sign-in/',        sign_in.user_login,   name='platform_login'),
    path('platform/confirm-code/',   sign_in.admin_confirm, name='admin_confirm'),
    path('platform/',                platform.platform_home,      name='platform_home'),
    path('platform/schools/<int:pk>/', platform.platform_school,  name='platform_school'),
    path('platform/plans/',          platform.platform_plans,     name='platform_plans'),
    path('platform/plans/new/',      platform.platform_plan_edit, name='platform_plan_new'),
    path('platform/plans/<int:pk>/', platform.platform_plan_edit, name='platform_plan_edit'),
    path('platform/audit/',          platform.platform_audit,     name='platform_audit'),
    path('platform/backups/',        platform.platform_backups,   name='platform_backups'),

    # ── School admins: branding and plan ──
    path('settings/school/',         school_views.school_settings, name='school_settings'),

    # ── 2-step sign-in ──
    path('security/2fa/setup/',        sign_in.two_factor_setup,        name='two_factor_setup'),
    path('security/2fa/disable/',      sign_in.two_factor_disable,      name='two_factor_disable'),
    path('security/2fa/backup-codes/', sign_in.backup_codes_regenerate, name='backup_codes'),

    # ── Passwords ──
    path('password/', auth_views.PasswordChangeView.as_view(
        template_name='record_form.html', success_url='/profile/',
        extra_context={'title': 'Change password', 'subtitle': 'My profile', 'cancel_url': '/profile/'},
    ), name='password_change'),
    path('password-reset/', auth_views.PasswordResetView.as_view(
        template_name='auth/password_reset.html',
        email_template_name='auth/password_reset_email.txt',
        subject_template_name='auth/password_reset_subject.txt',
    ), name='password_reset'),
    path('password-reset/sent/', auth_views.PasswordResetDoneView.as_view(
        template_name='auth/password_reset_done.html'), name='password_reset_done'),
    path('reset/<uidb64>/<token>/', auth_views.PasswordResetConfirmView.as_view(
        template_name='auth/password_reset_confirm.html'), name='password_reset_confirm'),
    path('reset/done/', auth_views.PasswordResetCompleteView.as_view(
        template_name='auth/password_reset_complete.html'), name='password_reset_complete'),

    # ── Dashboards ──
    path('home/',              sign_in.home,            name='dashboard'),
    path('admin-dashboard/',   views.admin_dashboard,   name='admin_dashboard'),
    path('teacher-dashboard/', views.teacher_dashboard, name='teacher_dashboard'),
    path('student-dashboard/', views.student_dashboard, name='student_dashboard'),
    path('parent-dashboard/',  views.parent_dashboard,  name='parent_dashboard'),
    path('fees/',              views.fees_overview,     name='fees_overview'),

    # ── Add / edit / delete any record type ──
    # kind = students, teachers, parents, accountants, classes, subjects, enrollments,
    #        fee-structures, payments, timetable, sessions
    path('manage/<slug:kind>/',                 views.record_list,   name='record_list'),
    path('manage/<slug:kind>/new/',             views.record_form,   name='record_create'),
    path('manage/<slug:kind>/<int:pk>/edit/',   views.record_form,   name='record_update'),
    path('manage/<slug:kind>/<int:pk>/delete/', views.record_delete, name='record_delete'),
    path('reports/',                            views.reports,       name='reports'),

    # ── Teaching ──
    path('subjects/',                             views.subjects_overview, name='subjects_overview'),
    path('attendance/',                 views.attendance_home,   name='attendance_home'),
    path('attendance/history/',         attendance_views.attendance_history,     name='attendance_history'),
    path('attendance/corrections/',     attendance_views.attendance_corrections, name='attendance_corrections'),
    path('attendance/entry/<str:kind>/<int:pk>/', attendance_views.attendance_entry, name='attendance_entry'),
    path('classes/<int:class_id>/register/', views.class_register, name='class_register'),
    path('subjects/<int:subject_id>/attendance/', views.mark_attendance,   name='mark_attendance'),
    path('subjects/<int:subject_id>/grades/',     views.enter_grades,      name='enter_grades'),
    # ── Results: approval, grading set-up, term report ──
    path('results/',                         resultpages.results_list,     name='results'),
    path('results/<int:pk>/',                resultpages.result_sheet,     name='result_sheet'),
    path('results/term-report/',             resultpages.term_report,      name='term_report'),
    path('settings/grading/',                resultpages.grading_setup,    name='grading_setup'),
    path('settings/grading/assessments/new/', resultpages.component_form,  name='component_new'),
    path('settings/grading/assessments/<int:pk>/', resultpages.component_form, name='component_edit'),
    path('settings/grading/assessments/<int:pk>/remove/', resultpages.component_delete, name='component_delete'),
    path('my-students/',                          views.my_students,       name='my_students'),
    path('timetable/',                            views.timetable_week,    name='timetable_week'),
    path('assignments/',                          views.assignments,       name='assignments'),
    path('assignments/new/',                      views.assignment_new,    name='assignment_new'),
    path('assignments/<int:pk>/',                 views.assignment_detail, name='assignment_detail'),

    # ── Student & parent records ──
    path('homework/',                 views.homework,          name='homework'),
    path('homework/<int:pk>/submit/', views.submit_assignment, name='submit_assignment'),
    path('my-grades/',                views.my_grades,         name='my_grades'),
    path('my-attendance/',            views.my_attendance,     name='my_attendance'),
    path('my-fees/',                  views.my_fees,           name='my_fees'),
    path('report-card/',              views.report_card,       name='report_card'),
    path('report-card/<int:pk>/',     views.report_card,       name='student_report_card'),
    path('receipts/<int:pk>/',        views.receipt,           name='receipt'),

    # ── Leadership, student history, promotion, permissions ──
    path('leadership/',                      academic.leadership_dashboard, name='leadership_dashboard'),
    path('students/',                        academic.student_directory,    name='student_directory'),
    path('students/<int:pk>/',               academic.student_profile,      name='student_profile'),
    path('students/<int:pk>/status/',        academic.student_lifecycle,    name='student_lifecycle'),
    path('students/<int:pk>/comments/',      academic.term_report_edit,     name='term_report_edit'),
    path('students/<int:pk>/awards/new/',    academic.award_add,            name='award_add'),
    path('students/<int:pk>/transcript.csv', academic.student_transcript,   name='student_transcript'),
    path('history/',                         academic.my_history,           name='my_history'),
    path('promotion/',                       academic.promotion_list,       name='promotion_list'),
    path('promotion/new/',                   academic.promotion_new,        name='promotion_new'),
    path('promotion/<int:pk>/',              academic.promotion_detail,     name='promotion_detail'),
    path('staff/permissions/',               academic.staff_permissions,    name='staff_permissions'),
    path('staff/permissions/<int:pk>/',      academic.user_permissions,     name='user_permissions'),

    # ── Financial controls, approvals and audit trail ──
    path('audit/',                           finance.audit_trail,       name='audit_trail'),
    path('approvals/',                       finance.approvals_inbox,   name='approvals'),
    path('approvals/<int:pk>/',              finance.approval_detail,   name='approval_detail'),
    path('fees/payments/<int:pk>/void/',     finance.payment_void,      name='payment_void'),
    path('fees/waivers/',                    finance.waivers,           name='waivers'),
    path('fees/waivers/new/',                finance.waiver_new,        name='waiver_new'),
    path('fees/expenses/',                   finance.expenses,          name='expenses'),
    path('fees/expenses/new/',               finance.expense_new,       name='expense_new'),
    path('fees/salary-scales/',              finance.salary_scales,     name='salary_scales'),
    path('fees/salary-scales/new/',          finance.salary_scale_edit, name='salary_scale_new'),
    path('fees/salary-scales/<int:pk>/',     finance.salary_scale_edit, name='salary_scale_edit'),
    path('fees/debtors/',                    finance.debtors,           name='debtors'),

    # ── Communication ──
    path('announcements/',      views.announcements,    name='announcements'),
    path('announcements/new/',             views.announcement_new,    name='announcement_new'),
    path('announcements/<int:pk>/edit/',   views.announcement_edit,   name='announcement_edit'),
    path('announcements/<int:pk>/delete/', views.announcement_delete, name='announcement_delete'),
    path('messages/',                      views.inbox,               name='inbox'),
    path('messages/new/',                  views.message_new,         name='message_new'),
    path('messages/<int:pk>/',             views.message_detail,      name='message_detail'),
    path('messages/<int:pk>/edit/',        views.message_edit,        name='message_edit'),
    path('messages/<int:pk>/delete/',      views.message_delete,      name='message_delete'),

    # ── Ghana Card verification ──
    path('verify-identity/',                         views.verify_identity, name='verify_identity'),
    path('identity/',                                views.identity_queue,  name='identity_queue'),
    path('identity/<int:pk>/',                       views.identity_review, name='identity_review'),
    path('identity/file/<int:pk>/<slug:which>/',     views.identity_image,  name='identity_image'),

    # ── Protected files (checked against the school and the person asking) ──
    path('files/assignment/<int:pk>/',  views.assignment_file, name='assignment_file'),
    path('files/submission/<int:pk>/',  views.submission_file, name='submission_file'),

    # ── Security & account ──
    path('security/',                       views.security_settings, name='security_settings'),
    path('security/unlock/<int:pk>/',       views.unlock_user,       name='unlock_user'),
    path('security/reset-2fa/<int:pk>/',    views.reset_two_factor,  name='reset_two_factor'),
    path('profile/',                        views.profile,           name='profile'),
]
