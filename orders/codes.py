"""Human references are presentation only. Never use them to authorize a handoff."""
import re
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

EAT = ZoneInfo('Africa/Dar_es_Salaam')
MONTHS = 'JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC'.split()


def number(pk):
    # Permute each block of 100,000 using a multiplier coprime to the
    # block size. No counter, extra write, collisions or checkout retries.
    block, offset = divmod(pk, 100_000)
    return block * 100_000 + (7919 * offset + 84920) % 100_000


def order_code(pk, created_at):
    day = created_at.astimezone(EAT)
    return f'CHP-{day.day:02d}{MONTHS[day.month - 1]}{day.year % 100:02d}-{number(pk):05d}'


def code_filter(query):
    """Match an exact code through the existing primary-key index."""
    match = re.fullmatch(r'CHP-([0-9]{2})([A-Z]{3})([0-9]{2})-([0-9]{5,19})', query.strip().lstrip('#').upper())
    if not match:
        return None
    d, m, y, digits = match.groups()
    block, offset = divmod(int(digits), 100_000)
    pk = block * 100_000 + (offset - 84920) * pow(7919, -1, 100_000) % 100_000
    if pk < 1 or pk > 2**63 - 1 or digits != f'{number(pk):05d}':
        return None
    try:
        day = date(2000 + int(y), MONTHS.index(m) + 1, int(d))
    except ValueError:
        return None
    start = datetime.combine(day, time.min, tzinfo=EAT)
    return dict(pk=pk, created_at__gte=start, created_at__lt=start + timedelta(days=1))


def identify(row, prefix=''):
    row[prefix + 'code'] = order_code(row[prefix + 'id'], row.pop('_ordered_at'))
    row[prefix + 'public_id'] = str(row[prefix + 'public_id'])
    return row
