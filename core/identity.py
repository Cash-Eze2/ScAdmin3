"""
Ghana Card verification.

The app never talks to the National Identification Authority (NIA) directly: NIA only
gives that access to institutions under contract. Instead we call a verification
provider that has that access. Pick one with IDV_PROVIDER in .env:

    test   fake results for development (see .env.example for the test numbers)
    dojah  Dojah's Ghana Card lookup: GET /api/v1/gh/kyc/card?id=GHA-...

Every provider returns a Result with a status:
    verified  card found and the name matches the account
    review    card found but something doesn't match -> an admin decides
    rejected  card not found
    pending   the provider couldn't be reached -> the user can try again
The selfie and card photos are always kept so an admin can compare them by eye.
"""
from dataclasses import dataclass, field
import unicodedata

import requests
from django.conf import settings

from .models import IdentityVerification as IV


@dataclass
class Result:
    status: str
    note: str = ''
    checks: dict = field(default_factory=dict)


def _norm(name):
    name = unicodedata.normalize('NFKD', name or '').encode('ascii', 'ignore').decode()
    return ''.join(ch for ch in name.lower() if ch.isalpha())


def names_match(user, first, last):
    """True when the account's first and last name match the card (order and case ignored)."""
    mine = {_norm(user.first_name), _norm(user.last_name)} - {''}
    card = {_norm(p) for p in f"{first or ''} {last or ''}".split()} - {''}
    return bool(mine) and mine <= card


class TestProvider:
    name = 'test'

    def check(self, verification):
        number, user = verification.card_number, verification.user
        if not settings.DEBUG:
            # Never auto-approve fake checks on a live site: a person has to look.
            return Result(IV.REVIEW, 'Automatic checking is not set up yet, so an admin will check this card by hand.',
                          {'automatic_check': False})
        if number == 'GHA-000000000-0':
            return Result(IV.REJECTED, 'Test mode: no card found with that number.', {'card_found': False})
        if number.endswith('-9'):
            return Result(IV.REVIEW, 'Test mode: card found, but the name on the card is different.',
                          {'card_found': True, 'name_match': False})
        return Result(IV.VERIFIED, 'Test mode: card found and the name matches.',
                      {'card_found': True, 'name_match': True})


class DojahProvider:
    name = 'dojah'

    def check(self, verification):
        if not (settings.DOJAH_APP_ID and settings.DOJAH_SECRET_KEY):
            return Result(IV.PENDING, 'Dojah keys are missing in .env.')
        try:
            res = requests.get(
                f"{settings.DOJAH_BASE_URL.rstrip('/')}/api/v1/gh/kyc/card",
                params={'id': verification.card_number},
                headers={'Authorization': settings.DOJAH_SECRET_KEY, 'AppId': settings.DOJAH_APP_ID},
                timeout=20,
            )
        except requests.RequestException:
            return Result(IV.PENDING, 'Could not reach the verification service. Try again shortly.')

        if res.status_code == 404:
            return Result(IV.REJECTED, 'No Ghana Card was found with that number.', {'card_found': False})
        if res.status_code in (424, 429) or res.status_code >= 500:
            return Result(IV.PENDING, 'The verification service is busy. Try again shortly.')
        if res.status_code in (401, 402):
            return Result(IV.PENDING, 'The school\'s verification account needs attention (keys or wallet balance).')
        if res.status_code != 200:
            return Result(IV.PENDING, f'Unexpected reply from the verification service ({res.status_code}).')

        entity = (res.json() or {}).get('entity') or {}
        first = entity.get('first_name') or entity.get('firstname') or entity.get('forenames')
        last = entity.get('last_name') or entity.get('lastname') or entity.get('surname')
        name_ok = names_match(verification.user, first, last)
        checks = {'card_found': True, 'name_match': name_ok}

        dob = entity.get('date_of_birth') or entity.get('dob') or entity.get('birth_date')
        if dob and verification.date_of_birth:
            checks['dob_match'] = str(verification.date_of_birth) in str(dob)

        if name_ok and checks.get('dob_match', True):
            return Result(IV.VERIFIED, 'Card found and details match NIA records.', checks)
        return Result(IV.REVIEW, f'Card found, but details differ (card name: {first or "?"} {last or "?"}).', checks)


PROVIDERS = {'test': TestProvider, 'dojah': DojahProvider}


def run_check(verification):
    provider = PROVIDERS.get(settings.IDV_PROVIDER, TestProvider)()
    result = provider.check(verification)
    verification.provider = provider.name
    verification.status = result.status
    verification.provider_note = result.note[:255]
    verification.checks = result.checks
    verification.save()
    return result
