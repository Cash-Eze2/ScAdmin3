"""School logos (checked uploads, preview, no cross-school mix-ups) and the Django admin code gate."""
import io
import os

import pyotp
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from .models import AuditLog, DailyAttendance, School, User
from .security import CODE_CHECKED_KEY
from .tenancy import unscoped, use_school
from .test_tenancy import TwoSchoolsBase
from .tests import PW, TMP_MEDIA

ADMIN = f'/{settings.ADMIN_URL}'


def picture(name='crest.png', fmt='PNG', size=(120, 120)):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', size, (30, 27, 75)).save(buf, fmt)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f'image/{fmt.lower()}')


class LogoUploadTests(TwoSchoolsBase):
    def save_logo(self, f, **extra):
        data = {'action': 'branding', 'name': 'Test School', 'brand_color': '#1E1B4B', 'phone': '', 'email': '',
                'school_motto': '', 'logo': f}
        data.update(extra)
        return self.client.post(reverse('school_settings'), data)

    def test_real_picture_is_saved_under_a_new_name_in_this_schools_folder(self):
        self.login('admin')
        self.save_logo(picture('my crest (final).png'))
        self.school.refresh_from_db()
        self.assertTrue(self.school.logo.name.startswith('schools/testschool/logo/logo-'))
        self.assertTrue(self.school.logo.name.endswith('.png'))
        self.assertTrue(os.path.exists(self.school.logo.path))

    def test_jpeg_and_webp_are_fine(self):
        self.login('admin')
        for name, fmt, end in (('c.jpg', 'JPEG', '.jpg'), ('c.webp', 'WEBP', '.webp')):
            self.save_logo(picture(name, fmt))
            self.school.refresh_from_db()
            self.assertTrue(self.school.logo.name.endswith(end), name)

    def test_bad_files_are_refused(self):
        self.login('admin')
        cases = [
            SimpleUploadedFile('logo.png', b'<script>alert(1)</script>', content_type='image/png'),  # not a picture
            picture('logo.gif', 'GIF'),                                     # wrong type
            picture('logo.png', 'GIF'),                                     # GIF pretending to be PNG
            picture('logo.svg'),                                            # wrong ending
            picture('tiny.png', size=(8, 8)),                               # too small
            SimpleUploadedFile('big.png', b'\x89PNG' + b'0' * (2 * 1024 * 1024 + 1), content_type='image/png'),
        ]
        for f in cases:
            r = self.save_logo(f)
            self.assertEqual(r.status_code, 200, f.name)                    # form shown again with the error
            self.school.refresh_from_db()
            self.assertFalse(self.school.logo, f.name)

    def test_replacing_deletes_the_old_file(self):
        self.login('admin')
        self.save_logo(picture())
        self.school.refresh_from_db()
        old = self.school.logo.path
        self.save_logo(picture('new.png'))
        self.school.refresh_from_db()
        self.assertNotEqual(self.school.logo.path, old)
        self.assertFalse(os.path.exists(old))
        self.assertTrue(AuditLog.objects.filter(action='Replaced school logo').exists())

    def test_remove_is_logged(self):
        self.login('admin')
        self.save_logo(picture())
        self.client.post(reverse('school_settings'), {'action': 'remove_logo'})
        self.school.refresh_from_db()
        self.assertFalse(self.school.logo)
        self.assertTrue(AuditLog.objects.filter(action='Removed school logo').exists())

    def test_only_admins_change_branding(self):
        for who in ('teach', 'bursar', 'stud', 'parent'):
            self.login(who)
            self.save_logo(picture())
            self.client.logout()
        self.school.refresh_from_db()
        self.assertFalse(self.school.logo)

    def test_settings_page_has_preview_and_checks(self):
        self.login('admin')
        r = self.client.get(reverse('school_settings'))
        self.assertContains(r, 'data-logo-preview')
        self.assertContains(r, 'accept="image/png,image/jpeg,image/webp"')
        self.assertNotContains(r, 'logo-clear')                             # removal only via the logged button

    def test_sign_in_page_shows_scadmin_and_only_this_schools_logo(self):
        self.login('admin')
        self.save_logo(picture())
        self.client.logout()
        self.school.refresh_from_db()
        r = self.client.get('/')
        self.assertContains(r, 'auth-wordmark')
        self.assertContains(r, 'Test School')
        self.assertContains(r, self.school.logo.url)
        self.assertNotContains(r, 'Bravo School')
        r = self.client.get('/', HTTP_HOST='bravo.localhost')
        self.assertContains(r, 'Bravo School')
        self.assertNotContains(r, 'Test School')
        self.assertNotContains(r, self.school.logo.url)
        self.assertContains(r, 'auth-school-logo initial')                  # Bravo has no logo: first letter


class AdminCodeGateTests(TwoSchoolsBase):
    def setUp(self):
        super().setUp()
        with use_school(None):
            self.owner = User.objects.create_superuser('owner', 'o@o.com', PW, is_staff=True,
                                                       totp_secret=pyotp.random_base32(), two_factor_enabled=True)

    def code(self):
        return pyotp.TOTP(self.owner.totp_secret).now()

    def remembered_device_login(self):
        """Signed in without typing a code this session, e.g. on a remembered device."""
        with use_school(None):
            self.client.force_login(self.owner, backend='core.backends.SchoolBackend')

    def get(self, path):
        return self.client.get(path, HTTP_HOST='localhost')

    def test_admin_asks_for_a_fresh_code(self):
        self.remembered_device_login()
        r = self.get(ADMIN)
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r['Location'].startswith(reverse('admin_confirm')))

    def test_wrong_code_does_not_open_admin_and_counts_as_a_failure(self):
        self.remembered_device_login()
        r = self.client.post(reverse('admin_confirm'), {'code': '000000', 'next': ADMIN}, HTTP_HOST='localhost')
        self.assertEqual(r.status_code, 200)
        self.assertNotIn(CODE_CHECKED_KEY, self.client.session)
        self.assertEqual(self.get(ADMIN).status_code, 302)

    def test_right_code_opens_admin(self):
        self.remembered_device_login()
        r = self.client.post(reverse('admin_confirm'), {'code': self.code(), 'next': ADMIN}, HTTP_HOST='localhost')
        self.assertRedirects(r, ADMIN, fetch_redirect_response=False)
        self.assertEqual(self.get(ADMIN).status_code, 200)
        with unscoped():
            self.assertTrue(AuditLog.objects.filter(action='Confirmed code for Django admin', actor=self.owner).exists())

    def test_code_at_sign_in_counts_and_expires(self):
        self.client.post(reverse('platform_login'), {'username': 'owner', 'password': PW}, HTTP_HOST='localhost')
        self.client.post(reverse('two_factor_verify'), {'code': self.code()}, HTTP_HOST='localhost')
        self.assertEqual(self.get(ADMIN).status_code, 200)
        s = self.client.session
        s[CODE_CHECKED_KEY] = int(timezone.now().timestamp()) - settings.ADMIN_CODE_MAX_AGE_HOURS * 3600 - 60
        s.save()
        self.assertEqual(self.get(ADMIN).status_code, 302)

    def test_outside_next_is_ignored(self):
        self.remembered_device_login()
        r = self.client.post(reverse('admin_confirm'), {'code': self.code(), 'next': 'https://evil.example/'},
                             HTTP_HOST='localhost')
        self.assertRedirects(r, ADMIN, fetch_redirect_response=False)

    def test_school_accounts_never_reach_admin_or_the_code_page(self):
        self.login('admin')                                    # a school's own admin
        self.assertEqual(self.client.get(ADMIN).status_code, 404)              # school address
        self.assertEqual(self.client.get(reverse('admin_confirm')).status_code, 404)
        self.assertNotEqual(self.get(ADMIN).status_code, 200)                  # main address

    def test_admin_login_address_goes_to_platform_sign_in(self):
        r = self.get(f'{ADMIN}login/')
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse('platform_login'), r['Location'])

    def test_attendance_is_read_only_in_admin(self):
        self.remembered_device_login()
        self.client.post(reverse('admin_confirm'), {'code': self.code(), 'next': ADMIN}, HTTP_HOST='localhost')
        with use_school(self.b):
            pk = self.b_daily.pk
        url = f'{ADMIN}core/dailyattendance/{pk}/change/'
        self.assertEqual(self.get(url).status_code, 200)                       # can look
        self.client.post(url, {'status': 'absent'}, HTTP_HOST='localhost')
        with use_school(self.b):
            self.assertEqual(DailyAttendance.objects.get(pk=pk).status, 'present')
        self.assertEqual(self.get(f'{ADMIN}core/dailyattendance/add/').status_code, 403)
