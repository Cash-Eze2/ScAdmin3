"""Sign-in backend.

Usernames are unique inside each school, not across the platform. The normal Django
backend already looks people up through User.objects, which only sees the school whose
address the request came in on (see core/tenancy.py), so signing in on
accrahills.scadmin.app can only ever find Accra Hills users. Platform owners have no
school and can only sign in on the main address.
"""
from django.contrib.auth.backends import ModelBackend


class SchoolBackend(ModelBackend):
    pass
