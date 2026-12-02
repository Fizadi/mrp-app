"""Seed Persian translations for button labels that still fall back to English.

The action-button pass routes every label through ``get_translation()``.  Some
of those keys (mostly legacy ``auto.<hash>`` keys) only have an English row, so
Persian sessions still showed English text.  This script walks the templates,
collects translation keys used inside buttons/``btn`` links that lack a Persian
row, and inserts one using a curated English -> Persian dictionary.

Existing rows are never modified.  Unknown English strings are reported so they
can be added to ``PERSIAN``.

Usage::

    python scripts/add_button_fa_translations.py
"""

import os
import re
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATES = os.path.join(ROOT, "templates")
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from add_supply_chain_translations import build_connection, upsert  # noqa: E402

PERSIAN = {
    "+ Add Contact": "افزودن مخاطب",
    "+ Add Custom Component": "افزودن قطعه سفارشی",
    "+ Add Sample": "افزودن نمونه",
    "+ Assign Resource": "تخصیص منبع",
    "+ Create from Production Order": "ایجاد از دستور تولید",
    "+ Link Internal Project": "اتصال پروژه داخلی",
    "📎 Export CSV": "📎 خروجی CSV",
    "📂 Import CSV": "📂 ورودی CSV",
    "Accept": "پذیرش",
    "Add": "افزودن",
    "Add Condition": "افزودن شرط",
    "Add Document": "افزودن سند",
    "Add Rule": "افزودن قاعده",
    "Add Step": "افزودن مرحله",
    "Add User": "افزودن کاربر",
    "Add User Exception": "افزودن استثنای کاربر",
    "Apply": "اعمال",
    "Apply Filters": "اعمال فیلترها",
    "Approve": "تأیید",
    "Assign": "تخصیص",
    "Back to List": "بازگشت به فهرست",
    "Back to Super Admin": "بازگشت به مدیر کل",
    "Cancel": "لغو",
    "Clear": "پاک‌سازی",
    "Close": "بستن",
    "Complete": "تکمیل",
    "Conditions": "شرایط",
    "Copy": "کپی",
    "Create PO": "ایجاد سفارش خرید",
    "Create Portal User": "ایجاد کاربر پورتال",
    "Create Product": "ایجاد محصول",
    "Create Request": "ایجاد درخواست",
    "Delegate": "واگذاری",
    "Delete": "حذف",
    "Deliver": "تحویل",
    "Details": "جزئیات",
    "Done": "انجام شد",
    "Entity Permissions": "مجوزهای موجودیت",
    "Export": "خروجی",
    "Export CSV": "خروجی CSV",
    "Export Supplier Schedule": "خروجی برنامه تأمین‌کننده",
    "Files": "فایل‌ها",
    "Firmed": "تثبیت‌شده",
    "Generate Updated MPP": "تولید MPP به‌روزشده",
    "Grant": "اعطا",
    "Grant Entity Permission": "اعطای مجوز موجودیت",
    "Import": "ورودی",
    "Import CSV": "ورودی CSV",
    "Import JSON": "ورودی JSON",
    "Import Supplier Update": "ورودی به‌روزرسانی تأمین‌کننده",
    "Link": "اتصال",
    "Link Component": "اتصال قطعه",
    "Login": "ورود",
    "Logout": "خروج",
    "New": "جدید",
    "New Workflow": "گردش‌کار جدید",
    "Permissions Matrix": "ماتریس مجوزها",
    "Receive": "دریافت",
    "Refresh": "به‌روزرسانی",
    "Reject": "رد",
    "Reset": "بازنشانی",
    "Reset Password": "بازنشانی گذرواژه",
    "Save": "ذخیره",
    "Save All": "ذخیره همه",
    "Save changes": "ذخیره تغییرات",
    "Save Permissions": "ذخیره مجوزها",
    "Save User": "ذخیره کاربر",
    "Ship": "ارسال",
    "Start": "شروع",
    "Steps": "مراحل",
    "Submit": "ارسال",
    "Upload & Import": "بارگذاری و ورود",
    "Upload MPP": "بارگذاری MPP",
    "User Exceptions": "استثنائات کاربر",
    "View": "مشاهده",
    "Visual View": "نمای گرافیکی",
    "Yes, Complete": "بله، تکمیل شود",
    "← Back to Dashboard": "← بازگشت به داشبورد",
    "← Back to List": "← بازگشت به فهرست",
}

ELEM = re.compile(r"<(button|a)\b([^>]*)>(.*?)</\1>", re.S | re.I)
TR = re.compile(
    r"""(?:get_translation|window\.i18n\.t|\bt)\(\s*(['"])([A-Za-z0-9_.]+)\1\s*,\s*(['"])((?:\\.|(?!\3).)*)\3""",
    re.S,
)


def normalise(text):
    text = text.replace("&amp;", "&").replace("\\'", "'")
    return re.sub(r"\s+", " ", text).strip()


def collect_missing(cur):
    have_fa = {
        row[0]
        for row in cur.execute(
            "SELECT translation_key FROM t_Translations WHERE Language='fa' "
            "AND Value IS NOT NULL AND LTRIM(RTRIM(Value))<>''"
        ).fetchall()
    }
    found = {}
    for dirpath, _, names in os.walk(TEMPLATES):
        for name in sorted(names):
            if not name.endswith(".html"):
                continue
            path = os.path.join(dirpath, name)
            text = open(path, encoding="utf-8", errors="ignore").read()
            for match in ELEM.finditer(text):
                tag, attrs, inner = match.group(1), match.group(2), match.group(3)
                if "btn" not in attrs and tag.lower() != "button":
                    continue
                for tm in TR.finditer(inner):
                    key, english = tm.group(2), normalise(tm.group(4))
                    if key in have_fa or len(english) < 2:
                        continue
                    found.setdefault(key, english)
    return found


def main():
    conn = build_connection()
    cur = conn.cursor()
    try:
        missing = collect_missing(cur)
        inserted = 0
        unknown = []
        for key, english in sorted(missing.items()):
            persian = PERSIAN.get(english)
            if not persian:
                unknown.append((key, english))
                continue
            en_row = cur.execute(
                "SELECT 1 FROM t_Translations WHERE translation_key=? AND Language='en'",
                (key,),
            ).fetchone()
            if not en_row:
                if upsert(cur, key, "en", english) == "inserted":
                    inserted += 1
            if upsert(cur, key, "fa", persian) == "inserted":
                inserted += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(f"{inserted} row(s) inserted; {len(missing)} key(s) scanned")
    if unknown:
        print(f"{len(unknown)} key(s) still need a Persian label:")
        for key, english in unknown:
            print(f"    {key}: {english!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
