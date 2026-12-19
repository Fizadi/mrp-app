# app/core/translation.py
import logging
import threading
import time

from flask import session, current_app
from sqlalchemy.sql import text

logger = logging.getLogger(__name__)

# ============================================================
# CORE TRANSLATION FUNCTIONS - MULTI-LANGUAGE SUPPORT
# ============================================================

# Translations change rarely, so keep them in-process instead of reading all
# 3,000-4,700 rows from SQL Server on every template render. A short negative
# TTL prevents a DB outage from hammering the server on every request.
_TRANSLATION_CACHE_TTL = 300
_TRANSLATION_ERROR_TTL = 5
_translation_cache = {}  # lang -> (expires_at_monotonic, translations dict)
_translation_cache_lock = threading.Lock()


def clear_translation_cache(lang=None):
    """Drop cached translations (one language, or all when lang is None)."""
    with _translation_cache_lock:
        if lang is None:
            _translation_cache.clear()
        else:
            _translation_cache.pop(lang, None)


def _load_translations_from_db(lang):
    translations = {}
    try:
        engine = current_app.extensions['sqlalchemy'].engine
        with engine.connect() as conn:
            # Use the new schema with translation_key and Language
            rows = conn.execute(
                text("SELECT translation_key, Value FROM t_Translations WHERE Language = :lang"),
                {'lang': lang}
            ).fetchall()

        for row in rows:
            if row and len(row) >= 2:
                key = row[0]
                value = row[1]
                if key and value and str(value).strip():
                    translations[str(key)] = str(value)
        return translations, True
    except Exception as e:
        logger.error("Error loading translations for %s: %s", lang, e)
        return translations, False


def load_translations():
    """Load all translations for the current language (cached per process)."""
    lang = session.get('lang', 'en')
    now = time.monotonic()

    with _translation_cache_lock:
        cached = _translation_cache.get(lang)
    if cached is not None and cached[0] > now:
        return cached[1]

    translations, ok = _load_translations_from_db(lang)
    ttl = _TRANSLATION_CACHE_TTL if ok else _TRANSLATION_ERROR_TTL
    with _translation_cache_lock:
        _translation_cache[lang] = (time.monotonic() + ttl, translations)
    return translations


def get_translation(key, default=None):
    """Generic translation lookup with multi-language support."""
    translations = load_translations()
    value = translations.get(key)
    if value and str(value).strip():
        return str(value)

    # Fallback: return default or key
    return default if default is not None else key


def inject_translations():
    """Make translation helpers available inside templates."""
    lang = session.get('lang', 'en')

    # Simple time formatter fallback
    def format_time_ago(ts):
        return str(ts) if ts else ''

    # Load all translations (cached; one DB read per language per 5 minutes)
    translations = load_translations()

    # CRITICAL: Make sure ALL translations are included in js_translations
    # This includes the status and workflow translations
    all_translations = dict(translations)

    # Also add fallback translations in case the database doesn't have them
    fallbacks = {
        'global.draft': 'Draft',
        'global.released': 'Released',
        'global.in_progress': 'In Progress',
        'global.completed': 'Completed',
        'global.closed': 'Closed',
        'global.hold': 'Hold',
        'global.blocked': 'Blocked',
        'global.canceled': 'Canceled',
        'global.manufacturing': 'Manufacturing',
        'global.subcontract': 'Subcontract',
        'global.repair': 'Repair',
        'global.actions': 'Actions',
        'global.status': 'Status',
        'global.view': 'View',
        'global.edit': 'Edit',
        'global.save': 'Save',
        'global.cancel': 'Cancel',
        'global.delete': 'Delete',
        'global.confirm': 'Confirm',
        'global.start': 'Start',
        'global.complete': 'Complete',
        'global.close': 'Close',
        'global.close_order': 'Close',
        'global.issue': 'Issue',
        'global.receive': 'Receive',
        'global.quality': 'Quality',
        'global.qty': 'Qty',
        'global.release': 'Release',
        'global.resume': 'Resume',
        'global.to_supplier': 'To Supplier',
        'global.search': 'Search',
        'global.loading': 'Loading...',
        'global.no_data': 'No data available',
        'global.error': 'Error',
        'global.success': 'Success',
        'workflow.pending': 'Pending',
        'workflow.approved': 'Approved',
        'workflow.rejected': 'Rejected',
        'workflow.in_progress': 'In Progress',
        'workflow.completed': 'Completed',
        'workflow.escalated': 'Escalated',
        'workflow.not_started': 'Not Started',
    }

    # Add fallbacks only if the translation doesn't exist
    for key, value in fallbacks.items():
        if key not in all_translations or not all_translations[key]:
            all_translations[key] = value

    return {
        'lang': lang,
        'get_translation': get_translation,
        'get_localized': lambda row, eng, loc, lang=None: row.get(eng, '') if row else '',
        'get_product_translation': lambda product, lang=None: product.get('descEnglish', '') if product else '',
        'get_operation_translation': lambda op, lang=None: op.get('Name', '') if op else '',
        'format_time_ago': format_time_ago,
        'js_translations': all_translations
    }


# ============================================================
# ALIASES FOR BACKWARD COMPATIBILITY
# ============================================================
translation = get_translation
localize = lambda row, eng, loc, lang=None: row.get(eng, '') if row else ''
get_localized = localize
get_product_translation = lambda product, lang=None: product.get('descEnglish', '') if product else ''
get_operation_translation = lambda op, lang=None: op.get('Name', '') if op else ''
safe_format_time_ago = lambda ts: str(ts) if ts else ''
load_translations = load_translations
