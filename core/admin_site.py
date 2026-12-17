"""Django admin for the platform owner only.

It opens on the main address (scadmin.app/admin/) and shows every school's raw data.
School admins use the main app instead; /admin/ doesn't exist on a school's address.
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
        from django.shortcuts import redirect
        return redirect(f"/platform/sign-in/?next={request.get_full_path()}")

    def admin_view(self, view, cacheable=False):
        inner = super().admin_view(view, cacheable)

        @wraps(inner)
        def wrapper(request, *args, **kwargs):
            if not self.has_permission(request):
                return inner(request, *args, **kwargs)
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
