"""School & plan page for a school's admin: branding, the plan, usage and the trial."""
from django.contrib import messages
from django.shortcuts import redirect, render

from .forms import BrandingForm
from .models import PLAN_FEATURES, Plan, SchoolSettings, User
from .security import audit
from .views import role_required


@role_required('admin')
def school_settings(request):
    school = request.school
    if school is None:      # only on a school's own address
        return redirect('/')
    cfg = SchoolSettings.load()
    tab = request.GET.get('tab', 'branding')
    form = BrandingForm(instance=school, initial={'school_motto': cfg.school_motto})

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'branding':
            if school.is_read_only:
                messages.error(request, "Branding can't be changed while the school is read-only.")
                return redirect(f'{request.path}?tab=branding')
            old_logo = school.logo.name
            form = BrandingForm(request.POST, request.FILES, instance=school)
            if form.is_valid():
                form.save()
                if 'logo' in request.FILES and old_logo and old_logo != school.logo.name:
                    school.logo.storage.delete(old_logo)        # don't keep the replaced file
                    audit(request, 'Replaced school logo')
                cfg.school_name = school.name
                cfg.school_motto = form.cleaned_data.get('school_motto', '')
                cfg.save()
                audit(request, 'Updated school branding')
                messages.success(request, 'Branding saved.')
                return redirect(f'{request.path}?tab=branding')
            tab = 'branding'
        elif action == 'remove_logo':
            if school.is_read_only:
                messages.error(request, "Branding can't be changed while the school is read-only.")
            elif school.logo:
                school.logo.delete(save=True)
                audit(request, 'Removed school logo')
                messages.success(request, 'Logo removed.')
            return redirect(f'{request.path}?tab=branding')
        elif action == 'change_plan':
            plan = Plan.objects.filter(pk=request.POST.get('plan'), is_public=True).first()
            pupils = school.pupil_count()
            if not plan:
                messages.error(request, 'Choose a plan.')
            elif school.status != school.TRIAL:
                messages.error(request, 'To change a paid plan, contact ScAdmin support for now.')
            elif plan.max_pupils and pupils > plan.max_pupils:
                messages.error(request, f'{plan.name} allows {plan.max_pupils} pupils and you have {pupils}.')
            else:
                school.plan = plan
                school.save(update_fields=['plan'])
                audit(request, 'Changed plan during trial', plan.name)
                messages.success(request, f"You're now trying the {plan.name} plan.")
            return redirect(f'{request.path}?tab=plan')

    pupils = school.pupil_count()
    limit = school.plan.max_pupils
    usage = {
        'pupils': pupils, 'limit': limit,
        'pct': min(100, round(pupils * 100 / limit)) if limit else 0,
        'staff': User.objects.filter(role__in=User.STAFF_ROLES, is_active=True).count(),
        'parents': User.objects.filter(role='parent', is_active=True).count(),
    }
    return render(request, 'tenant/school_settings.html', {
        'form': form, 'tab': tab, 'usage': usage, 'plans': Plan.objects.filter(is_public=True),
        'all_features': PLAN_FEATURES, 'school_url': school.url('/', request),
    })
