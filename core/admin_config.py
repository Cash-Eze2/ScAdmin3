from django.contrib.admin.apps import AdminConfig


class PlatformAdminConfig(AdminConfig):
    """Django's admin, limited to the platform owner on the main address."""
    default_site = 'core.admin_site.PlatformAdminSite'
