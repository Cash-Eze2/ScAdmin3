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

There are four scopes:
  * a School      -> only that school's rows           (requests on a school's address)
  * PLATFORM      -> only rows with no school           (requests on the main address)
  * UNSET         -> no filter, chosen on purpose       (platform pages and code that use unscoped())
  * NOT_SET       -> no filter, nobody chose a school   (management commands, the shell, migrations,
                                                         new threads). Reads work as before, but a
                                                         bulk update or delete that would touch more than
                                                         one school is refused, and every record saved
                                                         must say which school it belongs to.

Outside a web request, wrap school work in `with use_school(school):`.
"""
import contextvars
from contextlib import contextmanager
from functools import wraps

from django.contrib.auth.models import UserManager
from django.core.exceptions import PermissionDenied
from django.db import models
from django.db.models import Q
<<<<<<< ours
from django.db.models.signals import m2m_changed
=======
from django.db.models.signals import class_prepared, m2m_changed
>>>>>>> theirs
from django.dispatch import receiver

UNSET = object()
PLATFORM = object()
NOT_SET = object()

_scope = contextvars.ContextVar('scadmin_school_scope', default=NOT_SET)


def _is_school(value):
    return value is not UNSET and value is not PLATFORM and value is not NOT_SET


def get_scope():
    return _scope.get()


def current_school():
    """The School the current request belongs to, or None."""
    value = _scope.get()
    return value if _is_school(value) else None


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
<<<<<<< ours
    if value is UNSET:
        return                       # management commands, migrations, platform-owner pages
=======
    if value is UNSET or value is NOT_SET:
        # Commands, migrations, platform-owner pages: the record must still name its school.
        if obj.school_id is None and not obj._may_have_no_school():
            raise CrossSchoolAccess(f'{type(obj).__name__} has no school. Outside a web request, run '
                                    'school work inside use_school(school).')
        return
>>>>>>> theirs
    if value is PLATFORM:
        if obj.school_id is not None:
            raise CrossSchoolAccess(f'{type(obj).__name__} belongs to a school; it cannot be changed '
                                    'from the main address.')
        return
    if obj.school_id != value.pk:
        raise CrossSchoolAccess(f'{type(obj).__name__} #{obj.pk} belongs to another school.')


def _school_of(model, pk):
    return model._base_manager.filter(pk=pk).values_list('school_id', flat=True).first()


<<<<<<< ours
=======
_MISSING = object()


def _stored_school(obj, fresh=False):
    """The school this row has in the database: _MISSING if the row isn't saved yet.
    Uses the value read when the record was loaded, unless fresh=True."""
    if obj.pk is None:
        return _MISSING
    loaded = obj.__dict__.get('_loaded_school_id', _MISSING)
    if not fresh and loaded is not _MISSING and not obj._state.adding:
        return loaded
    row = type(obj)._base_manager.filter(pk=obj.pk).values_list('school_id', flat=True)[:1]
    row = list(row)
    return row[0] if row else _MISSING


def _check_school_change(old, new, model_name):
    """Records never move from one school to another. Commands and migrations may only fill in a
    missing school or clear one (undoing the multi-school migration)."""
    if old is _MISSING or old == new:
        return
    if _is_school(_scope.get()) or _scope.get() is PLATFORM or (old is not None and new is not None):
        raise CrossSchoolAccess(f'{model_name} cannot be moved to another school.')


def _check_stored(obj, fresh=False):
    """The database row being changed must be the one this school owns, not just the copy in memory.
    (Someone could build Student(pk=<another school's id>) and save or delete it.)"""
    old = _stored_school(obj, fresh)
    if old is _MISSING:
        return
    value = _scope.get()
    if _is_school(value) and old != value.pk:
        raise CrossSchoolAccess(f'{type(obj).__name__} #{obj.pk} belongs to another school.')
    if value is PLATFORM and old is not None:
        raise CrossSchoolAccess(f'{type(obj).__name__} belongs to a school; it cannot be changed '
                                'from the main address.')
    _check_school_change(old, obj.school_id, type(obj).__name__)


>>>>>>> theirs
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


<<<<<<< ours
class TenantQuerySet(models.QuerySet):
=======
def _tenant_fk(model, name):
    """The foreign key to a school-owned model behind an update() keyword, or None."""
    try:
        field = model._meta.get_field(name)
    except Exception:
        field = next((f for f in model._meta.concrete_fields if f.attname == name), None)
    if field is None or not getattr(field, 'is_relation', False) or not (field.many_to_one or field.one_to_one):
        return None
    if field.name == 'school' or not field.related_model or not issubclass(field.related_model, TenantModel):
        return None
    return field


class GuardedQuerySet(models.QuerySet):
    """Checks on changes to many rows at once. It filters nothing by itself, so Django can use it
    internally (e.g. klass.subjects.add(subject)) while the cross-school rules still apply."""

    def _row_schools(self):
        return set(models.QuerySet.values_list(self._chain(), 'school_id', flat=True).distinct()
                   .order_by())

    def _check_bulk_values(self, kwargs):
        if not issubclass(self.model, TenantModel):
            return
        schools = None
        for name, value in kwargs.items():
            if name in ('school', 'school_id'):
                new = getattr(value, 'pk', value)
                schools = self._row_schools() if schools is None else schools
                for old in schools:
                    _check_school_change(old, new, self.model.__name__)
                continue
            field = _tenant_fk(self.model, name)
            if field is None or value is None or hasattr(value, 'resolve_expression'):
                continue
            if isinstance(value, models.Model):
                target = value.school_id
            else:
                target = _school_of(field.related_model, value)
            if target is None:
                continue
            schools = self._row_schools() if schools is None else schools
            if schools - {target}:
                raise CrossSchoolAccess(f'{self.model.__name__}.{field.name} would point to a record '
                                        'in another school.')

    def update(self, **kwargs):
        self._check_bulk_values(kwargs)
        return super().update(**kwargs)
    update.alters_data = True

    def bulk_update(self, objs, fields, *args, **kwargs):
        objs = list(objs)
        if issubclass(self.model, TenantModel):
            for obj in objs:
                _check_write(obj)
                _check_stored(obj, fresh=True)          # compare with the row in the database
                _check_links(obj)
            if _scope.get() is NOT_SET and len({o.school_id for o in objs}) > 1:
                raise CrossSchoolAccess('bulk_update() was given records from several schools. '
                                        'Run it once per school inside use_school(school).')
        return super().bulk_update(objs, fields, *args, **kwargs)
    bulk_update.alters_data = True


class TenantQuerySet(GuardedQuerySet):
>>>>>>> theirs
    """A queryset that only ever sees the current school's rows."""

    def _tenant_q(self):
        value = _scope.get()
        if value is UNSET or value is NOT_SET:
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

    def _one_school_only(self, what):
        # Outside a request nobody picked a school, so refuse changes that would reach several.
        if _scope.get() is NOT_SET and len(self._row_schools()) > 1:
            raise CrossSchoolAccess(f'This {what} would change records in more than one school. '
                                    'Run it inside use_school(school), or unscoped() if that is intended.')

    def update(self, **kwargs):
        qs = self._scoped()
        qs._one_school_only('update')
        return super(TenantQuerySet, qs).update(**kwargs)
    update.alters_data = True

    def delete(self):
        qs = self._scoped()
        qs._one_school_only('delete')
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
<<<<<<< ours
=======
                _check_stored(obj)
>>>>>>> theirs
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

    @classmethod
    def from_db(cls, db, field_names, values):
        obj = super().from_db(db, field_names, values)
        obj._loaded_school_id = obj.__dict__.get('school_id', _MISSING)
        return obj

    def _may_have_no_school(self):
        """Only platform-owner data may be saved without a school (see User, BackupCode, AuditLog)."""
        return False

    def _fill_school(self):
        if self.school_id is None:
            school = current_school()
            if school is not None:
                self.school = school

    def save(self, *args, **kwargs):
        self._fill_school()
        _check_write(self)
<<<<<<< ours
        _check_links(self)
        super().save(*args, **kwargs)
=======
        _check_stored(self)
        _check_links(self)
        super().save(*args, **kwargs)
        self._loaded_school_id = self.school_id
>>>>>>> theirs
    save.alters_data = True

    def delete(self, *args, **kwargs):
        _check_write(self)
<<<<<<< ours
=======
        _check_stored(self, fresh=True)              # check the row actually in the database
>>>>>>> theirs
        return super().delete(*args, **kwargs)
    delete.alters_data = True

    def validate_constraints(self, exclude=None):
        # Forms never show the school field, but per-school rules such as
        # "admission numbers are unique within a school" still need it.
        self._fill_school()
        if exclude:
            exclude = set(exclude) - {'school'}
        super().validate_constraints(exclude=exclude)


<<<<<<< ours
=======
@receiver(class_prepared)
def _guard_base_manager(sender, **kwargs):
    """Django changes related rows through each model's base manager (for example
    klass.subjects.add(subject) runs Subject._base_manager...update(class_name=klass)). Give
    school-owned models a base manager with the same cross-school checks. It filters nothing,
    as Django requires of a base manager."""
    if issubclass(sender, TenantModel) and not sender._meta.abstract and not sender._meta.proxy:
        manager = models.Manager.from_queryset(GuardedQuerySet)()
        manager.name = '_base_manager'
        manager.model = sender
        manager.auto_created = True
        sender._meta.__dict__['base_manager'] = manager


>>>>>>> theirs
@receiver(m2m_changed)
def _same_school_links(sender, instance, action, reverse, model, pk_set, **kwargs):
    """e.g. parent.children.add(student) only with students of the parent's own school."""
    if action != 'pre_add' or not pk_set or not isinstance(instance, TenantModel) \
            or not issubclass(model, TenantModel) or instance.school_id is None:
        return
    others = model._base_manager.filter(pk__in=pk_set).exclude(school_id=instance.school_id)
    if others.exclude(school_id__isnull=True).exists():
        raise CrossSchoolAccess('Cannot link records from another school.')
