# app/core/fx.py
"""Tenant-scoped FX conversion helpers for KPI and list money values.

Rates come from dbo.stg_Rahkaran_CurrencyRate and are looked up per currency,
tenant and as-of date.  IRR is always 1.  A missing rate returns no value
instead of falling back to 1.0, so raw foreign amounts are never displayed as
IRR.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy.sql import text


CLOSED_STATUSES = {
    'closed won',
    'closed lost',
    'won',
    'lost',
    'closed',
    'completed',
    'cancelled',
    'canceled',
}


def today_key():
    return int(datetime.now().strftime('%Y%m%d'))


def to_date_key(value):
    """Best-effort YYYYMMDD integer from a DateKey or ISO date value."""
    if value in (None, ''):
        return None
    digits = ''.join(ch for ch in str(value).strip()[:10] if ch.isdigit())
    if len(digits) >= 8:
        try:
            return int(digits[:8])
        except ValueError:
            return None
    return None


def normalize_currency(value, default='IRR'):
    ccy = str(value).strip().upper() if value is not None else ''
    return ccy or default


def is_closed_status(value):
    return str(value or '').strip().lower() in CLOSED_STATUSES


def get_irr_rate(conn, currency, tenant_id, as_of_key=None, cache=None):
    """Return Decimal RateToIRR for a tenant/currency on or before a date.

    Returns None when the currency is foreign and no tenant-scoped rate exists.
    """
    ccy = normalize_currency(currency, None)
    if not ccy:
        return None
    if ccy == 'IRR':
        return Decimal('1')

    dk = to_date_key(as_of_key) or today_key()
    tid = int(tenant_id or 0)
    key = (ccy, tid, dk)
    if cache is not None and key in cache:
        return cache[key]

    params = {'ccy': ccy, 'dk': dk}
    if tid:
        params['tid'] = tid
        sql = """
            SELECT TOP 1 CAST(RateToIRR AS DECIMAL(18,6)) AS rate
            FROM dbo.stg_Rahkaran_CurrencyRate
            WHERE UPPER(LTRIM(RTRIM(CurrencyRef))) = :ccy
              AND TenantID = :tid
              AND RateDateKey <= :dk
            ORDER BY RateDateKey DESC
        """
    else:
        sql = """
            SELECT TOP 1 CAST(RateToIRR AS DECIMAL(18,6)) AS rate
            FROM dbo.stg_Rahkaran_CurrencyRate
            WHERE UPPER(LTRIM(RTRIM(CurrencyRef))) = :ccy
              AND RateDateKey <= :dk
            ORDER BY RateDateKey DESC, TenantID DESC
        """
    row = conn.execute(text(sql), params).first()
    rate = Decimal(str(row[0])) if row and row[0] is not None else None
    if cache is not None:
        cache[key] = rate
    return rate


def convert_amount(amount, rate):
    """Multiply a native amount by rate; return None if no rate is available."""
    if amount in (None, ''):
        return 0.0
    try:
        val = Decimal(str(amount))
    except (InvalidOperation, TypeError, ValueError):
        return 0.0
    if rate is None:
        return 0.0 if val == 0 else None
    return float(val * Decimal(str(rate)))


def resolve_rate(conn, currency, tenant_id, as_of_key=None, stored_rate=None,
                 default_currency='IRR', cache=None):
    """Resolve effective rate, preferring a stored rate when supplied."""
    ccy = normalize_currency(currency, default_currency)
    if not ccy:
        return None
    if ccy == 'IRR':
        return Decimal('1')
    if stored_rate not in (None, ''):
        try:
            sr = Decimal(str(stored_rate))
        except (InvalidOperation, TypeError, ValueError):
            sr = None
        if sr is not None and sr > 0:
            return sr
    return get_irr_rate(conn, ccy, tenant_id, as_of_key, cache)
