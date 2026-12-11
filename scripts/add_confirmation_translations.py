"""Seed en/fa confirmation prompts for destructive actions.

These keys back the ``confirm()`` dialogs added for quote rejection,
user/session deactivation and project-role deactivation.

Idempotent: safe to re-run.

Usage::

    python scripts/add_confirmation_translations.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from add_supply_chain_translations import build_connection, upsert  # noqa: E402

TRANSLATIONS = {
    "crm.quote.confirm_reject": (
        "Reject this quote? This cannot be undone.",
        "این پیش‌فاکتور رد شود؟ این عمل قابل بازگشت نیست.",
    ),
    "crm.quote.confirm_accept": (
        "Mark this quote as accepted? This cannot be undone.",
        "این پیش‌فاکتور به‌عنوان پذیرفته‌شده علامت‌گذاری شود؟ این عمل قابل بازگشت نیست.",
    ),
    "admin.users.confirm_terminate_session": (
        "Terminate this session? The user will be signed out immediately.",
        "این نشست خاتمه یابد؟ کاربر بلافاصله از سیستم خارج می‌شود.",
    ),
    "admin.users.confirm_deactivate": (
        "Deactivate this user? They will no longer be able to sign in.",
        "این کاربر غیرفعال شود؟ دیگر نمی‌تواند وارد سیستم شود.",
    ),
    "admin.external_users.confirm_deactivate": (
        "Deactivate this external user? They will no longer be able to sign in.",
        "این کاربر خارجی غیرفعال شود؟ دیگر نمی‌تواند وارد سیستم شود.",
    ),
    "admin.project_roles.confirm_deactivate": (
        "Deactivate this project role assignment?",
        "این تخصیص نقش پروژه غیرفعال شود؟",
    ),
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
