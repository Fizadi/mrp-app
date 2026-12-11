"""Seed translations for the admin audit-log detail modal.

Idempotent: safe to re-run. Usage::

    python scripts/add_audit_log_translations.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from add_supply_chain_translations import build_connection, upsert  # noqa: E402

TRANSLATIONS = {
    "admin.audit.tenant": ("Tenant", "مستأجر"),
}


def main():
    conn = build_connection()
    cur = conn.cursor()
    count = 0
    try:
        for key, (english, persian) in TRANSLATIONS.items():
            upsert(cur, key, "en", english)
            upsert(cur, key, "fa", persian)
            count += 2
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f"{count} row(s) upserted, {len(TRANSLATIONS)} key(s) checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
