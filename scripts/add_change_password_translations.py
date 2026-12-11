"""Seed English + Persian translations for the change-password screens.

Keys are referenced from ``templates/navbar.html``, ``templates/base.html``,
``templates/auth/login.html``, ``templates/auth/change_password.html`` and
``app/modules/auth/__init__.py``.  Existing rows are updated in place, so the
script is safe to re-run.

Usage::

    python scripts/add_change_password_translations.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from add_supply_chain_translations import build_connection, upsert  # noqa: E402

TRANSLATIONS = {
    "auth.change_password": ("Change Password", "تغییر گذرواژه"),
    "auth.change_password_hint": (
        "Enter your current password, then choose a new one. The new password "
        "must be at least 8 characters long and include letters and numbers.",
        "گذرواژه فعلی خود را وارد کنید و سپس گذرواژه جدیدی انتخاب کنید. گذرواژه "
        "جدید باید حداقل ۸ کاراکتر و شامل حروف و اعداد باشد.",
    ),
    "auth.current_password": ("Current Password", "گذرواژه فعلی"),
    "auth.new_password": ("New Password", "گذرواژه جدید"),
    "auth.confirm_password": ("Confirm New Password", "تکرار گذرواژه جدید"),
    "auth.password_hint": (
        "At least 8 characters, including letters and numbers.",
        "حداقل ۸ کاراکتر، شامل حروف و اعداد.",
    ),
    "auth.update_password": ("Update Password", "به‌روزرسانی گذرواژه"),
    "auth.password_required": (
        "Please fill in all password fields.",
        "لطفاً همه فیلدهای گذرواژه را تکمیل کنید.",
    ),
    "auth.current_password_incorrect": (
        "Current password is incorrect.",
        "گذرواژه فعلی نادرست است.",
    ),
    "auth.password_mismatch": (
        "New password and confirmation do not match.",
        "گذرواژه جدید و تکرار آن یکسان نیستند.",
    ),
    "auth.password_too_short": (
        "New password must be at least 8 characters long.",
        "گذرواژه جدید باید حداقل ۸ کاراکتر باشد.",
    ),
    "auth.password_too_weak": (
        "New password must contain both letters and numbers.",
        "گذرواژه جدید باید شامل حروف و اعداد باشد.",
    ),
    "auth.password_same_as_current": (
        "New password must be different from the current password.",
        "گذرواژه جدید باید با گذرواژه فعلی متفاوت باشد.",
    ),
    "auth.password_changed": (
        "Your password has been updated.",
        "گذرواژه شما با موفقیت به‌روزرسانی شد.",
    ),
    "auth.must_change_password": (
        "You are still using an initial password. Please change it to keep your "
        "account secure.",
        "شما هنوز از گذرواژه اولیه استفاده می‌کنید. برای امنیت حساب، آن را تغییر دهید.",
    ),
    "auth.forgot_password_hint": (
        "Forgot your password? Contact your system administrator.",
        "گذرواژه خود را فراموش کرده‌اید؟ با مدیر سیستم تماس بگیرید.",
    ),
    "auth.back_to_dashboard": ("Back to Dashboard", "بازگشت به داشبورد"),
    "auth.user_not_found": ("User account not found.", "حساب کاربری یافت نشد."),
    "auth.show_password": ("Show password", "نمایش گذرواژه"),
}


def main():
    print(f"Seeding {len(TRANSLATIONS)} keys (en + fa) ...")
    try:
        conn = build_connection()
    except Exception as exc:  # pragma: no cover - depends on local SQL Server
        print(f"ERROR: cannot connect to the database: {exc}")
        return 1

    inserted = updated = 0
    try:
        cur = conn.cursor()
        for key, (english, persian) in TRANSLATIONS.items():
            for language, value in (("en", english), ("fa", persian)):
                if upsert(cur, key, language, value) == "inserted":
                    inserted += 1
                else:
                    updated += 1
        conn.commit()
    except Exception as exc:  # pragma: no cover
        conn.rollback()
        print(f"ERROR: {exc}")
        return 1
    finally:
        conn.close()

    print(f"Done: {inserted} inserted, {updated} updated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
