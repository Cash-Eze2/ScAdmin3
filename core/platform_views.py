"""The main address (scadmin.app): landing page, school sign-up and the platform owner's console.

Nothing here runs on a school's address; core/middleware.py returns 404 for these pages there.
"""
from datetime import timedelta
from decimal import Decimal
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .forms import (PlanForm, SchoolAccountForm, SignupAdminForm, SignupPlanForm, SignupSchoolForm,
                    clean_school_slug)
from .models import AcademicSession, AuditLog, Plan, School, SchoolSettings, Student, User
from .security import audit
from .tenancy import unscoped, use_school

SIGNUP_KEY = 'school_signup'


# ── Helpers ───────────────────────────────────────────────
def platform_required(view):
    """Only the platform owner, only on the main address. Their queries see every school."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if getattr(request, 'school', None) is not None:
            raise Http404
        if not request.user.is_authenticated:
            return redirect(f"{reverse('platform_login')}?next={request.get_full_path()}")
        if not request.user.is_platform_owner:
            raise PermissionDenied
        with unscoped():
            response = view(request, *args, **kwargs)
            if hasattr(response, 'render') and not getattr(response, 'is_rendered', True):
                response.render()
            return response
    return wrapper


def suggest_plan(pupils):
    """Smallest public plan that fits this many pupils."""
    for plan in Plan.objects.filter(is_public=True).order_by('sort_order', 'price_term'):
        if not plan.max_pupils or (pupils or 0) <= plan.max_pupils:
            return plan
    return Plan.objects.filter(is_public=True).last()


def current_session_label(today=None):
    """Ghana's school year starts in September: Dec 2026 -> '2026/2027'."""
    today = today or timezone.localdate()
    start = today.year if today.month >= 9 else today.year - 1
    return f'{start}/{start + 1}'


# ── Landing & finding a school ────────────────────────────
LANDING_PHOTOS = ['hero-1', 'hero-2', 'hero-3']


def _landing_photo(name):
    """The static path of images/landing/<name>.jpg/.webp/.png if that photo has been added, else None."""
    from django.contrib.staticfiles import finders
    for ext in ('webp', 'jpg', 'jpeg', 'png'):
        path = f'images/landing/{name}.{ext}'
        if finders.find(path):
            return path
    return None


def landing(request):
    plans = Plan.objects.filter(is_public=True)
    hero = [p for p in (_landing_photo(n) for n in LANDING_PHOTOS) if p]
    contact = settings.CONTACT_EMAIL
    return render(request, 'platform/landing.html', {
        'plans': plans, 'trial_days': settings.TRIAL_DAYS,
        'hero_photos': hero,
        'about_photo': _landing_photo('about'),
        'cta_photo': _landing_photo('cta') or (hero[0] if hero else None),
        'contact_email': contact,
        'demo_link': f'mailto:{contact}?subject=ScAdmin%20demo' if contact else '#contact',
    })


def find_school(request):
    """'Which school are you from?' for people who land on the main address."""
    q = request.GET.get('q', '').strip()
    found = None
    if q:
        slug = q.lower().split('.')[0]
        found = School.objects.filter(Q(slug=slug) | Q(name__iexact=q)).first()
        if found:
            return redirect(found.url('/', request))
        messages.error(request, "We couldn't find a school with that name or address.")
    return render(request, 'platform/find_school.html', {'q': q})


def check_slug(request):
    """Live check of a web address while someone types it on the sign-up form."""
    try:
        slug = clean_school_slug(request.GET.get('slug', ''))
        return JsonResponse({'ok': True, 'slug': slug, 'address': f'{slug}.{settings.PLATFORM_DOMAIN}'})
    except Exception as e:  # ValidationError
        msg = getattr(e, 'messages', [str(e)])[0]
        return JsonResponse({'ok': False, 'message': msg})


# ── Sign-up: 3 steps, kept in the session until the last one ──
def signup(request, step=1):
    data = request.session.get(SIGNUP_KEY, {})
    if step > 1 and 'school' not in data:
        return redirect('signup')
    if step > 2 and 'plan' not in data:
        return redirect('signup_step', step=2)

    if step == 1:
        form = SignupSchoolForm(request.POST or None, initial=data.get('school'))
        if request.method == 'POST' and form.is_valid():
            data['school'] = form.cleaned_data
            request.session[SIGNUP_KEY] = data
            return redirect('signup_step', step=2)
    elif step == 2:
        suggested = suggest_plan(data['school'].get('expected_pupils'))
        initial = data.get('plan') or {'plan': suggested.pk if suggested else None, 'billing_cycle': 'term'}
        form = SignupPlanForm(request.POST or None, initial=initial)
        if request.method == 'POST' and form.is_valid():
            data['plan'] = {'plan': form.cleaned_data['plan'].pk, 'billing_cycle': form.cleaned_data['billing_cycle']}
            request.session[SIGNUP_KEY] = data
            return redirect('signup_step', step=3)
    elif step == 3:
        form = SignupAdminForm(request.POST or None)
        if request.method == 'POST' and form.is_valid():
            try:
                clean_school_slug(data['school']['slug'])    # someone may have taken it meanwhile
            except Exception:
                messages.error(request, 'Sorry, that web address was just taken. Please choose another.')
                return redirect('signup')
            school, admin = create_school(data, form.cleaned_data)
            request.session.pop(SIGNUP_KEY, None)
            request.session['signup_done'] = school.pk
            audit(request, 'School signed up', f'{school.name} ({school.slug}) on {school.plan.name}', actor=None)
            return redirect('signup_done')
    else:
        raise Http404

    slug_preview = (form['slug'].value() if step == 1 else None) or data.get('school', {}).get('slug')
    ctx = {'form': form, 'step': step, 'data': data, 'slug_preview': slug_preview, 'platform_domain': settings.PLATFORM_DOMAIN,
           'trial_days': settings.TRIAL_DAYS}
    if step == 2:
        ctx['plans'] = Plan.objects.filter(is_public=True)
        ctx['suggested'] = suggested
    if step == 3:
        ctx['plan'] = Plan.objects.filter(pk=data['plan']['plan']).first()
    return render(request, 'platform/signup.html', ctx)


@transaction.atomic
def create_school(data, admin_data):
    s, p = data['school'], data['plan']
    plan = Plan.objects.get(pk=p['plan'])
    school = School.objects.create(
        name=s['name'], slug=s['slug'], region=s.get('region', ''), levels=s.get('levels', []),
        expected_pupils=s.get('expected_pupils'), phone=s.get('phone', ''), email=admin_data['email'],
        plan=plan, billing_cycle=p['billing_cycle'], status=School.TRIAL,
        trial_ends=timezone.localdate() + timedelta(days=settings.TRIAL_DAYS))
    with use_school(school):
        SchoolSettings.objects.create(school_name=school.name)
        AcademicSession.objects.create(name=current_session_label(), is_current=True)
        admin = User(username=admin_data['username'], email=admin_data['email'],
                     first_name=admin_data['first_name'], last_name=admin_data['last_name'],
                     role='admin', is_superuser=True)
        admin.set_password(admin_data['password1'])
        admin.save()
        AuditLog.objects.create(actor=admin, action='School created',
                                detail=f'{plan.name} plan, {settings.TRIAL_DAYS}-day trial')
    return school, admin


def signup_done(request):
    school = School.objects.filter(pk=request.session.get('signup_done')).first()
    if not school:
        return redirect('signup')
    return render(request, 'platform/signup_done.html', {'new_school': school,
                                                          'school_url': school.url('/', request)})


# ── Platform owner console ────────────────────────────────
STATUS_FILTERS = (('', 'All'), ('trial', 'On trial'), ('active', 'Active'),
                  ('read_only', 'Read-only'), ('suspended', 'Suspended'))


def _termly(school):
    """What a school pays per term, for the revenue figure (yearly plans count a third)."""
    if school.billing_cycle == 'year':
        return (school.plan.price_year / 3).quantize(Decimal('1'))
    return school.plan.price_term


@platform_required
def platform_home(request):
    schools = list(School.objects.select_related('plan'))
    pupils = dict(Student.objects.filter(user__is_active=True).values_list('school_id')
                  .annotate(n=Count('id')).values_list('school_id', 'n'))
    staff = dict(User.objects.filter(role__in=User.STAFF_ROLES, is_active=True).values_list('school_id')
                 .annotate(n=Count('id')).values_list('school_id', 'n'))
    today = timezone.localdate()
    for s in schools:
        s.pupils = pupils.get(s.pk, 0)
        s.staff = staff.get(s.pk, 0)
        s.effective = s.effective_status
        s.over_limit = bool(s.plan.max_pupils and s.pupils > s.plan.max_pupils)

    paying = [s for s in schools if s.effective == 'active']
    stats = {
        'active': len(paying),
        'trial': sum(1 for s in schools if s.effective == 'trial'),
        'read_only': sum(1 for s in schools if s.effective == 'read_only'),
        'suspended': sum(1 for s in schools if s.effective == 'suspended'),
        'revenue': sum((_termly(s) for s in paying), Decimal('0')),
        'pupils': sum(s.pupils for s in schools),
        'new_30': sum(1 for s in schools if s.created_at.date() >= today - timedelta(days=30)),
    }
    attention = []
    for s in schools:
        days = s.trial_days_left
        if s.effective == 'trial' and days is not None and days <= 3:
            attention.append((s, 'amber', f"Trial ends {'today' if days <= 0 else f'in {days} day' + ('s' if days != 1 else '')}"))
        elif s.effective == 'read_only':
            attention.append((s, 'red', 'Unpaid: read-only'))
        if s.over_limit:
            attention.append((s, 'gold', f'{s.pupils} pupils, plan allows {s.plan.max_pupils}'))

    q = request.GET.get('q', '').strip()
    status = request.GET.get('status', '')
    rows = schools
    if q:
        rows = [s for s in rows if q.lower() in s.name.lower() or q.lower() in s.slug]
    if status:
        rows = [s for s in rows if s.effective == status]
    rows.sort(key=lambda s: s.created_at, reverse=True)
    page = Paginator(rows, 25).get_page(request.GET.get('page'))
    return render(request, 'platform/home.html', {
        'stats': stats, 'attention': attention[:8], 'page': page, 'q': q, 'status': status,
        'status_filters': STATUS_FILTERS, 'total': len(schools),
    })


@platform_required
def platform_school(request, pk):
    school = get_object_or_404(School.objects.select_related('plan'), pk=pk)
    if request.method == 'POST':
        action = request.POST.get('action', 'save')
        before = {f: getattr(school, f) for f in ('plan_id', 'status', 'trial_ends', 'billing_cycle')}
        if action == 'extend':
            start = max(school.trial_ends or timezone.localdate(), timezone.localdate())
            school.trial_ends = start + timedelta(days=14)
            school.status = School.TRIAL
            school.save()
            audit(request, 'Extended trial', f'{school.name} until {school.trial_ends:%d %b %Y}')
            messages.success(request, f'Trial extended to {school.trial_ends:%d %b %Y}.')
            return redirect('platform_school', pk=pk)
        if action in ('suspend', 'reactivate'):
            school.status = School.SUSPENDED if action == 'suspend' else School.ACTIVE
            school.save()
            audit(request, 'Suspended school' if action == 'suspend' else 'Reactivated school', school.name,
                  'warning' if action == 'suspend' else 'info')
            messages.success(request, f'{school.name} is now {school.get_status_display().lower()}.')
            return redirect('platform_school', pk=pk)
        form = SchoolAccountForm(request.POST, instance=school)
        if form.is_valid():
            form.save()
            changed = [f for f, v in before.items() if getattr(school, f) != v]
            audit(request, 'Updated school', f"{school.name}: {', '.join(changed) or 'details'}")
            messages.success(request, 'Saved.')
            return redirect('platform_school', pk=pk)
    else:
        form = SchoolAccountForm(instance=school)

    usage = {
        'pupils': Student.objects.filter(school=school, user__is_active=True).count(),
        'staff': User.objects.filter(school=school, role__in=User.STAFF_ROLES, is_active=True).count(),
        'parents': User.objects.filter(school=school, role='parent', is_active=True).count(),
        'admins': User.objects.filter(school=school, role='admin', is_active=True).order_by('date_joined'),
        'last_sign_in': User.objects.filter(school=school).exclude(last_login=None)
                                    .order_by('-last_login').values_list('last_login', flat=True).first(),
    }
    log = AuditLog.objects.filter(school=school).select_related('actor')[:10]
    return render(request, 'platform/school_detail.html', {
        'item': school, 'form': form, 'usage': usage, 'log': log, 'school_url': school.url('/', request),
    })


@platform_required
def platform_plans(request):
    plans = Plan.objects.annotate(n_schools=Count('schools'))
    return render(request, 'platform/plans.html', {'plans': plans})


@platform_required
def platform_plan_edit(request, pk=None):
    plan = get_object_or_404(Plan, pk=pk) if pk else None
    form = PlanForm(request.POST or None, instance=plan)
    if request.method == 'POST' and form.is_valid():
        plan = form.save()
        audit(request, 'Saved plan', f'{plan.name}: GH₵{plan.price_term}/term, {plan.pupil_limit_label}')
        messages.success(request, f'{plan.name} plan saved.')
        return redirect('platform_plans')
    return render(request, 'record_form.html', {
        'form': form, 'title': f'Edit {plan.name} plan' if plan else 'New plan',
        'subtitle': 'Prices are in GH₵. Changes apply to every school on this plan straight away.',
        'cancel_url': reverse('platform_plans'),
    })


@platform_required
def platform_audit(request):
    logs = AuditLog.objects.filter(school__isnull=True).select_related('actor')
    q = request.GET.get('q', '').strip()
    if q:
        logs = logs.filter(Q(action__icontains=q) | Q(detail__icontains=q))
    page = Paginator(logs, 30).get_page(request.GET.get('page'))
    return render(request, 'platform/audit.html', {'page': page, 'q': q})


@platform_required
def platform_backups(request):
    """Read-only: backup and restore history and health. Backups are taken and restored from the
    server's command line only (see docs/backup-and-recovery.md), never from a web page, and
    backup files are never downloadable here."""
    from django.conf import settings as conf
    from . import backup
    from .models import BackupRun, RestoreRun
    latest = BackupRun.objects.filter(kind=BackupRun.FULL, verify_ok=True,
                                      status__in=[BackupRun.OK, BackupRun.LOCAL_ONLY]).first()
    return render(request, 'platform/backups.html', {
        'problems': backup.health(), 'latest': latest,
        'backups': BackupRun.objects.select_related('school')[:60],
        'restores': RestoreRun.objects.select_related('backup')[:30],
        'rpo': conf.BACKUP_RPO_HOURS, 'rto': conf.BACKUP_RTO_HOURS,
        'offsite': backup.offsite().configured,
        'last_drill': RestoreRun.objects.filter(status='ok', dry_run=False, is_production=False).first(),
    })
