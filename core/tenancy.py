"""
Multi-school support (tenancy) for ScAdmin.

Every school's data lives in the same MySQL database. Each school-owned row has a
`school` column, and every query is filtered to the school whose web address the
request came in on (accrahills.scadmin.app -> Accra Hills Academy).

How the filter works
--------------------
The current school is kept in a context variable for the length of one request.
`TenantQuerySet` adds `WHERE school_id = <current school>` right before a query runs
(when it is evaluated, counted, updated, deleted or used inside another query).
Because the filter is added at run time, querysets built when Python first loads
(form dropdowns, admin) are filtered too.

There are three scopes:
  * a School      -> only that school's rows           (requests on a school's address)
  * PLATFORM      -> only rows with no school           (requests on the main address)
  * UNSET         -> no filter                          (management commands, migrations,
                                                         and platform pages that use unscoped())
"""
import contextvars
from contextlib import contextmanager
from functools import wraps

from django.contrib.auth.models import UserManager
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Q
from django.db.models.signals import m2m_changed
from django.dispatch import receiver

UNSET = object()
PLATFORM = object()

_scope = contextvars.ContextVar('scadmin_school_scope', default=UNSET)


def get_scope():
    return _scope.get()


def current_school():
    """The School the current request belongs to, or None."""
    value = _scope.get()
    return None if value is UNSET or value is PLATFORM else value


def set_scope(value):
    """Set the scope and return a token for reset_scope()."""
    return _scope.set(value)


def reset_scope(token):
    _scope.reset(token)


@contextmanager
def use_school(school):
    """Run a block of code as one school, e.g. in a management command."""
    token = _scope.set(school if school is not None else PLATFORM)
    try:
        yield school
    finally:
        _scope.reset(token)


@contextmanager
def unscoped():
    """Run a block of code across every school. Only for platform-owner pages."""
    token = _scope.set(UNSET)
    try:
        yield
    finally:
        _scope.reset(token)


def run_unscoped(view):
    """Decorator: run a view across every school and render its response inside that scope."""
    @wraps(view)
    def wrapper(*args, **kwargs):
        with unscoped():
            response = view(*args, **kwargs)
            if hasattr(response, 'render') and not getattr(response, 'is_rendered', True):
                response.render()
            return response
    return wrapper


class CrossSchoolAccess(PermissionDenied):
    """Raised when code tries to save, delete or link a record that belongs to another school.
    Django turns it into a 403 page, so a bug can never quietly write across schools."""


def _check_write(obj):
    """A record may only be written by the school it belongs to."""
    value = _scope.get()
    if value is UNSET:
        return                       # management commands, migrations, platform-owner pages
    if value is PLATFORM:
        if obj.school_id is not None:
            raise CrossSchoolAccess(f'{type(obj).__name__} belongs to a school; it cannot be changed '
                                    'from the main address.')
        return
    if obj.school_id != value.pk:
        raise CrossSchoolAccess(f'{type(obj).__name__} #{obj.pk} belongs to another school.')


def _school_of(model, pk):
    return model._base_manager.filter(pk=pk).values_list('school_id', flat=True).first()


def _check_links(obj):
    """Every school-owned record this one points to must be in the same school.
    (A record pointing to a platform owner, who has no school, is allowed.)"""
    if obj.school_id is None:
        return
    for field in obj._meta.concrete_fields:
        if not field.is_relation or not field.many_to_one and not field.one_to_one:
            continue
        target = field.related_model
        if target is None or not issubclass(target, TenantModel) or field.name == 'school':
            continue
        value = getattr(obj, field.attname)
        if value is None:
            continue
        if field.is_cached(obj):
            school_id = getattr(field.get_cached_value(obj), 'school_id', None)
        else:
            school_id = _school_of(target, value)
        if school_id is not None and school_id != obj.school_id:
            raise CrossSchoolAccess(f'{type(obj).__name__}.{field.name} points to a record in another school.')


class TenantQuerySet(models.QuerySet):
    """A queryset that only ever sees the current school's rows."""

    def _tenant_q(self):
        value = _scope.get()
        if value is UNSET:
            return None, None
        if value is PLATFORM:
            return 'platform', Q(school__isnull=True)
        return value.pk, Q(school_id=value.pk)

    def _apply_tenant_scope(self):
        key, q = self._tenant_q()
        if q is None or self.query.combinator:
            return
        if getattr(self.query, '_tenant_scope', None) == key:
            return
        self.query.add_q(q)
        self.query._tenant_scope = key

    # Every way a query reaches the database goes through one of these.
    def _fetch_all(self):
        if self._result_cache is None:
            self._apply_tenant_scope()
        super()._fetch_all()

    def _scoped(self):
        """A filtered copy, so querysets kept around (e.g. on form fields) are never changed."""
        key, q = self._tenant_q()
        if q is None or self.query.combinator or getattr(self.query, '_tenant_scope', None) == key:
            return self
        clone = self._chain()
        clone._apply_tenant_scope()
        return clone

    def iterator(self, *args, **kwargs):
        qs = self._scoped()
        return super(TenantQuerySet, qs).iterator(*args, **kwargs)

    def count(self):
        if self._result_cache is not None:
            return len(self._result_cache)
        qs = self._scoped()
        return super(TenantQuerySet, qs).count()

    def exists(self):
        if self._result_cache is not None:
            return bool(self._result_cache)
        qs = self._scoped()
        return super(TenantQuerySet, qs).exists()

    def aggregate(self, *args, **kwargs):
        qs = self._scoped()
        return super(TenantQuerySet, qs).aggregate(*args, **kwargs)

    def update(self, **kwargs):
        qs = self._scoped()
        return super(TenantQuerySet, qs).update(**kwargs)
    update.alters_data = True

    def delete(self):
        qs = self._scoped()
        return super(TenantQuerySet, qs).delete()
    delete.alters_data = True
    delete.queryset_only = True

    def explain(self, **options):
        qs = self._scoped()
        return super(TenantQuerySet, qs).explain(**options)

    def bulk_create(self, objs, *args, **kwargs):
        # bulk_create skips save(), so fill in the school here.
        objs = list(objs)
        for obj in objs:
            if hasattr(obj, '_fill_school'):
                obj._fill_school()
                _check_write(obj)
                _check_links(obj)
        return super().bulk_create(objs, *args, **kwargs)
    bulk_create.alters_data = True

    def _combinator_query(self, combinator, *other_qs, all=False):
        # union() / intersection() / difference(): filter each part before combining them.
        parts = [q._scoped() if isinstance(q, TenantQuerySet) else q for q in other_qs]
        return super(TenantQuerySet, self._scoped())._combinator_query(combinator, *parts, all=all)

    def resolve_expression(self, *args, **kwargs):
        # Used as a subquery, e.g. filter(pk__in=Student.objects.values('pk'))
        qs = self._scoped()
        return super(TenantQuerySet, qs).resolve_expression(*args, **kwargs)


class TenantManager(models.Manager.from_queryset(TenantQuerySet)):
    use_in_migrations = False


class TenantUserManager(UserManager.from_queryset(TenantQuerySet)):
    use_in_migrations = True


class TenantModel(models.Model):
    """Base class for every model that belongs to one school."""
    school = models.ForeignKey('core.School', on_delete=models.CASCADE, related_name='+', editable=False)

    objects = TenantManager()

    class Meta:
        abstract = True

    def _fill_school(self):
        if self.school_id is None:
            school = current_school()
            if school is not None:
                self.school = school

    def save(self, *args, **kwargs):
        self._fill_school()
        _check_write(self)
        _check_links(self)
        super().save(*args, **kwargs)
    save.alters_data = True

    def delete(self, *args, **kwargs):
        _check_write(self)
        return super().delete(*args, **kwargs)
    delete.alters_data = True

    def validate_constraints(self, exclude=None):
        # Forms never show the school field, but per-school rules such as
        # "admission numbers are unique within a school" still need it.
        self._fill_school()
        if exclude:
            exclude = set(exclude) - {'school'}
        super().validate_constraints(exclude=exclude)


@receiver(m2m_changed)
def _same_school_links(sender, instance, action, reverse, model, pk_set, **kwargs):
    """e.g. parent.children.add(student) only with students of the parent's own school."""
    if action != 'pre_add' or not pk_set or not isinstance(instance, TenantModel) \
            or not issubclass(model, TenantModel) or instance.school_id is None:
        return
    others = model._base_manager.filter(pk__in=pk_set).exclude(school_id=instance.school_id)
    if others.exclude(school_id__isnull=True).exists():
        raise CrossSchoolAccess('Cannot link records from another school.')
