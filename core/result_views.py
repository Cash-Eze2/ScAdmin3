"""Pages for results: the approval list, one result sheet with its history, grading set-up
(scales and assessment weights) and the term report (broadsheet). Rules are in core/results.py."""
import csv
from decimal import Decimal, InvalidOperation

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Avg, Count, Max, Min
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from . import results, structure
from .models import (AssessmentComponent, Class, Grade, GradeBand, GradeChange, GradingScale, ResultSheet,
                     Subject, BUILT_IN_BANDS)
from .permissions import effective_permissions, has_any, permission_required, sections_for
from .security import audit

SCALE_PRESETS = {
    'standard': ('A+ to F', BUILT_IN_BANDS),
    'bece': ('1 to 9 (BECE style)', ((80, '1', 'Highest'), (70, '2', 'Higher'), (65, '3', 'High'),
                                     (60, '4', 'High average'), (55, '5', 'Average'), (50, '6', 'Low average'),
                                     (45, '7', 'Low'), (40, '8', 'Lower'), (0, '9', 'Lowest'))),
}
WEIGHT_PRESETS = {
    '30-70': ('Class score 30% + exam 70%', (('Class score', 'class_score', 30), ('End-of-term exam', 'exam', 70))),
    '50-50': ('Class score 50% + exam 50%', (('Class score', 'class_score', 50), ('End-of-term exam', 'exam', 50))),
    'detailed': ('Exercises, homework, tests, mid-term and exam',
                 (('Class exercises', 'exercise', 10), ('Homework', 'homework', 10), ('Class tests', 'test', 10),
                  ('Mid-term', 'mid_term', 20), ('End-of-term exam', 'exam', 50))),
}


def _visible_sheets(user):
    perms = effective_permissions(user)
    qs = ResultSheet.objects.select_related('subject__class_name', 'subject__teacher__user', 'submitted_by')
    if user.role == 'admin' or perms & {'students.view_all', 'results.publish', 'grading.manage'}:
        return qs
    if 'results.approve' in perms or 'students.view_section' in perms:
        return qs.filter(subject__class_name__section__in=sections_for(user))
    if user.role == 'teacher':
        return qs.filter(subject__teacher__user=user)
    return qs.none()


# ── Results list ──────────────────────────────────────────
@login_required
def results_list(request):
    user = request.user
    if user.role in ('student', 'parent', 'accountant'):
        raise PermissionDenied
    qs = _visible_sheets(user)
    f = {k: request.GET.get(k, '').strip() for k in ('status', 'term', 'session', 'class')}
    status = f['status'] or ('submitted' if has_any(user, 'results.approve') else '')
    if status in dict(ResultSheet.STATUSES):
        qs = qs.filter(status=status)
    if f['term'] in dict(Grade.TERMS):
        qs = qs.filter(term=f['term'])
    if f['session']:
        qs = qs.filter(session=f['session'])
    if f['class'].isdigit():
        qs = qs.filter(subject__class_name_id=f['class'])
    if request.method == 'POST' and request.POST.get('action') == 'publish_selected':
        done, failed = 0, []
        for sheet in qs.filter(pk__in=request.POST.getlist('sheet'), status=ResultSheet.APPROVED):
            try:
                results.publish(sheet, user, request.POST.get('note', ''))
                audit(request, 'Published results', str(sheet))
                done += 1
            except (ValidationError, PermissionDenied) as e:
                failed.append(f"{sheet}: {' '.join(getattr(e, 'messages', ['not allowed']))}")
        if done:
            messages.success(request, f"{done} result sheet(s) published. Students and parents can see them now.")
        for msg in failed[:5]:
            messages.error(request, msg)
        return redirect(request.get_full_path())
    counts = dict(_visible_sheets(user).values_list('status').annotate(n=Count('pk')))
    page = Paginator(qs.order_by('-session', 'term', 'subject__class_name__grade_level', 'subject__name'), 40).get_page(request.GET.get('page'))
    return render(request, 'results/list.html', {
        'page': page, 'f': f, 'status': status, 'statuses': ResultSheet.STATUSES, 'terms': Grade.TERMS,
        'counts': counts, 'classes': Class.objects.all(),
        'sessions': ResultSheet.objects.values_list('session', flat=True).distinct().order_by('-session'),
        'can_publish': results.can_publish(user),
    })


# ── One result sheet ──────────────────────────────────────
@login_required
def result_sheet(request, pk):
    user = request.user
    sheet = get_object_or_404(_visible_sheets(user), pk=pk)
    subject, klass = sheet.subject, sheet.subject.class_name
    if request.method == 'POST':
        action, note = request.POST.get('action'), request.POST.get('note', '').strip()
        steps = {'submit': (results.submit, 'Submitted results', 'Results sent for approval.'),
                 'approve': (results.approve, 'Approved results', 'Results approved.'),
                 'publish': (results.publish, 'Published results', 'Results published. Students and parents can see them now.')}
        try:
            if action in steps:
                fn, label, msg = steps[action]
                fn(sheet, user, note)
            elif action in ('return', 'reopen'):
                was = sheet.get_status_display()
                results.return_to_draft(sheet, user, note)
                label, msg = ('Returned results' if action == 'return' else 'Reopened results'), \
                    f"Results moved from {was.lower()} back to draft."
            else:
                raise ValidationError('Unknown action.')
            audit(request, label, f"{sheet}{' · ' + note if note else ''}", 'warning' if action == 'reopen' else 'info')
            messages.success(request, msg)
        except PermissionDenied:
            messages.error(request, "You aren't allowed to do that for these results.")
        except ValidationError as e:
            messages.error(request, ' '.join(e.messages))
        return redirect('result_sheet', pk=sheet.pk)

    comps = results.components_for(klass.section)
    marks = Grade.objects.filter(subject=subject, session=sheet.session, term=sheet.term)
    term_marks = marks.filter(assessment_type='term').select_related('student__user').order_by('-score')
    stats = term_marks.aggregate(avg=Avg('score'), hi=Max('score'), lo=Min('score'), n=Count('pk'))
    distribution = list(term_marks.values('grade_letter').annotate(n=Count('pk')).order_by('grade_letter'))
    comp_stats = []
    for c in comps:
        agg = marks.filter(component=c).aggregate(avg=Avg('score'), n=Count('pk'))
        comp_stats.append((c, agg))
    per_student = {}
    for g in marks.filter(component__isnull=False):
        per_student.setdefault(g.student_id, {})[g.component_id] = g
    rows = [(g, [per_student.get(g.student_id, {}).get(c.pk) for c in comps]) for g in term_marks]
    if request.GET.get('export') == 'csv':
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = f'attachment; filename="results-{subject.pk}-{sheet.session}-{sheet.term}.csv"'
        w = csv.writer(resp)
        w.writerow(['Subject', str(subject), 'Class', str(klass), 'Term', sheet.get_term_display(), 'Year', sheet.session,
                    'Status', sheet.get_status_display()])
        w.writerow(['Position', 'Student', 'Admission No.'] + [f"{c.name} (/{c.out_of:g})" for c in comps] + ['Term %', 'Grade', 'Remarks'])
        for i, (g, cells) in enumerate(rows, 1):
            w.writerow([i, g.student.user.display_name, g.student.admission_number] +
                       [f"{cell.raw_score:g}" if cell and cell.raw_score is not None else '' for cell in cells] +
                       [f"{g.score:g}", g.grade_letter, g.remarks])
        return resp
    return render(request, 'results/sheet.html', {
        'sheet': sheet, 'subject': subject, 'klass': klass, 'comps': comps, 'rows': rows, 'stats': stats,
        'distribution': distribution, 'comp_stats': comp_stats,
        'events': sheet.events.select_related('by')[:30],
        'changes': GradeChange.objects.filter(grade__subject=subject, grade__session=sheet.session,
                                              grade__term=sheet.term).select_related('grade__student__user', 'changed_by')[:50],
        'weights_problem': results.weights_problem(comps),
        'can': {'enter': results.can_enter(user, subject), 'approve': results.can_approve(user, sheet),
                'publish': results.can_publish(user, sheet)},
    })


# ── Grading set-up ────────────────────────────────────────
class ComponentForm(forms.ModelForm):
    class Meta:
        model = AssessmentComponent
        fields = ['name', 'kind', 'section', 'weight', 'out_of', 'counts_to_term', 'order', 'is_active']


def parse_bands(text):
    """Lines of "min score, letter, remark". Must include a band starting at 0."""
    bands, letters, mins = [], set(), set()
    for n, line in enumerate((text or '').splitlines(), 1):
        if not line.strip():
            continue
        parts = [p.strip() for p in line.split(',')]
        if len(parts) < 2:
            raise ValidationError(f"Line {n}: write the lowest score, then the letter, e.g. 80, A.")
        try:
            minimum = Decimal(parts[0])
        except InvalidOperation:
            raise ValidationError(f"Line {n}: {parts[0]!r} isn't a number.")
        letter, remark = parts[1][:4], ', '.join(parts[2:])[:40]
        if not (0 <= minimum <= 100) or not letter:
            raise ValidationError(f"Line {n}: the score must be 0–100 and the letter can't be empty.")
        if minimum in mins or letter in letters:
            raise ValidationError(f"Line {n}: each score and each letter can only be used once.")
        mins.add(minimum); letters.add(letter)
        bands.append((minimum, letter, remark))
    if not bands or Decimal('0') not in mins:
        raise ValidationError('Add a band that starts at 0, so every score gets a letter.')
    return sorted(bands, reverse=True)


@permission_required('grading.manage')
def grading_setup(request):
    sections = [('', 'Every section')] + list(structure.SECTIONS)
    if request.method == 'POST':
        action, section = request.POST.get('action'), request.POST.get('section', '')
        if section not in dict(sections):
            raise PermissionDenied
        try:
            with transaction.atomic():
                if action == 'scale':
                    preset = request.POST.get('preset')
                    if preset in SCALE_PRESETS:
                        name, raw = SCALE_PRESETS[preset]
                        bands = [(Decimal(m), l, r) for m, l, r in raw]
                    else:
                        name, bands = request.POST.get('name', '').strip() or 'Grading scale', parse_bands(request.POST.get('bands'))
                    scale, _ = GradingScale.objects.get_or_create(section=section, defaults={'name': name})
                    before = [[float(b.min_score), b.letter] for b in scale.bands.all()]
                    scale.name, scale.updated_by = name, request.user
                    scale.save()
                    scale.bands.all().delete()
                    GradeBand.objects.bulk_create([GradeBand(scale=scale, school_id=scale.school_id, min_score=m,
                                                             letter=l, remark=r) for m, l, r in bands])
                    audit(request, 'Changed grading scale', f"{dict(sections)[section]} · {name}", 'warning',
                          changes={'bands': (before, [[float(m), l] for m, l, _ in bands])})
                    messages.success(request, 'Grading scale saved. It applies to marks saved from now on; '
                                     'published results keep their letters.')
                elif action == 'scale_remove':
                    GradingScale.objects.filter(section=section).delete()
                    audit(request, 'Removed grading scale', dict(sections)[section], 'warning')
                    messages.success(request, 'Scale removed. That section now uses the school-wide or built-in scale.')
                elif action == 'weights_preset':
                    preset = WEIGHT_PRESETS.get(request.POST.get('preset'))
                    if not preset:
                        raise ValidationError('Pick a starting point.')
                    existing = AssessmentComponent.objects.filter(section=section)
                    if existing.filter(marks__isnull=False).exists():
                        raise ValidationError('Marks are already recorded against these assessments. Edit them one by one instead.')
                    existing.delete()
                    for order, (name, kind, weight) in enumerate(preset[1]):
                        AssessmentComponent.objects.create(section=section, name=name, kind=kind, weight=weight,
                                                           out_of=100, order=order)
                    audit(request, 'Set assessment weights', f"{dict(sections)[section]} · {preset[0]}", 'warning')
                    messages.success(request, 'Assessments set up. Change "marked out of" to match how you mark.')
        except ValidationError as e:
            messages.error(request, ' '.join(e.messages))
        return redirect('grading_setup')
    scales = {s.section: s for s in GradingScale.objects.prefetch_related('bands')}
    rows = []
    for code, label in sections:
        comps = list(AssessmentComponent.objects.filter(section=code).order_by('order', 'pk'))
        active = [c for c in comps if c.is_active]
        rows.append({'code': code, 'label': label, 'comps': comps, 'scale': scales.get(code),
                     'total': results.weight_total(active), 'problem': results.weights_problem(active) if active else None,
                     'bands': GradingScale.bands_for(request.user.school_id, code)})
    return render(request, 'results/grading_setup.html', {
        'rows': rows, 'scale_presets': SCALE_PRESETS, 'weight_presets': WEIGHT_PRESETS,
    })


@permission_required('grading.manage')
def component_form(request, pk=None):
    comp = get_object_or_404(AssessmentComponent, pk=pk) if pk else None
    used = bool(comp and comp.marks.exists())
    form = ComponentForm(request.POST or None, instance=comp, initial={'section': request.GET.get('section', '')})
    if used:
        for name in ('kind', 'section', 'out_of'):
            form.fields[name].disabled = True
            form.fields[name].help_text = 'Marks are recorded against this, so it can\'t change.'
    if request.method == 'POST' and form.is_valid():
        before = {f: getattr(comp, f) for f in form.changed_data} if comp else {}
        with transaction.atomic():
            obj = form.save()
            audit(request, 'Changed assessment' if comp else 'Added assessment', str(obj), 'warning',
                  changes={f: (before.get(f), getattr(obj, f)) for f in form.changed_data})
        messages.success(request, 'Assessment saved. Draft results use it the next time they are saved or submitted.')
        return redirect('grading_setup')
    return render(request, 'record_form.html', {
        'form': form, 'cfg': {'singular': 'assessment', 'title': 'Grading set-up'}, 'kind': 'grading',
        'title': 'Edit assessment' if comp else 'Add an assessment', 'cancel_url': reverse('grading_setup'),
        'intro': 'The weights of the assessments that count must add up to 100% for each section before results can be published.',
    })


@permission_required('grading.manage')
def component_delete(request, pk):
    comp = get_object_or_404(AssessmentComponent, pk=pk)
    if request.method == 'POST':
        if comp.marks.exists():
            comp.is_active = False
            comp.save(update_fields=['is_active'])
            messages.success(request, f"{comp.name} turned off. Marks already recorded against it are kept.")
        else:
            comp.delete()
            messages.success(request, f"{comp.name} removed.")
        audit(request, 'Removed assessment', str(comp), 'warning')
    return redirect('grading_setup')


# ── Term report (broadsheet) ──────────────────────────────
@login_required
def term_report(request):
    user = request.user
    if not (user.role == 'admin' or has_any(user, 'reports.academic', 'results.approve', 'results.publish')):
        raise PermissionDenied
    classes = Class.objects.all()
    if user.role != 'admin' and not has_any(user, 'students.view_all', 'results.publish'):
        classes = classes.filter(section__in=sections_for(user))
    klass = classes.filter(pk=request.GET.get('class') or 0).first() or classes.first()
    term = request.GET.get('term') if request.GET.get('term') in dict(Grade.TERMS) else None
    from .views import class_students, current_session_name, current_term
    term = term or current_term()
    session = request.GET.get('session') or (klass.academic_session.name if klass and klass.academic_session_id
                                             else current_session_name() or '')
    subjects, table, sheets = [], [], {}
    if klass:
        subjects = list(Subject.objects.filter(class_name=klass).order_by('name'))
        sheets = {s.subject_id: s for s in ResultSheet.objects.filter(subject__in=subjects, session=session, term=term)}
        grades = {}
        for g in Grade.objects.filter(subject__in=subjects, session=session, term=term, assessment_type='term'):
            grades[(g.student_id, g.subject_id)] = g
        for st in class_students(klass).select_related('user'):
            cells = [grades.get((st.pk, s.pk)) for s in subjects]
            scores = [c.score for c in cells if c]
            avg = (sum(scores) / len(scores)).quantize(Decimal('0.01')) if scores else None
            table.append({'student': st, 'cells': cells, 'avg': avg, 'count': len(scores)})
        ranked = sorted([r for r in table if r['avg'] is not None], key=lambda r: -r['avg'])
        prev, pos = None, 0
        for i, r in enumerate(ranked, 1):          # equal averages share a position
            if r['avg'] != prev:
                pos, prev = i, r['avg']
            r['position'] = pos
        table.sort(key=lambda r: (r.get('position') or 10 ** 6, r['student'].user.last_name))
    if request.GET.get('export') == 'csv' and klass:
        resp = HttpResponse(content_type='text/csv')
        resp['Content-Disposition'] = f'attachment; filename="term-report-{klass.pk}-{session}-{term}.csv"'
        w = csv.writer(resp)
        w.writerow(['Class', str(klass), 'Term', dict(Grade.TERMS)[term], 'Year', session])
        w.writerow(['Position', 'Student', 'Admission No.'] + [s.name for s in subjects] + ['Average'])
        for r in table:
            w.writerow([r.get('position', ''), r['student'].user.display_name, r['student'].admission_number] +
                       [f"{c.score:g}" if c else '' for c in r['cells']] + [r['avg'] if r['avg'] is not None else ''])
        return resp
    return render(request, 'results/term_report.html', {
        'classes': classes, 'klass': klass, 'term': term, 'terms': Grade.TERMS, 'session': session,
        'subjects': [(s, sheets.get(s.pk)) for s in subjects], 'table': table,
        'sessions': ResultSheet.objects.values_list('session', flat=True).distinct().order_by('-session'),
    })
