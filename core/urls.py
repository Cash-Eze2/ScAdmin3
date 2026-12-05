from django.urls import path
from django.contrib.auth import views as auth_views
from . import views

urlpatterns = [
    # Auth
    path('',         views.user_login,  name='login'),    # root page = login
    path('logout/',  views.user_logout, name='logout'),
    path('password/', auth_views.PasswordChangeView.as_view(
        template_name='record_form.html',
        success_url='/profile/',
        extra_context={'title': 'Change password', 'cancel_url': '/profile/'},
    ), name='password_change'),

    # Dashboards
    path('admin-dashboard/',   views.admin_dashboard,   name='admin_dashboard'),
    path('teacher-dashboard/', views.teacher_dashboard, name='teacher_dashboard'),
    path('student-dashboard/', views.student_dashboard, name='student_dashboard'),

    # Admin: add / edit / delete any record type
    # kind = students, teachers, classes, subjects, enrollments,
    #        fee-structures, payments, timetable, sessions
    path('manage/<slug:kind>/',                 views.record_list,   name='record_list'),
    path('manage/<slug:kind>/new/',             views.record_form,   name='record_create'),
    path('manage/<slug:kind>/<int:pk>/edit/',   views.record_form,   name='record_update'),
    path('manage/<slug:kind>/<int:pk>/delete/', views.record_delete, name='record_delete'),
    path('reports/',                            views.reports,       name='reports'),

    # Teaching
    path('subjects/',                            views.subjects_overview, name='subjects_overview'),
    path('subjects/<int:subject_id>/attendance/', views.mark_attendance,  name='mark_attendance'),
    path('subjects/<int:subject_id>/grades/',     views.enter_grades,     name='enter_grades'),
    path('my-students/',                         views.my_students,       name='my_students'),
    path('timetable/',                           views.timetable_week,    name='timetable_week'),

    # Student records
    path('my-grades/',              views.my_grades,     name='my_grades'),
    path('my-attendance/',          views.my_attendance, name='my_attendance'),
    path('my-fees/',                views.my_fees,       name='my_fees'),
    path('report-card/',            views.report_card,   name='report_card'),
    path('report-card/<int:pk>/',   views.report_card,   name='student_report_card'),
    path('receipts/<int:pk>/',      views.receipt,       name='receipt'),

    # Account
    path('profile/', views.profile, name='profile'),
]
