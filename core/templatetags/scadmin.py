from decimal import Decimal, InvalidOperation
from django import template
from django.utils.html import format_html

register = template.Library()


@register.filter
def money(value, symbol=''):
    """{{ amount|money:currency_symbol }} -> 'GH₵ 1,200.00'"""
    try:
        amount = Decimal(str(value or 0))
    except (InvalidOperation, ValueError):
        return value
    sign = '-' if amount < 0 else ''
    return f"{sign}{symbol}{abs(amount):,.2f}"


@register.simple_tag
def icon(name, extra=''):
    """{% icon 'home' %} -> an inline SVG icon from the sprite in base.html"""
    return format_html('<svg class="i {}" aria-hidden="true"><use href="#i-{}"></use></svg>', extra, name)


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None


@register.filter
def pct_class(value):
    """green / amber / red badge colour for a percentage"""
    if value is None or value == '':
        return 'muted'
    value = float(value)
    return 'green' if value >= 70 else 'amber' if value >= 50 else 'red'


@register.filter
def grade_class(letter):
    return {'A+': 'green', 'A': 'green', 'B': 'blue', 'C': 'gold', 'D': 'amber'}.get(letter, 'red')


@register.filter
def keylabel(value):
    """card_found -> Card found"""
    return str(value).replace('_', ' ').capitalize()


@register.filter
def split_pairs(value):
    """"1:School,2:Plan" -> [(1, 'School'), (2, 'Plan')] for small step lists in templates."""
    out = []
    for part in value.split(','):
        n, label = part.split(':', 1)
        out.append((int(n), label))
    return out


@register.filter
def get_plan(plans, value):
    """Find the plan behind a radio button's value."""
    value = str(getattr(value, 'value', value))
    for plan in plans:
        if str(plan.pk) == value:
            return plan
    return None


@register.filter
def can_do(user, code):
    """{% if request.user|can_do:'students.view_all' %}: a school permission check."""
    return bool(getattr(user, 'is_authenticated', False)) and user.can(code)
