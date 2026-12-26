"""Sign-in, 2-step sign-in and sign-out."""
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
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
        'owner': 'leadership_dashboard',
        'head': 'leadership_dashboard',
        'coordinator': 'leadership_dashboard',
        'teacher': 'teacher_dashboard',
        'accountant': 'fees_overview',
        'parent': 'parent_dashboard',
        'student': 'student_dashboard',
    }.get(user.role, 'login'))


@login_required
def home(request):
    """One link that always lands people on their own dashboard."""
    return redirect_by_role(request.user)


# The account types people pick from on a school's sign-in page. Picking one only changes
# the sign-in page they see: Django still checks the password, and the role saved on the
# account (User.role) is what decides what they can open.
SIGN_IN_ROLES = {
    'student':    {'label': 'Student', 'icon': 'book',
                   'blurb': 'Timetable, homework, results and fees',
                   'field': 'Admission number or username', 'example': 'e.g. SCA-0142'},
    'teacher':    {'label': 'Teacher', 'icon': 'teacher',
                   'blurb': 'Registers, grades and homework',
                   'field': 'Staff ID, username or email', 'example': 'e.g. kofi.mensah'},
    'admin':      {'label': 'School Administrator', 'icon': 'shield',
                   'blurb': 'People, classes, fees and settings',
                   'field': 'Username or email', 'example': 'e.g. headteacher'},
    'leader':     {'label': 'School leadership', 'icon': 'users',
                   'blurb': 'Owner, headteacher or academic coordinator',
                   'field': 'Staff ID, username or email', 'example': 'e.g. headmistress',
                   'roles': ('owner', 'head', 'coordinator')},
    'accountant': {'label': 'Accountant', 'icon': 'wallet',
                   'blurb': 'Fee payments, receipts and balances',
                   'field': 'Staff ID, username or email', 'example': 'e.g. bursar'},
    'parent':     {'label': 'Parent', 'icon': 'family',
                   'blurb': "Your child's attendance, results and fees",
                   'field': 'Username or email', 'example': 'e.g. adjoa.owusu'},
}


def role_codes(sign_in_role):
    """The account roles one sign-in choice covers ('leader' covers owner, head, coordinator)."""
    info = SIGN_IN_ROLES.get(sign_in_role) or {}
    return info.get('roles', (sign_in_role,))


def find_user(identifier, role=None):
    """People can sign in with their username, email, admission number or staff ID.
    Only this school's accounts can be found (User.objects is limited to the school the
    address belongs to). When the same email is on two accounts, e.g. a teacher who is
    also a parent, the one matching the account type they picked is used."""
    identifier = (identifier or '').strip()
    if not identifier:
        return None
    matches = User.objects.filter(
        Q(username__iexact=identifier) | Q(email__iexact=identifier) |
        Q(student__admission_number__iexact=identifier) | Q(teacher__employee_id__iexact=identifier) |
        Q(accountant__employee_id__iexact=identifier) | Q(leader__employee_id__iexact=identifier)
    ).order_by('pk')
    if role:
        roles = role_codes(role)
        return matches.filter(role__in=roles).first() or matches.first()
    return matches.first()


def finish_login(request, user, remember=False, code_checked=False):
    login(request, user, backend='core.backends.SchoolBackend')
    if code_checked:
        sec.mark_code_checked(request)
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
    """The main address: the ScAdmin landing page at /, the platform owner's sign-in at
    /platform/sign-in/. A school's address: the "Who's signing in?" page at /."""
    school = getattr(request, 'school', None)
    if school is None and request.path == '/':
        from .platform_views import landing
        return landing(request)
    if request.user.is_authenticated:
        return redirect_by_role(request.user)
    if school is None:
        return _sign_in(request, role=None)
    nxt = request.GET.get('next') or ''
    nxt = nxt if _safe_next(request, nxt) else ''
    picked = request.GET.get('role')
    if picked is not None:
        # Step 1 → step 2: "Continue" sends the chosen account type here.
        if picked in SIGN_IN_ROLES:
            url = reverse('role_login', args=[picked])
            return redirect(f"{url}?{urlencode({'next': nxt})}" if nxt else url)
        messages.error(request, 'Choose your account type to continue.')
    return render(request, 'auth/role_select.html', {
        'roles': [dict(info, code=code) for code, info in SIGN_IN_ROLES.items()],
        'next': nxt, 'picked': request.GET.get('was', ''),
    })


def role_login(request, role):
    """A school's sign-in form for one account type: /sign-in/teacher/ and so on."""
    if getattr(request, 'school', None) is None or role not in SIGN_IN_ROLES:
        raise Http404
    if request.user.is_authenticated:
        return redirect_by_role(request.user)
    return _sign_in(request, role)


def _safe_next(request, nxt):
    return bool(nxt) and url_has_allowed_host_and_scheme(
        nxt, allowed_hosts={request.get_host()}, require_https=request.is_secure())


def _sign_in(request, role):
    identifier = ''
    nxt = request.GET.get('next') or request.POST.get('next') or ''
    if nxt:
        request.session['login_next'] = nxt
    if request.method == 'POST':
        identifier = request.POST.get('username', '')
        password = request.POST.get('password', '')
        user = find_user(identifier, role)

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
            elif role and authed.role not in role_codes(role):
                # Right password, wrong account type. Nothing is signed in and the account type
                # they picked is never given to them; they go back and pick their own.
                sec.audit(request, 'Sign-in with the wrong account type',
                          f'{authed.username} ({authed.role}) picked {role}', 'warning', actor=authed)
                messages.error(request, f"This isn't a {SIGN_IN_ROLES[role]['label']} account. "
                                        "Go back and choose the account type you use at this school.")
            elif authed.two_factor_enabled and not sec.is_trusted_device(request, authed):
                request.session[sec.PENDING_KEY] = authed.pk
                request.session['pre_2fa_remember'] = bool(request.POST.get('remember'))
                return redirect('two_factor_verify')
            else:
                return finish_login(request, authed)

    return render(request, 'auth/login.html', {
        'identifier': identifier, 'next': nxt, 'role': role,
        'role_info': SIGN_IN_ROLES.get(role) if role else None,
        'platform_login': getattr(request, 'school', None) is None,
    })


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
            return finish_login(request, user, remember=remember, code_checked=True)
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
            sec.mark_code_checked(request)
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


@login_required
def admin_confirm(request):
    """Ask the platform owner for a fresh 2-step code before Django admin opens, even when
    this device is remembered. School accounts never see this page."""
    user = request.user
    if getattr(request, 'school', None) is not None or not user.is_platform_owner:
        raise Http404
    if not user.two_factor_enabled:
        return redirect('two_factor_setup')
    from django.conf import settings
    nxt = request.GET.get('next') or request.POST.get('next') or ''
    if not _safe_next(request, nxt):
        nxt = f'/{settings.ADMIN_URL}'
    use_backup = request.GET.get('backup') == '1' or request.POST.get('mode') == 'backup'
    if request.method == 'POST':
        code = request.POST.get('code', '')
        ok = sec.use_backup_code(user, code) if use_backup else sec.verify_totp(user.totp_secret, code)
        if ok:
            sec.mark_code_checked(request)
            sec.audit(request, 'Confirmed code for Django admin', user.username, 'warning')
            return redirect(nxt)
        if sec.register_failed_login(request, user):
            logout(request)
            messages.error(request, 'Too many wrong codes. The account is now locked for a while.')
            return redirect('platform_login')
        messages.error(request, "That code didn't work. Check the time on your phone and try again.")
    return render(request, 'auth/admin_confirm.html', {'use_backup': use_backup, 'next': nxt})


@require_POST
def user_logout(request):
    if request.user.is_authenticated:
        sec.audit(request, 'Signed out', request.user.username)
    logout(request)
    return redirect(login_page(request))
