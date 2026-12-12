"""Indicative browsing prices. The order ledger stays in TZS."""
import json
import math
from datetime import date
from urllib.request import urlopen

from django.core.cache import cache
from django.utils import timezone

CODES = ('KES', 'UGX', 'RWF', 'BIF', 'CDF', 'SSP', 'SOS', 'ETB')
SOURCES = (
    'https://latest.currency-api.pages.dev/v1/currencies/tzs.json',
    'https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/tzs.json',
)


def read_rates():
    for source in SOURCES:
        try:
            with urlopen(source, timeout=3) as response:
                data = json.loads(response.read(65536))
            age = (timezone.localdate() - date.fromisoformat(data['date'])).days
            if not -1 <= age <= 7 or data['tzs']['tzs'] != 1:
                continue
            rates = {code: float(data['tzs'][code.lower()]) for code in CODES}
            if all(math.isfinite(rate) and rate > 0 for rate in rates.values()):
                return {'date': data['date'], 'per_tzs': rates}
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            continue
    return None


def regional_rates():
    # One shared daily fetch across users, with a short backoff on failure.
    key = 'chapuu:east-africa:rates:v1'
    if cache.add(key + ':refresh', True, timeout=60):
        data = read_rates()
        if data:
            cache.set(key, data, timeout=7 * 86400)
        cache.set(key + ':refresh', True, timeout=86400 if data else 900)
    data = cache.get(key)
    if data and (timezone.localdate() - date.fromisoformat(data['date'])).days <= 7:
        return data
    return {'date': None, 'per_tzs': {}}
