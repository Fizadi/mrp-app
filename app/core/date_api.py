# app/core/date_api.py
"""Small, session-aware date formatting API used by the global JS converter."""
import re

from flask import Blueprint, jsonify, request
from flask_login import login_required

from app.core.date_helpers import format_date

date_utils_bp = Blueprint('date_utils_api', __name__, url_prefix='/api/utils')


def _normalize_key(raw):
    """Return an 8-digit Gregorian DateKey, or None if not a safe candidate."""
    if raw is None:
        return None
    s = re.sub(r'\D', '', str(raw))
    if len(s) != 8:
        return None
    if not s.startswith(('19', '20', '21')):
        # Already Persian (14xx) or not a Gregorian year we handle.
        return None
    try:
        int(s)
    except (TypeError, ValueError):
        return None
    return s


@date_utils_bp.route('/format-date', methods=['GET'])
@login_required
def format_one_date():
    raw = request.args.get('key', '')
    key = _normalize_key(raw)
    if not key:
        return jsonify({'key': raw, 'formatted': raw})
    return jsonify({'key': raw, 'formatted': format_date(int(key))})


@date_utils_bp.route('/format-dates', methods=['POST'])
@login_required
def format_many_dates():
    payload = request.get_json(silent=True) or {}
    keys = payload.get('keys') or []
    if not isinstance(keys, list):
        return jsonify({'error': 'keys must be a list'}), 400

    result = {}
    for raw in keys[:500]:
        raw_str = str(raw)
        key = _normalize_key(raw_str)
        result[raw_str] = format_date(int(key)) if key else raw_str
    return jsonify(result)
