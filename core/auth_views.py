"""Sign-in, 2-step sign-in and sign-out."""
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import redirect, render
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from .models import User
from . import security as sec


def login_page(request):
    """The sign-in page for this address: the school's, or the platform owner's."""
    return 'login' if getattr(request, 'school', None) is not None else 'platform_login'


def redirect_by_role(user):
    return redirect({
        'platform': 'platform_home',
        'admin': 'admin_dashboard',
        'teacher': 'teacher_dashboard',
        'accountant': 'fees_overview',
        'parent': 'parent_dashboard',
        'student': 'student_dashboard',
    }.get(user.role, 'login'))


@login_required
def home(request):
    """One link that always lands people on their own dashboard."""
    return redirect_by_role(request.user)


def find_user(identifier):
    """People can sign in with their username, email, admission number or staff ID."""
    identifier = (identifier or '').strip()
    if not identifier:
        return None
    return User.objects.filter(
        Q(username__iexact=identifier) | Q(email__iexact=identifier) |
        Q(student__admission_number__iexact=identifier) | Q(teacher__employee_id__iexact=identifier) |
        Q(accountant__employee_id__iexact=identifier)
    ).first()


def finish_login(request, user, remember=False):
    login(request, user, backend='core.backends.SchoolBackend')
    request.session.pop(sec.PENDING_KEY, None)
    sec.clear_failed_logins(user)
    sec.audit(request, 'Signed in', user.username)
    nxt = request.session.pop('login_next', '')
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        response = redirect(nxt)
    else:
        response = redirect_by_role(user)
    if remember and user.two_factor_enabled:
        sec.remember_device(response, user)
    return response


def user_login(request):
    # The main address's home page is the ScAdmin landing page, not a sign-in form.
    if getattr(request, 'school', None) is None and request.path == '/':
        from .platform_views import landing
        return landing(request)
    if request.user.is_authenticated:
        return redirect_by_role(request.user)

    identifier = ''
    nxt = request.GET.get('next') or request.POST.get('next') or ''
    if nxt:
        request.session['login_next'] = nxt
    if request.method == 'POST':
        identifier = request.POST.get('username', '')
        password = request.POST.get('password', '')
        user = find_user(identifier)

        if user and user.is_locked:
            minutes = max(1, int((user.locked_until - timezone.now()).total_seconds() // 60) + 1)
            messages.error(request, f"Too many failed attempts. This account is locked for {minutes} more minute(s).")
            sec.audit(request, 'Sign-in while locked', user.username, 'warning', actor=user)
        else:
            authed = authenticate(request, username=user.username, password=password) if user else None
            if authed is None:
                if user and user.is_active:
                    if sec.register_failed_login(request, user):
                        messages.error(request, "Too many failed attempts. The account is now locked for a while.")
                    else:
                        messages.error(request, 'That username or password is not right.')
                else:
                    messages.error(request, 'That username or password is not right.')
            elif authed.two_factor_enabled and not sec.is_trusted_device(request, authed):
                request.session[sec.PENDING_KEY] = authed.pk
                request.session['pre_2fa_remember'] = bool(request.POST.get('remember'))
                return redirect('two_factor_verify')
            else:
                return finish_login(request, authed)

    return render(request, 'auth/login.html', {'identifier': identifier, 'next': nxt,
                                               'platform_login': getattr(request, 'school', None) is None})


def two_factor_verify(request):
    user = User.objects.filter(pk=request.session.get(sec.PENDING_KEY)).first()
    if not user:
        return redirect(login_page(request))
    if user.is_locked:
        request.session.pop(sec.PENDING_KEY, None)
        messages.error(request, 'Too many failed attempts. This account is locked for a while.')
        return redirect(login_page(request))
    use_backup = request.GET.get('backup') == '1' or request.POST.get('mode') == 'backup'
    if request.method == 'POST':
        code = request.POST.get('code', '')
        ok = sec.use_backup_code(user, code) if use_backup else sec.verify_totp(user.totp_secret, code)
        if ok:
            if use_backup:
                sec.audit(request, 'Used a backup code', user.username, 'warning', actor=user)
            remember = request.session.pop('pre_2fa_remember', False) or bool(request.POST.get('remember'))
            return finish_login(request, user, remember=remember)
        if sec.register_failed_login(request, user):
            request.session.pop(sec.PENDING_KEY, None)
            messages.error(request, "Too many wrong codes. The account is now locked for a while.")
            return redirect(login_page(request))
        messages.error(request, "That code didn't work. Check the time on your phone and try again.")
    return render(request, 'auth/two_factor_verify.html', {'use_backup': use_backup, 'pending_user': user})


@login_required
def two_factor_setup(request):
    user = request.user
    secret = request.session.get('new_totp_secret') or sec.new_totp_secret()
    request.session['new_totp_secret'] = secret

    if request.method == 'POST':
        if sec.verify_totp(secret, request.POST.get('code')):
            user.totp_secret = secret
            user.two_factor_enabled = True
            user.save(update_fields=['totp_secret', 'two_factor_enabled'])
            request.session.pop('new_totp_secret', None)
            codes = sec.make_backup_codes(user)
            sec.audit(request, 'Turned on 2-step sign-in', user.username)
            return render(request, 'auth/backup_codes.html', {'codes': codes, 'first_time': True})
        messages.error(request, "That code didn't match. Scan the QR code again and enter the newest code.")

    return render(request, 'auth/two_factor_setup.html', {
        'qr_svg': sec.qr_svg(sec.totp_uri(user, secret)),
        'secret': ' '.join(secret[i:i + 4] for i in range(0, len(secret), 4)),
        'required': sec.two_factor_required(user),
    })


@login_required
@require_POST
def two_factor_disable(request):
    user = request.user
    if sec.two_factor_required(user):
        messages.error(request, "Your school requires 2-step sign-in for your role, so it can't be turned off.")
        return redirect('profile')
    if not user.check_password(request.POST.get('password', '')):
        messages.error(request, 'Enter your current password to turn off 2-step sign-in.')
        return redirect('profile')
    user.two_factor_enabled = False
    user.totp_secret = ''
    user.save(update_fields=['two_factor_enabled', 'totp_secret'])
    user.backup_codes.all().delete()
    sec.audit(request, 'Turned off 2-step sign-in', user.username, 'warning')
    messages.success(request, '2-step sign-in is off.')
    return redirect('profile')


@login_required
@require_POST
def backup_codes_regenerate(request):
    if not request.user.two_factor_enabled:
        return redirect('profile')
    codes = sec.make_backup_codes(request.user)
    sec.audit(request, 'Made new backup codes', request.user.username)
    return render(request, 'auth/backup_codes.html', {'codes': codes, 'first_time': False})


@require_POST
def user_logout(request):
    if request.user.is_authenticated:
        sec.audit(request, 'Signed out', request.user.username)
    logout(request)
    return redirect(login_page(request))
