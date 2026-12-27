"""
Sign-in security for ScAdmin:
  * audit()                 – writes a line to the audit log
  * lockout helpers         – lock an account after too many failed sign-ins
  * 2-step sign-in (TOTP)   – authenticator-app codes, backup codes, "remember this device"
  * SecurityGateMiddleware  – idle timeout, forces 2-step setup and Ghana Card verification
"""
import secrets
from datetime import timedelta

import pyotp
import qrcode
import qrcode.image.svg
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core import signing
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from .models import AuditLog, BackupCode, SchoolSettings, User

TRUSTED_COOKIE = 'sc_trusted'
TRUSTED_DAYS = 30
PENDING_KEY = 'pre_2fa_user_id'


# ── Audit log ─────────────────────────────────────────────
def client_ip(request):
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR')
    return (forwarded.split(',')[0].strip() if forwarded else request.META.get('REMOTE_ADDR')) or None


def audit(request, action, detail='', level='info', actor=None, changes=None):
    """changes: before and after values, e.g. {'amount': (1800, 1500)}. Stored as text."""
    user = actor or (request.user if request and getattr(request, 'user', None) and request.user.is_authenticated else None)
    clean = {k: [None if v is None else str(v) for v in pair] for k, pair in (changes or {}).items()}
    AuditLog.objects.create(actor=user, action=action, detail=str(detail)[:255], level=level, changes=clean,
                            ip_address=client_ip(request) if request else None)


# ── Lockout ───────────────────────────────────────────────
def register_failed_login(request, user):
    cfg = SchoolSettings.load()
    user.failed_login_count += 1
    if user.failed_login_count >= cfg.lockout_threshold:
        user.locked_until = timezone.now() + timedelta(minutes=cfg.lockout_minutes)
        user.failed_login_count = 0
        user.save(update_fields=['failed_login_count', 'locked_until'])
        audit(request, 'Account locked', f'{cfg.lockout_threshold} failed sign-ins for {user.username}',
              'danger', actor=user)
        return True
    user.save(update_fields=['failed_login_count'])
    audit(request, 'Failed sign-in', user.username, 'warning', actor=user)
    return False


def clear_failed_logins(user):
    if user.failed_login_count or user.locked_until:
        user.failed_login_count = 0
        user.locked_until = None
        user.save(update_fields=['failed_login_count', 'locked_until'])


# ── 2-step sign-in ────────────────────────────────────────
def two_factor_required(user):
    if user.role == 'platform':
        return settings.PLATFORM_REQUIRE_2FA
    cfg = SchoolSettings.load()
    if user.role in User.STAFF_ROLES:
        return cfg.require_2fa_staff
    if user.role == 'parent':
        return cfg.require_2fa_parents
    return False


def new_totp_secret():
    return pyotp.random_base32()


def totp_uri(user, secret):
    issuer = SchoolSettings.load().school_name or 'ScAdmin'
    return pyotp.TOTP(secret).provisioning_uri(name=user.email or user.username, issuer_name=issuer)


def qr_svg(data):
    img = qrcode.make(data, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    return img.to_string(encoding='unicode')


def verify_totp(secret, code):
    code = (code or '').replace(' ', '').strip()
    return bool(secret and code.isdigit() and pyotp.TOTP(secret).verify(code, valid_window=1))


def make_backup_codes(user, count=8):
    """Replaces the user's backup codes and returns the new ones in plain text (shown once)."""
    BackupCode.objects.filter(user=user).delete()
    codes = [f"{secrets.token_hex(2)}-{secrets.token_hex(2)}" for _ in range(count)]
    BackupCode.objects.bulk_create([BackupCode(user=user, code_hash=make_password(c)) for c in codes])
    return codes


def use_backup_code(user, code):
    code = (code or '').strip().lower()
    for bc in BackupCode.objects.filter(user=user, used_at__isnull=True):
        if check_password(code, bc.code_hash):
            bc.used_at = timezone.now()
            bc.save(update_fields=['used_at'])
            return True
    return False


def _device_token(user):
    # Changing the 2-step secret (reset / disable) invalidates every remembered device.
    return signing.dumps({'u': user.pk, 's': user.totp_secret[-6:]}, salt='sc-trusted-device')


def remember_device(response, user):
    response.set_signed_cookie(TRUSTED_COOKIE, _device_token(user), salt='sc-trusted',
                               max_age=TRUSTED_DAYS * 86400, httponly=True, samesite='Lax')


def is_trusted_device(request, user):
    try:
        raw = request.get_signed_cookie(TRUSTED_COOKIE, salt='sc-trusted', max_age=TRUSTED_DAYS * 86400)
        data = signing.loads(raw, salt='sc-trusted-device', max_age=TRUSTED_DAYS * 86400)
    except (KeyError, signing.BadSignature):
        return False
    return data.get('u') == user.pk and data.get('s') == user.totp_secret[-6:]


# ── Fresh code for Django admin ───────────────────────────
CODE_CHECKED_KEY = '2fa_checked_at'


def mark_code_checked(request):
    """Remember that this session just entered a 2-step code (not a remembered device)."""
    request.session[CODE_CHECKED_KEY] = int(timezone.now().timestamp())


def admin_code_is_fresh(request):
    checked = request.session.get(CODE_CHECKED_KEY)
    max_age = settings.ADMIN_CODE_MAX_AGE_HOURS * 3600
    return bool(checked) and 0 <= timezone.now().timestamp() - checked <= max_age


# ── Ghana Card requirement ────────────────────────────────
def id_verification_required(user):
    if user.is_superuser:
        return False          # never lock the owner out of their own system
    return user.role in User.STAFF_ROLES and SchoolSettings.load().require_id_staff


# ── Middleware ────────────────────────────────────────────
OPEN_PATH_PREFIXES = ('/static/', '/media/', '/logout/', '/password-reset/', '/reset/')


class SecurityGateMiddleware:
    """Runs on every request for signed-in users:
       1. sets the idle timeout from School settings
       2. sends users who must use 2-step sign-in to the setup page
       3. sends staff without a verified Ghana Card to the verification page
    """
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated and not request.path.startswith(OPEN_PATH_PREFIXES):
            request.session.set_expiry(SchoolSettings.load().session_timeout_minutes * 60)
            target = None
            if two_factor_required(user) and not user.two_factor_enabled:
                target = reverse('two_factor_setup')
            elif id_verification_required(user) and not user.id_verified:
                target = reverse('verify_identity')
            if target and request.path != target and not request.path.startswith('/identity/file/'):
                return redirect(target)
        return self.get_response(request)
