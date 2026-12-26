"""Role-based sign-in on a school's own address.

Picking an account type only chooses which sign-in form people see. These tests check that
Django still decides who someone is (password, active account, their school) and that the
role saved on the account, never the one picked, decides where they land and what they open.
"""
import re

from django.contrib.auth.tokens import default_token_generator
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from .auth_views import SIGN_IN_ROLES
from .models import AuditLog, Plan, School, Teacher, User
from .tenancy import use_school
from .tests import PW, TMP_MEDIA, SchoolTestCase

PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f'
       b'\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')

# username in SchoolTestCase -> (account type, dashboard)
ACCOUNTS = {
    'admin':  ('admin', '/admin-dashboard/'),
    'teach':  ('teacher', '/teacher-dashboard/'),
    'bursar': ('accountant', '/fees/'),
    'parent': ('parent', '/parent-dashboard/'),
    'stud':   ('student', '/student-dashboard/'),
}


def form(role):
    return f'/sign-in/{role}/'


@override_settings(MEDIA_ROOT=TMP_MEDIA)
class RoleLoginBase(SchoolTestCase):
    def setUp(self):
        super().setUp()
        self.b = School.objects.create(name='Bravo School', slug='bravo', plan=Plan.objects.get(code='premium'),
                                       status='active', brand_color='#0B6E4F',
                                       logo=SimpleUploadedFile('crest.png', PNG))
        with use_school(self.b):
            self.b_admin = User.objects.create_superuser('bravoadmin', 'head@bravo.edu', 'bravo-pass-1')
            self.b_teacher = User.objects.create_user('bteach', 'bteach@bravo.edu', PW, role='teacher')

    def sign_in(self, role, username, password=PW, host=None, **extra):
        data = {'username': username, 'password': password, **extra}
        if host:
            return self.client.post(form(role), data, HTTP_HOST=host)
        return self.client.post(form(role), data)

    def signed_in_as(self):
        return self.client.session.get('_auth_user_id')


class RolePickerTests(RoleLoginBase):
    def test_school_address_opens_on_the_five_account_types(self):
        r = self.client.get('/')
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, 'auth/role_select.html')
        for code, info in SIGN_IN_ROLES.items():
            self.assertContains(r, f'name="role" value="{code}"')         # a choice, not a link
            self.assertContains(r, info['label'])
        self.assertContains(r, 'data-role-continue')                       # step 1 ends with Continue
        self.assertNotContains(r, 'type="password"')                       # no form until a type is chosen
        self.assertContains(r, 'Test School')
        self.assertContains(r, 'ScAdmin')

    def test_continue_opens_the_chosen_form(self):
        for code in SIGN_IN_ROLES:
            self.assertRedirects(self.client.get('/', {'role': code}), form(code), fetch_redirect_response=False)

    def test_continue_without_a_choice_stays_on_the_picker(self):
        for bad in ('', 'platform', 'superuser'):
            r = self.client.get('/', {'role': bad})
            self.assertEqual(r.status_code, 200, bad)
            self.assertTemplateUsed(r, 'auth/role_select.html')
            self.assertContains(r, 'Choose your account type')

    def test_each_role_has_its_own_form_with_the_usual_parts(self):
        for code, info in SIGN_IN_ROLES.items():
            r = self.client.get(form(code))
            self.assertEqual(r.status_code, 200, code)
            self.assertContains(r, info['label'])
            self.assertContains(r, 'type="password"')
            self.assertContains(r, 'data-toggle-password="password"')      # show / hide password
            self.assertContains(r, reverse('password_reset'))              # forgot password
            self.assertContains(r, f'href="/?was={code}"')                 # back to account types
            self.assertContains(r, 'Step 2 of 2')

    def test_unknown_role_and_main_address_are_404(self):
        self.assertEqual(self.client.get('/sign-in/platform/').status_code, 404)
        self.assertEqual(self.client.get('/sign-in/superuser/').status_code, 404)
        self.assertEqual(self.client.get('/sign-in/admin/', HTTP_HOST='localhost').status_code, 404)

    def test_platform_owner_sign_in_is_unchanged(self):
        r = self.client.get(reverse('platform_login'), HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, 'auth/login.html')

    def test_next_is_kept_through_the_picker(self):
        r = self.client.get('/profile/')
        self.assertRedirects(r, '/?next=/profile/', fetch_redirect_response=False)
        r = self.client.get('/?next=/profile/')
        self.assertContains(r, 'name="next" value="/profile/"')
        r = self.client.get('/', {'role': 'student', 'next': '/profile/'})
        self.assertRedirects(r, '/sign-in/student/?next=%2Fprofile%2F', fetch_redirect_response=False)
        r = self.client.post('/sign-in/student/?next=/profile/', {'username': 'stud', 'password': PW})
        self.assertRedirects(r, '/profile/', fetch_redirect_response=False)

    def test_outside_next_links_are_dropped(self):
        r = self.client.get('/?next=https://evil.example/')
        self.assertNotContains(r, 'evil.example')
        r = self.client.get('/', {'role': 'student', 'next': 'https://evil.example/'})
        self.assertRedirects(r, form('student'), fetch_redirect_response=False)

    def test_signed_in_people_go_straight_to_their_dashboard(self):
        self.login('teach')
        self.assertRedirects(self.client.get('/'), '/teacher-dashboard/', fetch_redirect_response=False)
        self.assertRedirects(self.client.get(form('admin')), '/teacher-dashboard/', fetch_redirect_response=False)


class RoleCheckTests(RoleLoginBase):
    def test_right_role_and_password_lands_on_own_dashboard(self):
        for username, (role, home) in ACCOUNTS.items():
            self.client.logout()
            r = self.sign_in(role, username)
            self.assertRedirects(r, home, fetch_redirect_response=False)
            self.assertEqual(self.client.get(home).status_code, 200, username)

    def test_admission_number_and_staff_id_still_work(self):
        self.assertRedirects(self.sign_in('student', 'A001'), '/student-dashboard/', fetch_redirect_response=False)
        self.client.logout()
        self.assertRedirects(self.sign_in('teacher', 'T1'), '/teacher-dashboard/', fetch_redirect_response=False)
        self.client.logout()
        self.assertRedirects(self.sign_in('accountant', 'A1'), '/fees/', fetch_redirect_response=False)

    def test_right_role_wrong_password_fails_and_counts(self):
        for username, (role, _) in ACCOUNTS.items():
            r = self.sign_in(role, username, 'wrong-password')
            self.assertEqual(r.status_code, 200)
            self.assertIsNone(self.signed_in_as(), username)
            self.assertContains(r, 'That username or password is not right.')
            self.assertEqual(User.objects.get(username=username).failed_login_count, 1, username)

    def test_wrong_role_is_refused_for_every_pair(self):
        for username, (actual, _) in ACCOUNTS.items():
            for picked in SIGN_IN_ROLES:
                if picked == actual:
                    continue
                r = self.sign_in(picked, username)
                self.assertEqual(r.status_code, 200, (username, picked))
                self.assertIsNone(self.signed_in_as(), (username, picked))
                self.assertContains(r, f"This isn&#x27;t a {SIGN_IN_ROLES[picked]['label']} account")
            u = User.objects.get(username=username)
            self.assertEqual(u.role, actual)                 # picking a role never changes it
        self.assertEqual(AuditLog.objects.filter(action='Sign-in with the wrong account type').count(),
                         len(ACCOUNTS) * (len(SIGN_IN_ROLES) - 1))

    def test_wrong_role_with_a_wrong_password_looks_like_any_wrong_password(self):
        r = self.sign_in('admin', 'stud', 'wrong-password')
        self.assertContains(r, 'That username or password is not right.')
        self.assertNotContains(r, "isn&#x27;t a")

    def test_extra_form_fields_cannot_pick_the_role(self):
        r = self.client.post(form('student'), {'username': 'admin', 'password': PW, 'role': 'admin'})
        self.assertIsNone(self.signed_in_as())
        self.assertContains(r, "This isn&#x27;t a Student account")

    def test_inactive_accounts_cannot_sign_in(self):
        User.objects.filter(username='teach').update(is_active=False)
        r = self.sign_in('teacher', 'teach')
        self.assertIsNone(self.signed_in_as())
        self.assertContains(r, 'That username or password is not right.')

    def test_locked_accounts_stay_locked_whatever_the_role(self):
        for _ in range(5):
            self.sign_in('student', 'stud', 'wrong-password')
        r = self.sign_in('student', 'stud')
        self.assertIsNone(self.signed_in_as())
        self.assertContains(r, 'locked')

    def test_same_email_on_two_accounts_uses_the_picked_role(self):
        User.objects.filter(username='teach').update(email='kofi@mail.com')
        User.objects.filter(username='parent').update(email='kofi@mail.com')
        self.assertRedirects(self.sign_in('parent', 'kofi@mail.com'), '/parent-dashboard/',
                             fetch_redirect_response=False)
        self.client.logout()
        self.assertRedirects(self.sign_in('teacher', 'kofi@mail.com'), '/teacher-dashboard/',
                             fetch_redirect_response=False)

    def test_two_step_sign_in_only_starts_for_the_right_role(self):
        import pyotp
        u = self.teacher.user
        u.totp_secret, u.two_factor_enabled = pyotp.random_base32(), True
        u.save()
        self.sign_in('admin', 'teach')
        self.assertNotIn('pre_2fa_user_id', self.client.session)
        self.assertNotIn('_auth_user_id', self.client.session)
        r = self.sign_in('teacher', 'teach')
        self.assertRedirects(r, reverse('two_factor_verify'), fetch_redirect_response=False)
        self.assertIsNone(self.signed_in_as())


class SchoolBoundaryTests(RoleLoginBase):
    def test_other_schools_accounts_cannot_sign_in_here(self):
        r = self.sign_in('admin', 'bravoadmin', 'bravo-pass-1')
        self.assertIsNone(self.signed_in_as())
        self.assertContains(r, 'That username or password is not right.')
        self.assertIsNone(self.signed_in_as())
        self.sign_in('teacher', 'bteach@bravo.edu')
        self.assertIsNone(self.signed_in_as())

    def test_this_schools_accounts_cannot_sign_in_elsewhere(self):
        self.sign_in('teacher', 'teach', host='bravo.localhost')
        self.assertIsNone(self.signed_in_as())
        r = self.sign_in('admin', 'bravoadmin', 'bravo-pass-1', host='bravo.localhost')
        self.assertEqual(self.signed_in_as(), str(self.b_admin.pk))
        self.assertRedirects(r, '/admin-dashboard/', fetch_redirect_response=False)

    def test_a_sign_in_does_not_carry_over_to_another_school(self):
        self.sign_in('admin', 'admin')
        self.assertEqual(self.signed_in_as(), str(self.admin.pk))
        r = self.client.get('/admin-dashboard/', HTTP_HOST='bravo.localhost')
        self.assertRedirects(r, '/?next=/admin-dashboard/', fetch_redirect_response=False)
        self.assertFalse(r.wsgi_request.user.is_authenticated)   # nobody is signed in on Bravo
        r = self.client.get('/', HTTP_HOST='bravo.localhost')
        self.assertTemplateUsed(r, 'auth/role_select.html')

    def test_branding_follows_the_address(self):
        r = self.client.get('/', HTTP_HOST='bravo.localhost')
        self.assertContains(r, 'Bravo School')
        self.assertContains(r, '--ink: #0B6E4F')
        self.assertContains(r, self.b.logo.url)
        r = self.client.get('/')
        self.assertContains(r, 'Test School')
        self.assertNotContains(r, 'Bravo School')
        self.assertNotContains(r, '#0B6E4F')
        r = self.client.get(form('parent'), HTTP_HOST='bravo.localhost')
        self.assertContains(r, 'Sign in to Bravo School as a parent')


class DashboardAccessTests(RoleLoginBase):
    DASHBOARDS = {'admin': '/admin-dashboard/', 'teacher': '/teacher-dashboard/', 'accountant': '/fees/',
                  'parent': '/parent-dashboard/', 'student': '/student-dashboard/'}

    def test_signed_out_visitors_are_sent_to_sign_in(self):
        for url in self.DASHBOARDS.values():
            r = self.client.get(url)
            self.assertRedirects(r, f'/?next={url}', fetch_redirect_response=False)

    def test_each_role_opens_only_its_own_dashboard(self):
        for username, (role, own) in ACCOUNTS.items():
            self.client.logout()
            self.sign_in(role, username)
            for other_role, url in self.DASHBOARDS.items():
                allowed = url == own or (role == 'admin' and url == '/fees/')   # admins see fees too
                self.assertEqual(self.client.get(url).status_code, 200 if allowed else 403,
                                 (username, url))


class PasswordResetTests(RoleLoginBase):
    def reset(self, email, host=None):
        kwargs = {'HTTP_HOST': host} if host else {}
        return self.client.post(reverse('password_reset'), {'email': email}, **kwargs)

    def test_known_and_unknown_emails_get_the_same_answer(self):
        known = self.reset('a@a.com')
        unknown = self.reset('nobody@nowhere.com')
        self.assertRedirects(known, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertRedirects(unknown, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('http://testschool.localhost/reset/', mail.outbox[0].body)

    def test_other_schools_emails_get_nothing_here(self):
        r = self.reset('head@bravo.edu')
        self.assertRedirects(r, reverse('password_reset_done'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 0)
        self.reset('head@bravo.edu', host='bravo.localhost')
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('http://bravo.localhost/reset/', mail.outbox[0].body)

    def test_a_reset_link_only_works_on_its_own_school(self):
        uid = urlsafe_base64_encode(force_bytes(self.b_admin.pk))
        token = default_token_generator.make_token(self.b_admin)
        url = reverse('password_reset_confirm', args=[uid, token])
        r = self.client.get(url, follow=True)                       # opened on Test School
        self.assertFalse(r.context['validlink'])
        r = self.client.get(url, HTTP_HOST='bravo.localhost', follow=True)
        self.assertTrue(r.context['validlink'])

    def test_full_reset_then_sign_in_with_the_right_role(self):
        self.reset('a@a.com')
        link = re.search(r'http://testschool\.localhost(/reset/\S+)', mail.outbox[0].body).group(1)
        r = self.client.get(link, follow=True)
        self.assertTrue(r.context['validlink'])
        self.client.post(r.redirect_chain[-1][0], {'new_password1': 'Fresh-Kente-77', 'new_password2': 'Fresh-Kente-77'})
        self.assertIsNone(self.signed_in_as())
        self.sign_in('teacher', 'admin', 'Fresh-Kente-77')
        self.assertIsNone(self.signed_in_as())                      # still the wrong role
        self.assertRedirects(self.sign_in('admin', 'admin', 'Fresh-Kente-77'), '/admin-dashboard/',
                             fetch_redirect_response=False)


class SessionTests(RoleLoginBase):
    def test_signing_in_gives_a_new_session(self):
        self.client.get('/')
        s = self.client.session
        s['probe'] = 1
        s.save()
        before = self.client.session.session_key
        self.sign_in('parent', 'parent')
        self.assertNotEqual(self.client.session.session_key, before)   # no session fixation

    def test_sign_out_ends_the_session_and_returns_to_the_picker(self):
        self.sign_in('student', 'stud')
        self.assertEqual(self.client.get(reverse('logout')).status_code, 405)   # only by POST
        r = self.client.post(reverse('logout'))
        self.assertRedirects(r, '/', fetch_redirect_response=False)
        self.assertIsNone(self.signed_in_as())
        self.assertEqual(self.client.get('/student-dashboard/').status_code, 302)

    def test_idle_timeout_applies_after_sign_in(self):
        from .models import SchoolSettings
        self.sign_in('teacher', 'teach')
        self.client.get('/teacher-dashboard/')
        self.assertEqual(self.client.session.get_expiry_age(), SchoolSettings.load().session_timeout_minutes * 60)


class FreshStylesOnEverySchoolAddressTests(RoleLoginBase):
    """Each school address keeps its own browser copy of style.css. The links carry a
    fingerprint of the files, so a school opened before an update still gets the new styles."""

    def setUp(self):
        super().setUp()
        from .platform_views import create_school
        create_school({'school': {'name': 'Ridoana School Complex', 'slug': 'ridoana-school-complex', 'levels': ['jhs']},
                       'plan': {'plan': Plan.objects.first().pk, 'billing_cycle': 'term'}},
                      {'username': 'ridadmin', 'email': 'r@ridoana.edu', 'first_name': 'R', 'last_name': 'A',
                       'password1': 'ridoana-pass-1'})

    def picker(self, slug):
        res = self.client.get('/', HTTP_HOST=f'{slug}.localhost')
        self.assertEqual(res.status_code, 200)
        return res.content.decode()

    def test_signed_up_school_gets_the_same_picker(self):
        html = self.picker('ridoana-school-complex')
        self.assertIn('Ridoana School Complex', html)
        self.assertEqual(html.count('class="role-opt"'), len(SIGN_IN_ROLES))
        self.assertIn('role-continue', html)

    def test_style_and_script_links_carry_one_fingerprint(self):
        from .context_processors import asset_version
        v = asset_version()
        self.assertRegex(v, r'^[0-9a-f]{10}$')
        for slug in ('ridoana-school-complex', 'bravo'):
            html = self.picker(slug)
            self.assertRegex(html, rf'css/style\.css\?v={v}"')
            self.assertRegex(html, rf'js/app\.js\?v={v}"')

    def test_fingerprint_changes_when_the_styles_change(self):
        import os
        import tempfile
        from unittest import mock
        from . import context_processors as cp
        with tempfile.TemporaryDirectory() as d:
            css, js = os.path.join(d, 'style.css'), os.path.join(d, 'app.js')
            for p, body in ((css, 'a{}'), (js, '1')):
                with open(p, 'w') as fh:
                    fh.write(body)
            found = {'css/style.css': css, 'js/app.js': js}
            with mock.patch('django.contrib.staticfiles.finders.find', side_effect=found.get):
                cp._asset_cache.clear()
                before = cp.asset_version()
                with open(css, 'w') as fh:
                    fh.write('a{color:red}')
                os.utime(css, (1, 1))
                self.assertNotEqual(cp.asset_version(), before)
        cp._asset_cache.clear()
