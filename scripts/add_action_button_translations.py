"""Seed translations used by the standardised action buttons.

Every key here is referenced from ``templates`` by the action-button pass
(``scripts/standardize_action_buttons.py``).  Existing keys are left untouched
so curated translations are never overwritten.

Usage::

    python scripts/add_action_button_translations.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from add_supply_chain_translations import build_connection, upsert  # noqa: E402

TRANSLATIONS = {
    "global.activate": ("Activate", "فعال‌سازی"),
    "global.deactivate": ("Deactivate", "غیرفعال‌سازی"),
    "global.reject": ("Reject", "رد"),
    "global.download": ("Download", "دانلود"),
    "global.preview": ("Preview", "پیش‌نمایش"),
    "global.unlink": ("Unlink", "لغو اتصال"),
    "global.link": ("Link", "اتصال"),
    "global.open_link": ("Open", "باز کردن"),
    "global.check_in": ("Check In", "تحویل به مخزن"),
    "global.check_out": ("Check Out", "دریافت از مخزن"),
    "global.share": ("Share", "اشتراک‌گذاری"),
    "global.sessions": ("Sessions", "نشست‌ها"),
    "global.audit_log": ("Audit Log", "گزارش ممیزی"),
    "global.reset_password": ("Reset Password", "بازنشانی گذرواژه"),
    "global.steps": ("Steps", "مراحل"),
    "global.move_up": ("Move Up", "انتقال به بالا"),
    "global.move_down": ("Move Down", "انتقال به پایین"),
    "global.assign": ("Assign", "تخصیص"),
    "global.inspect": ("Inspect", "بازرسی"),
    "global.downtime": ("Log Downtime", "ثبت توقف"),
    "global.implement": ("Implement", "اجرا"),
    "global.sign": ("Sign", "امضا"),
    "global.conduct": ("Conduct", "انجام"),
    "global.calibrate": ("Record Calibration", "ثبت کالیبراسیون"),
    "global.view_eco": ("View ECO", "مشاهده ECO"),
    "global.view_routing": ("View Routing", "مشاهده مسیر تولید"),
    "global.files": ("Files", "فایل‌ها"),
    "global.choose": ("Select", "انتخاب"),
    "global.terminate": ("Terminate", "پایان دادن"),
    "global.load_sample": ("Load Sample", "بارگذاری نمونه"),
    "global.parse_with_ai": ("Parse with AI", "تجزیه با هوش مصنوعی"),
    "global.create_product": ("Create Product", "ایجاد محصول"),
    "global.link_existing": ("Link Existing", "اتصال موجود"),
    "global.create_bom": ("Create BOM", "ایجاد BOM"),
    "global.release_to_manufacturing": (
        "Release to Manufacturing", "آزادسازی برای تولید"),
    "global.add_product_line": ("Add Product Line", "افزودن خط محصول"),
    "global.add_service_line": ("Add Service Line", "افزودن خط خدمات"),
    "global.add_product": ("Add Product", "افزودن محصول"),
    "global.add_service": ("Add Service", "افزودن خدمات"),
    "global.out_of_tolerance": ("Out of Tolerance", "خارج از تلورانس"),
    "global.result": ("Result", "نتیجه"),
    "global.defect": ("Defect", "نقص"),
    "global.sign_off": ("Sign Off", "تأیید نهایی"),
    "global.retry": ("Retry", "تلاش دوباره"),
    "global.search_action": ("Search", "جستجو"),
    "global.convert": ("Convert", "تبدیل"),
    "crm.quote.mark_accepted": ("Mark Accepted", "علامت‌گذاری به‌عنوان پذیرفته‌شده"),
    "crm.quote.mark_rejected": ("Mark Rejected", "علامت‌گذاری به‌عنوان ردشده"),
    "crm.opportunities.move_prev": ("Move to previous stage", "انتقال به مرحله قبل"),
    "crm.opportunities.move_next": ("Move to next stage", "انتقال به مرحله بعد"),
}


def main():
    conn = build_connection()
    cur = conn.cursor()
    inserted = skipped = 0
    try:
        for key, (english, persian) in TRANSLATIONS.items():
            existing = cur.execute(
                "SELECT 1 FROM t_Translations WHERE translation_key = ?",
                (key,),
            ).fetchone()
            if existing:
                skipped += 1
                continue
            for language, value in (("en", english), ("fa", persian)):
                if upsert(cur, key, language, value) == "inserted":
                    inserted += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    print(f"{inserted} row(s) inserted, {skipped} existing key(s) left untouched "
          f"({len(TRANSLATIONS)} keys)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
