# app/core/context_processors.py
import re
import threading
import time
from urllib.parse import urlparse
from flask import session
from flask_login import current_user
from datetime import datetime
from app.core.database import get_db_connection


print("🔄 Loading context_processors.py...")


# ============================================================
# INDUSTRY_DATA — kept as a legacy fallback only.
# New code paths should read tenant info from t_Tenants.
# ============================================================
INDUSTRY_DATA = {
    'valve': {
        'name': 'Valve Manufacturing (ETO)',
        'name_fa': 'تولید شیرآلات (ETO)',
        'icon': 'fa-industry',
        'description': 'ETO - Engineering to Order',
        'scenario': 'ETO',
        'sample_company': 'Precision Valve Co.'
    },
    'furniture': {
        'name': 'Furniture Manufacturing (CTO)',
        'name_fa': 'تولید مبلمان (CTO)',
        'icon': 'fa-chair',
        'description': 'CTO - Configure to Order',
        'scenario': 'CTO',
        'sample_company': 'Modern Furniture MFR'
    },
    'jobshop': {
        'name': 'Job Shop (MTO)',
        'name_fa': 'کارگاه سفارشی (MTO)',
        'icon': 'fa-tools',
        'description': 'MTO - Make to Order',
        'scenario': 'MTO',
        'sample_company': 'Heavy Machining Inc.'
    },
    'gauge': {
        'name': 'Gauge Manufacturing (MTS)',
        'name_fa': 'تولید گیج (MTS)',
        'icon': 'fa-ruler',
        'description': 'MTS - Make to Stock',
        'scenario': 'MTS',
        'sample_company': 'ProbeTech Industries'
    },
    'paint': {
        'name': 'Paint Manufacturing (MTS/CTO)',
        'name_fa': 'تولید رنگ (MTS/CTO)',
        'icon': 'fa-paint-roller',
        'description': 'MTS/CTO - Paint and Coatings Manufacturing',
        'scenario': 'MTS',
        'sample_company': 'Pars Alborz Poushesh Co.'
    },
    'elec': {
        'name': 'Electrical Industry (EPC / MTO / MTS)',
        'name_fa': 'صنعت برق (EPC / MTO / MTS)',
        'icon': 'fa-bolt',
        'description': 'Substations, switchgear, transformers, solar PV EPC',
        'scenario': 'ETO',
        'sample_company': 'VoltGrid Engineering Co.'
    },
    'personal': {
        'name': 'Personal Sales / Taraz Tamin',
        'name_fa': 'فروش شخصی / تراز تأمین',
        'icon': 'fa-user-tie',
        'description': 'Personal CRM for Taraz Tamin business development',
        'scenario': 'CTO',
        'sample_company': 'Taraz Tamin',
    },
    # §F1: added for Tenant 9 (solar.admin) so the header/industry fallback
    # resolves to "Solar Energy Co." instead of "Precision Valve Co."
    'solar': {
        'name': 'Solar Energy (EPC / MTO)',
        'name_fa': 'انرژی خورشیدی (EPC / MTO)',
        'icon': 'fa-solar-panel',
        'description': 'Solar PV EPC, inverters, panels, installation services',
        'scenario': 'ETO',
        'sample_company': 'Solar Energy Co.'
    }
}


# ============================================================
# TENANT BRANDING HELPERS
# ------------------------------------------------------------
# Pre-login pages use the platform brand (TenantID 0). After login
# the brand follows session['tenant_id'], so a Super Admin who
# switches tenant sees that tenant's brand.
# ============================================================
PLATFORM_BRAND_NAME = 'Taraz Tamin'
DEFAULT_BRAND_COLOR = '#2c3e50'
_HEX_COLOR_RE = re.compile(r'^#[0-9a-fA-F]{6}$')
_DARK_TEXT = '#212529'   # Bootstrap body text colour


def is_valid_hex_color(value):
    """True for '#RRGGBB'. Used both here and by the admin form."""
    return bool(value) and bool(_HEX_COLOR_RE.match(str(value).strip()))


def normalize_website_url(value):
    """
    Return a safe absolute http(s) URL, or None.

    Accepts 'sheedsun.com' (adds https://) as well as full URLs. Rejects other
    schemes (javascript:, data:, ...), spaces, quotes/angle brackets, user-info
    ('user@host') and hosts without a dot. Used on save (admin page) and again on render, so a
    value written straight into the database can never become an unsafe link.
    """
    value = (value or '').strip()
    if not value or len(value) > 500 or any(ch.isspace() for ch in value):
        return None
    if any(ch in value for ch in '\\"\'<>`'):
        return None
    if '://' not in value:
        value = 'https://' + value
    try:
        parts = urlparse(value)
        host = parts.hostname
        parts.port  # raises ValueError on a malformed port
    except ValueError:
        return None
    if parts.scheme.lower() not in ('http', 'https') or not host or '.' not in host:
        return None
    if '@' in parts.netloc:
        return None
    return value


def website_label(url):
    """'https://www.sheedsun.com/path' -> 'sheedsun.com' (for the link text)."""
    host = urlparse(url).hostname or ''
    return host[4:] if host.startswith('www.') else host


def _hex_to_rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


def _rgb_to_hex(rgb):
    return '#%02x%02x%02x' % tuple(max(0, min(255, int(c))) for c in rgb)


def _luminance(rgb):
    """WCAG 2.x relative luminance."""
    def chan(c):
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (chan(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(lum_a, lum_b):
    hi, lo = max(lum_a, lum_b), min(lum_a, lum_b)
    return (hi + 0.05) / (lo + 0.05)


def build_brand_palette(color):
    """
    Turn one tenant colour into the four values the UI needs.

    primary    - the tenant colour itself (buttons, badges)
    on_primary - text colour with the best contrast on `primary`
    dark       - primary darkened until white text reaches WCAG AA (4.5:1);
                 used for the sidebar and card/modal headers, which always
                 carry white text
    darker     - second stop for the sidebar gradient

    An invalid or missing colour falls back to DEFAULT_BRAND_COLOR, so the
    value is always safe to write into a <style> block.
    """
    color = (color or '').strip()
    if not is_valid_hex_color(color):
        color = DEFAULT_BRAND_COLOR
    color = color.lower()

    rgb = _hex_to_rgb(color)
    lum = _luminance(rgb)

    dark_lum = _luminance(_hex_to_rgb(_DARK_TEXT))
    on_primary = '#ffffff' if _contrast(lum, 1.0) >= _contrast(lum, dark_lum) else _DARK_TEXT

    factor = 1.0
    dark_rgb = rgb
    while _contrast(_luminance(dark_rgb), 1.0) < 4.5 and factor > 0.2:
        factor -= 0.05
        dark_rgb = tuple(c * factor for c in rgb)

    return {
        'primary': color,
        'on_primary': on_primary,
        'dark': _rgb_to_hex(dark_rgb),
        'darker': _rgb_to_hex(tuple(c * 0.8 for c in dark_rgb)),
    }


def _display_company_name(info, lang):
    """Three-level fallback from PROJECT_CONTEXT 4.5 (localized -> English)."""
    english = (info.get('CompanyName') or '').strip()
    local = (info.get('CompanyNameLocal') or '').strip()
    return (local or english) if lang == 'fa' else (english or local)


def _is_logged_in():
    try:
        return bool(current_user.is_authenticated)
    except Exception:
        return False


def _brand_fallback(tenant_id):
    return {
        'TenantID': tenant_id,
        'CompanyName': PLATFORM_BRAND_NAME,
        'CompanyNameLocal': None,
        'LogoURL': None,
        'PrimaryColor': DEFAULT_BRAND_COLOR,
        'IsActive': True,
        'WebsiteURL': None,
    }


# ============================================================
# SMALL IN-PROCESS CACHE (tenant brand + enabled modules)
# ------------------------------------------------------------
# Every page render used to open two NEW SQL Server connections just to read
# data that almost never changes. Logging in to SQL Server Express can take
# hundreds of milliseconds (seconds after idle), so this is cached for
# _TENANT_CACHE_TTL seconds per tenant.
#
# - Saving Admin > Tenant Branding clears the cache at once (this process).
# - Changes made directly in SQL (e.g. t_TenantModules) show up within the TTL.
# - With several worker processes each has its own cache, so a change can take
#   up to the TTL to appear in the others.
# - Failures and empty results are never cached.
# ============================================================
_TENANT_CACHE_TTL = 60          # seconds
_SLOW_QUERY_LOG_SECONDS = 0.25  # print a warning when a lookup takes longer
_tenant_cache = {}
_tenant_cache_lock = threading.Lock()


def _cache_get(key):
    with _tenant_cache_lock:
        item = _tenant_cache.get(key)
    if item and item[0] > time.monotonic():
        return item[1]
    return None


def _cache_put(key, value):
    with _tenant_cache_lock:
        _tenant_cache[key] = (time.monotonic() + _TENANT_CACHE_TTL, value)


def clear_tenant_cache(tenant_id=None):
    """Drop cached tenant data (one tenant, or everything when tenant_id is None)."""
    with _tenant_cache_lock:
        if tenant_id is None:
            _tenant_cache.clear()
        else:
            for key in [k for k in _tenant_cache if k[1] == tenant_id]:
                del _tenant_cache[key]


def _timed(label, tenant_id, func):
    started = time.perf_counter()
    try:
        return func(tenant_id)
    finally:
        elapsed = time.perf_counter() - started
        if elapsed > _SLOW_QUERY_LOG_SECONDS:
            print(f"⏱ SLOW: {label} for tenant {tenant_id} took {elapsed * 1000:.0f} ms")


def _load_tenant_modules(tenant_id):
    """Cached wrapper; see _query_tenant_modules for the rules."""
    if tenant_id == 0:
        return _query_tenant_modules(tenant_id)
    key = ('modules', tenant_id)
    cached = _cache_get(key)
    if cached is not None:
        return list(cached)
    modules = _timed('t_TenantModules lookup', tenant_id, _query_tenant_modules)
    if modules:
        _cache_put(key, list(modules))
    return modules


def _query_tenant_modules(tenant_id):
    """
    Return a list of enabled module codes for the given tenant.

    - Tenant 0 (Super Admin) sees ALL modules.
    - Other tenants see only their enabled modules from t_TenantModules.
    - Codes are normalized to lowercase so that sidebar checks like
      `{% if 'crm' in tenant_modules %}` work regardless of how they
      were seeded (case-insensitive).
    """
    if tenant_id == 0:
        # Super Admin — always sees everything
        return ['crm', 'projects', 'manufacturing', 'quality',
                'supply_chain', 'finance', 'engineering']

    conn = get_db_connection(use_teardown=False)
    if not conn:
        return []

    try:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT ModuleCode FROM t_TenantModules WHERE TenantID = ? AND IsEnabled = 1",
            (tenant_id,)
        )
        rows = cursor.fetchall()
        # Normalize to lowercase for the sidebar Jinja checks.
        # Also tolerate the 'supplychain' (no underscore) variant that
        # provision_tenant() writes vs the 'supply_chain' used by the sidebar.
        out = []
        for row in rows:
            code = (row[0] or '').strip().lower()
            if code == 'supplychain':
                code = 'supply_chain'
            if code:
                out.append(code)
        return out
    except Exception as e:
        print(f"Error loading tenant modules for tenant {tenant_id}: {e}")
        return []
    finally:
        conn.close()


def inject_industry_context():
    """
    Inject tenant-related variables into all templates.

    Primary source of truth is t_Tenants (TenantID → CompanyName, LogoURL,
    PrimaryColor, IsActive) plus t_TenantModules (enabled module codes).

    Legacy industry fields are still exposed for backward compatibility
    so existing templates that reference them keep working.
    """
    print("🔄 inject_industry_context called")

    # 1. Tenant (data scoping) and brand (what the user sees)
    tenant_id = session.get('tenant_id', 1)
    brand_tenant_id = tenant_id if _is_logged_in() else 0
    company_info = get_company_info(brand_tenant_id) or _brand_fallback(brand_tenant_id)

    # 2. Calendar / lang
    calendar = session.get('calendar', 'gregorian')
    lang = session.get('lang', 'en')

    # 3. Legacy industry fields
    industry = session.get('demo_industry', 'valve')
    data = INDUSTRY_DATA.get(industry, INDUSTRY_DATA['valve'])

    industries = []
    for code, info in INDUSTRY_DATA.items():
        industries.append({
            'code': code,
            'name': info['name'],
            'icon': info['icon'],
            'scenario': info['scenario']
        })

    # 3b. Branding
    palette = build_brand_palette(company_info.get('PrimaryColor'))
    brand_name = _display_company_name(company_info, lang) or PLATFORM_BRAND_NAME
    website = normalize_website_url(company_info.get('WebsiteURL'))

    # 4. Enabled modules
    tenant_modules = _load_tenant_modules(tenant_id)

    print(f"📋 Tenant ID from session: {tenant_id}")
    print(f"📋 Company from t_Tenants: {company_info}")
    print(f"📋 Enabled modules: {tenant_modules}")
    print(f"📋 Legacy industry from session: {industry}")
    print(f"📋 Language from session: {lang}")
    print(f"📋 Calendar from session: {calendar}")

    # 5. Return context
    return {
        # ---- TENANT (primary) ----
        'tenant_id': tenant_id,
        'company': company_info,
        'tenant_company_name': brand_name,
        'tenant_logo_url': company_info.get('LogoURL') or None,
        'tenant_website_url': website,
        'tenant_website_label': website_label(website) if website else None,
        'tenant_primary_color': palette['primary'],
        'tenant_on_primary_color': palette['on_primary'],
        'tenant_primary_dark': palette['dark'],
        'tenant_primary_darker': palette['darker'],
        'tenant_modules': tenant_modules,
        'current_calendar': calendar,

        # ---- LEGACY industry context (backward compat) ----
        'demo_industry': industry,
        'industry_display': data['name'],
        'industry_icon': data['icon'],
        'industry_description': data['description'],
        'industry_scenario': data['scenario'],
        'sample_company': data['sample_company'],
        'industries': industries,
    }


def get_company_info(tenant_id):
    """Cached wrapper around _query_company_info (see the cache notes above)."""
    key = ('company', tenant_id)
    cached = _cache_get(key)
    if cached is not None:
        return dict(cached)
    info = _timed('t_Tenants lookup', tenant_id, _query_company_info)
    if info:
        _cache_put(key, dict(info))
    return info


def _query_company_info(tenant_id):
    """
    Fetch tenant details from the master t_Tenants table.

    Uses pyodbc cursor execution because get_db_connection returns a raw
    pyodbc connection here. See PROJECT CONTEXT §5.2 — if get_db_connection
    is ever refactored to return a SQLAlchemy-wrapped connection, this
    function must switch to conn.execute(text(...), {...}) with named
    parameters.

    CompanyNameLocal and WebsiteURL come from sql/2026_11_tenant_branding.sql.
    If that script has not been run yet, the query falls back to the original
    columns so the app keeps working (without those two fields).
    """
    conn = get_db_connection(use_teardown=False)
    if not conn:
        return None

    try:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT TenantID, CompanyName, LogoURL, PrimaryColor, IsActive, "
                "CompanyNameLocal, WebsiteURL "
                "FROM t_Tenants WHERE TenantID = ?",
                (tenant_id,)
            )
            has_branding_columns = True
        except Exception as e:
            print(f"t_Tenants branding columns missing (run the migration): {e}")
            cursor.execute(
                "SELECT TenantID, CompanyName, LogoURL, PrimaryColor, IsActive "
                "FROM t_Tenants WHERE TenantID = ?",
                (tenant_id,)
            )
            has_branding_columns = False
        row = cursor.fetchone()

        if row:
            return {
                'TenantID': row[0],
                'CompanyName': row[1],
                'LogoURL': row[2],
                'PrimaryColor': row[3],
                'IsActive': row[4],
                'CompanyNameLocal': row[5] if has_branding_columns else None,
                'WebsiteURL': row[6] if has_branding_columns else None,
            }
    except Exception as e:
        print(f"Error getting company info for tenant {tenant_id}: {e}")
    finally:
        conn.close()

    return None


def inject_current_time():
    """Inject current time for sidebar."""
    return {
        'current_time': datetime.now().strftime('%H:%M:%S')
    }


# Optional: Add a function to inject user info
def inject_user_info():
    """Inject user-related variables into all templates."""
    from flask import session as flask_session
    user_info = {
        'user_id': flask_session.get('user_id'),
        'username': flask_session.get('username'),
        'full_name': flask_session.get('full_name'),
        'roles': flask_session.get('roles', []),
        'tenant_id': flask_session.get('tenant_id'),
    }
    return {
        'current_user_info': user_info
    }


# Optional: Add a function to inject system status
def inject_system_status():
    """Inject system status variables."""
    return {
        'system_status': 'Operational',
        'system_version': '1.0.0'
    }


# Register all context processors in a list for easy registration
CONTEXT_PROCESSORS = [
    inject_industry_context,
    inject_current_time,
    # inject_user_info,  # Uncomment if needed
    # inject_system_status,  # Uncomment if needed
]