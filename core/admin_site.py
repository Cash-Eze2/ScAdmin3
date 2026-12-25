"""Django admin for the platform owner only.

It opens on the main address at ADMIN_URL (scadmin.app/admin/ unless you change it) and
shows every school's raw data. School accounts, school admins included, never get in; they
use the main app instead. Before it opens, the platform owner must have 2-step sign-in turned
on and have entered a code in the last ADMIN_CODE_MAX_AGE_HOURS hours.
"""
from functools import wraps

from django.contrib import admin

from .tenancy import unscoped


class PlatformAdminSite(admin.AdminSite):
    site_header = 'ScAdmin · Platform admin'
    site_title = 'ScAdmin platform'
    index_title = 'Raw data for every school'
    login_template = None

    def has_permission(self, request):
        user = request.user
        return (getattr(request, 'school', None) is None and user.is_active and user.is_staff
                and getattr(user, 'is_platform_owner', False))

    def login(self, request, extra_context=None):
        from django.http import Http404
        from django.shortcuts import redirect
        if getattr(request, 'school', None) is not None:
            raise Http404            # no Django admin on a school's address
        return redirect(f"/platform/sign-in/?next={request.get_full_path()}")

    def admin_view(self, view, cacheable=False):
        inner = super().admin_view(view, cacheable)

        @wraps(inner)
        def wrapper(request, *args, **kwargs):
            if getattr(request, 'school', None) is not None:
                from django.http import Http404
                raise Http404        # no Django admin on a school's address
            if not self.has_permission(request):
                return inner(request, *args, **kwargs)
            from django.shortcuts import redirect
            from django.urls import reverse
            from django.utils.http import urlencode
            from .security import admin_code_is_fresh
            if not request.user.two_factor_enabled:
                return redirect(reverse('two_factor_setup'))
            if not admin_code_is_fresh(request):
                return redirect(reverse('admin_confirm') + '?' + urlencode({'next': request.get_full_path()}))
            with unscoped():
                response = inner(request, *args, **kwargs)
                if hasattr(response, 'render') and not response.is_rendered:
                    response.render()
            # Every look at, or change to, a school's raw data is written to the platform audit log.
            path = request.path
            if request.method == 'POST' or '/change/' in path or path.rstrip('/').count('/') >= 3:
                from .security import audit
                with unscoped():
                    audit(request, 'Django admin ' + ('change' if request.method == 'POST' else 'view'),
                          path[:200], 'warning' if request.method == 'POST' else 'info')
            return response
        return wrapper
