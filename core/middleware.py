"""Works out which school a request belongs to from its web address.

    accrahills.scadmin.app   -> Accra Hills Academy (only its data is visible)
    scadmin.app              -> the platform: landing page, school sign-up, owner console

PLATFORM_DOMAIN in .env sets the main address (localhost while developing, so schools
open at http://accrahills.localhost:8000).
"""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme

from .models import School
from .tenancy import PLATFORM, reset_scope, set_scope

# Pages that exist on the main address. Everything else there is a 404.
PLATFORM_PATHS = ('/platform/', '/signup/', '/find-school/', '/admin/', '/static/', '/media/',
                  '/logout/', '/login/verify/', '/security/2fa/', '/password-reset/', '/reset/',
                  '/password/', '/profile/', '/home/')
# Pages that only exist on the main address.
PLATFORM_ONLY_PATHS = ('/platform/', '/signup/', '/find-school/', '/admin/')


def school_slug_from_host(host):
    """'accrahills.localhost:8000' -> 'accrahills'. None for the main address."""
    host = (host or '').split(':')[0].lower().rstrip('.')
    domain = settings.PLATFORM_DOMAIN.lower()
    if host in (domain, f'www.{domain}') or not host.endswith('.' + domain):
        return None
    sub = host[: -len(domain) - 1]
    return sub if sub and '.' not in sub else ''   # '' = a deeper subdomain we don't serve


class TenantMiddleware:
    """Runs first: sets request.school and limits every query to that school."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        slug = school_slug_from_host(request.get_host())
        if slug is None:
            request.school = None
            token = set_scope(PLATFORM)
            try:
                if request.path != '/' and not request.path.startswith(PLATFORM_PATHS):
                    raise Http404('This page is on your school\'s own address.')
                return self.get_response(request)
            finally:
                reset_scope(token)

        school = School.objects.select_related('plan').filter(slug=slug).first() if slug else None
        if school is None:
            request.school = None
            host = request.get_host()
            port = ':' + host.rsplit(':', 1)[1] if ':' in host else ''
            find_url = f'{request.scheme}://{settings.PLATFORM_DOMAIN}{port}/find-school/'
            return render(request, 'tenant/not_found.html', {'slug': slug, 'find_url': find_url}, status=404)
        request.school = school
        token = set_scope(school)
        try:
            if request.path.startswith(PLATFORM_ONLY_PATHS):
                raise Http404('This page is on the main ScAdmin address.')
            return self.get_response(request)
        finally:
            reset_scope(token)


SESSION_SCHOOL_KEY = '_school_id'


@receiver(user_logged_in)
def _remember_school(sender, request, user, **kwargs):
    if request is not None and hasattr(request, 'session'):
        request.session[SESSION_SCHOOL_KEY] = user.school_id


# While a school is read-only these still work, so people can sign in, look and sign out.
READ_ONLY_ALLOWED = ('/', '/login/verify/', '/logout/', '/password-reset/', '/reset/', '/settings/school/')


class SchoolStatusMiddleware:
    """Runs after sign-in: blocks suspended schools and stops changes while a school is read-only."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        school = getattr(request, 'school', None)
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            # A sign-in only counts on the address it was made on (defence in depth: the
            # user lookup is already limited to this school).
            here = school.pk if school else None
            if user.school_id != here or request.session.get(SESSION_SCHOOL_KEY, here) != here:
                logout(request)
                return redirect(request.get_full_path())
        if school is not None and not request.path.startswith(('/static/', '/media/')):
            status = school.effective_status
            if status == 'suspended':
                return render(request, 'tenant/suspended.html', {'tenant': school}, status=403)
            if status == 'read_only' and request.method == 'POST' and request.path not in READ_ONLY_ALLOWED \
                    and not request.path.startswith(('/reset/', '/password-reset/', '/sign-in/')):
                messages.error(request, f"{school.name} is read-only until the subscription is paid, "
                                        "so changes can't be saved right now.")
                back = request.META.get('HTTP_REFERER', '')
                if not url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}):
                    back = request.path
                return redirect(back)
        return self.get_response(request)
