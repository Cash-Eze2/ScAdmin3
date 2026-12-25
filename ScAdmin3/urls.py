"""
URL configuration for ScAdmin3 project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.contrib import admin
from django.urls import path, include
from django.views.generic import RedirectView
from core.views import media_file

urlpatterns = [
    # Django admin: platform owner only, at the address in ADMIN_URL. It uses the app's own
    # sign-in, so lockout and 2-step sign-in apply, and asks for a fresh code before opening.
    path(f'{settings.ADMIN_URL}login/', RedirectView.as_view(url=f'/platform/sign-in/?next=/{settings.ADMIN_URL}',
                                                             query_string=False)),
    path(settings.ADMIN_URL, admin.site.urls),
    # Uploaded files always go through a permission check, never served straight from disk.
    path('media/<path:path>', media_file, name='media_file'),
    path('', include('core.urls')),
]

handler403 = 'core.views.permission_denied'
handler404 = 'core.views.page_not_found'
