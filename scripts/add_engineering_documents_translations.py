"""Seed English + Persian translations for the Engineering Documents page.

``templates/engineering/documents.html`` calls
``get_translation('documents.*', 'English')`` for its markup and
``window.i18n.t('documents.*', 'English')`` for the inline JavaScript.
Almost none of those keys existed in ``t_Translations``, so switching to
Persian left most of the page in English.

This script inserts the missing ``(translation_key, Language)`` rows for both
``en`` and ``fa``.  Existing rows are never overwritten: if a key is already
present the seeder leaves it untouched (an existing but empty value is filled
in).  Shared ``global.*`` keys are intentionally skipped because they already
exist and are used by every page.

Usage:
    python scripts/add_engineering_documents_translations.py

It is safe to run more than once.
"""

import os
import sys

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv ships with the app requirements
    load_dotenv = None

import pyodbc

# key -> (English, Persian)
TRANSLATIONS = {
    # ---------------- Documents: header / tabs ----------------
    "documents.tab.documents": ("Documents", "اسناد"),
    "documents.tab.ecos": ("Change Orders (ECO)", "دستورهای تغییر (ECO)"),
    "documents.upload": ("Upload Document", "بارگذاری سند"),
    "documents.upload_modal": ("Upload New Document", "بارگذاری سند جدید"),

    # ---------------- Documents: KPI cards ----------------
    "documents.kpi.draft": ("Draft", "پیش‌نویس"),
    "documents.kpi.review": ("Under Review", "در حال بازبینی"),
    "documents.kpi.approved": ("Approved", "تأیید شده"),
    "documents.kpi.obsolete": ("Obsolete", "منسوخ"),
    "documents.kpi.checkedout": ("Checked Out", "در اختیار"),

    # ---------------- Documents: filters ----------------
    "documents.filter.type": ("Document Type", "نوع سند"),
    "documents.filter.status": ("Status", "وضعیت"),
    "documents.filter.checkout": ("Checkout", "وضعیت تحویل"),
    "documents.filter.project": ("Project ID", "شناسه پروژه"),
    "documents.filter.project_placeholder": ("Project ID", "شناسه پروژه"),
    "documents.filter.search_placeholder": ("Doc number or title...", "شماره یا عنوان سند..."),

    # ---------------- Documents: table ----------------
    "documents.list": ("Engineering Documents", "اسناد مهندسی"),
    "documents.col.number": ("Doc Number", "شماره سند"),
    "documents.col.title": ("Title", "عنوان"),
    "documents.col.revision": ("Rev", "نسخه"),
    "documents.col.status": ("Status", "وضعیت"),
    "documents.col.checked_out_by": ("Checked Out By", "تحویل‌گیرنده"),
    "documents.col.checked_out_date": ("Checked Out Date", "تاریخ تحویل"),
    "documents.col.last_modified": ("Last Modified", "آخرین تغییر"),
    "documents.col.linked_ecos": ("Linked ECOs", "ECOهای مرتبط"),
    "documents.col.actions": ("Actions", "عملیات"),

    # ---------------- Documents: status / type / checkout values ----------------
    "documents.status.draft": ("Draft", "پیش‌نویس"),
    "documents.status.review": ("Under Review", "در حال بازبینی"),
    "documents.status.approved": ("Approved", "تأیید شده"),
    "documents.status.obsolete": ("Obsolete", "منسوخ"),
    "documents.type.drawing": ("Drawing", "نقشه"),
    "documents.type.specification": ("Specification", "مشخصات"),
    "documents.type.work_instruction": ("Work Instruction", "دستورالعمل کار"),
    "documents.checkout.checked_out": ("Checked Out", "در اختیار"),
    "documents.checkout.available": ("Available", "قابل استفاده"),
    "documents.select_placeholder": ("Select...", "انتخاب کنید..."),

    # ---------------- Documents: upload fields ----------------
    "documents.field.number": ("Document Number", "شماره سند"),
    "documents.field.title": ("Title", "عنوان"),
    "documents.field.type": ("Document Type", "نوع سند"),
    "documents.field.project": ("Project", "پروژه"),
    "documents.field.file": ("File", "فایل"),

    # ---------------- Documents: row actions / JS messages ----------------
    "documents.checked_in": ("Checked in", "تحویل داده شد"),
    "documents.checked_out_by": ("Checked out by", "در اختیار"),
    "documents.checkin": ("Check In", "تحویل دادن"),
    "documents.checkin_failed": ("Check-in failed", "تحویل دادن ناموفق بود"),
    "documents.checkout": ("Check Out", "تحویل گرفتن"),
    "documents.checkout_failed": ("Checkout failed", "تحویل گرفتن ناموفق بود"),
    "documents.checkout_prompt": ("Your name:", "نام شما:"),
    "documents.choose_file": ("Please choose a file", "لطفاً یک فایل انتخاب کنید"),
    "documents.no_file": ("No file attached", "فایلی پیوست نشده است"),
    "documents.uploaded": ("Document uploaded", "سند بارگذاری شد"),
    "documents.upload_failed": ("Upload failed", "بارگذاری ناموفق بود"),

    # ---------------- Documents: import ----------------
    "documents.import_result": (
        "Imported: {inserted} new, {updated} updated, {skipped} skipped",
        "وارد شد: {inserted} جدید، {updated} به‌روزرسانی، {skipped} رد شد",
    ),
    "documents.import_errors": ("Errors", "خطاها"),
    "documents.import_failed": ("Import failed", "ورود ناموفق بود"),

    # ---------------- Documents: preview modal ----------------
    "documents.preview": ("Document Preview", "پیش‌نمایش سند"),
    "documents.preview.tab.details": ("Details", "جزئیات"),
    "documents.preview.tab.revisions": ("Revisions", "نسخه‌ها"),
    "documents.preview.tab.comments": ("Comments", "نظرات"),
    "documents.preview.tab.shares": ("Share History", "تاریخچه اشتراک‌گذاری"),
    "documents.preview.number": ("Document Number", "شماره سند"),
    "documents.preview.title": ("Title", "عنوان"),
    "documents.preview.revision": ("Revision", "نسخه"),
    "documents.preview.status": ("Status", "وضعیت"),
    "documents.preview.file": ("File", "فایل"),
    "documents.preview.open": ("Open / Download", "باز کردن / دانلود"),
    "documents.preview.linked_ecos": ("Linked ECOs", "ECOهای مرتبط"),
    "documents.preview.no_links": ("None", "هیچ"),
    "documents.preview.not_available": ("Not available", "در دسترس نیست"),
    "documents.preview.load_error": (
        "Could not load document details",
        "بارگذاری جزئیات سند ناموفق بود",
    ),

    # ---------------- Documents: revisions ----------------
    "documents.revisions.rev": ("Rev", "نسخه"),
    "documents.revisions.change_reason": ("Change Reason", "دلیل تغییر"),
    "documents.revisions.file": ("File", "فایل"),
    "documents.revisions.created": ("Created", "ایجاد شده"),
    "documents.revisions.empty": (
        "No revisions recorded yet. (Revisions are created on check-in with a new file.)",
        "هنوز نسخه‌ای ثبت نشده است. (نسخه‌ها هنگام تحویل با فایل جدید ایجاد می‌شوند.)",
    ),
    "documents.revisions.error": ("Revisions are not available", "نسخه‌ها در دسترس نیستند"),

    # ---------------- Documents: comments ----------------
    "documents.comments.add": ("Add comment", "افزودن نظر"),
    "documents.comments.placeholder": ("Type your comment...", "نظر خود را بنویسید..."),
    "documents.comments.post": ("Post comment", "ثبت نظر"),
    "documents.comments.empty": ("No comments yet.", "هنوز نظری ثبت نشده است."),
    "documents.comments.load_error": ("Could not load comments", "بارگذاری نظرات ناموفق بود"),
    "documents.comments.required": ("Comment is empty", "متن نظر خالی است"),
    "documents.comments.post_failed": ("Failed to post comment", "ثبت نظر ناموفق بود"),

    # ---------------- Documents: share ----------------
    "documents.share.action": ("Share", "اشتراک‌گذاری"),
    "documents.share.title": ("Share Document Externally", "اشتراک‌گذاری خارجی سند"),
    "documents.share.recipient": ("Recipient Name", "نام گیرنده"),
    "documents.share.recipient_placeholder": ("e.g. Acme QA Team", "مثلاً تیم کنترل کیفیت Acme"),
    "documents.share.recipient_email": ("Recipient Email", "ایمیل گیرنده"),
    "documents.share.purpose": ("Purpose", "هدف"),
    "documents.share.purpose_default": ("For review", "برای بازبینی"),
    "documents.share.expiry": ("Expiry Date", "تاریخ انقضا"),
    "documents.share.password": ("Password", "رمز عبور"),
    "documents.share.password_hint": ("Leave blank for no password", "برای بدون رمز، خالی بگذارید"),
    "documents.share.url": ("Share URL", "نشانی اشتراک"),
    "documents.share.history": ("Share History", "تاریخچه اشتراک‌گذاری"),
    "documents.share.generate": ("Generate Link", "تولید لینک"),
    "documents.share.generating": ("Generating...", "در حال تولید..."),
    "documents.share.recipient_required": ("Recipient Name is required", "نام گیرنده الزامی است"),
    "documents.share.expiry_required": ("Expiry Date is required", "تاریخ انقضا الزامی است"),
    "documents.share.failed": ("Share failed", "اشتراک‌گذاری ناموفق بود"),
    "documents.share.revoke": ("Revoke", "لغو"),
    "documents.share.confirm_revoke": ("Revoke this share?", "این اشتراک لغو شود؟"),
    "documents.share.revoke_failed": ("Revoke failed", "لغو ناموفق بود"),
    "documents.share.empty": ("No shares yet.", "هنوز اشتراکی ثبت نشده است."),
    "documents.share.status.active": ("Active", "فعال"),
    "documents.share.status.expired": ("Expired", "منقضی"),
    "documents.share.status.revoked": ("Revoked", "لغو شده"),
    "documents.share.col.recipient": ("Recipient", "گیرنده"),
    "documents.share.col.purpose": ("Purpose", "هدف"),
    "documents.share.col.shared_by": ("Shared By", "اشتراک‌گذارنده"),
    "documents.share.col.shared_at": ("Shared At", "تاریخ اشتراک"),
    "documents.share.col.expires": ("Expires", "انقضا"),

    # ---------------- ECO: header / KPI cards ----------------
    "eco.add": ("Add ECO", "افزودن ECO"),
    "eco.kpi.total": ("Total ECOs", "مجموع ECOها"),
    "eco.kpi.draft": ("Draft", "پیش‌نویس"),
    "eco.kpi.review": ("In Review", "در حال بازبینی"),
    "eco.kpi.approved": ("Approved", "تأیید شده"),
    "eco.kpi.implemented": ("Implemented", "اجرا شده"),
    "eco.kpi.rejected": ("Rejected", "رد شده"),

    # ---------------- ECO: filters ----------------
    "eco.filter.status": ("Status", "وضعیت"),
    "eco.filter.priority": ("Priority", "اولویت"),
    "eco.filter.product": ("Affected Product", "محصول متأثر"),

    # ---------------- ECO: table ----------------
    "eco.list": ("ECO List", "فهرست ECO"),
    "eco.col.number": ("ECO Number", "شماره ECO"),
    "eco.col.title": ("Title", "عنوان"),
    "eco.col.product": ("Affected Product", "محصول متأثر"),
    "eco.col.priority": ("Priority", "اولویت"),
    "eco.col.status": ("Status", "وضعیت"),
    "eco.col.requested": ("Requested Date", "تاریخ درخواست"),
    "eco.col.actions": ("Actions", "عملیات"),

    # ---------------- ECO: status / priority values ----------------
    "eco.status.draft": ("Draft", "پیش‌نویس"),
    "eco.status.review": ("In Review", "در حال بازبینی"),
    "eco.status.approved": ("Approved", "تأیید شده"),
    "eco.status.implemented": ("Implemented", "اجرا شده"),
    "eco.status.rejected": ("Rejected", "رد شده"),
    "eco.status.cancelled": ("Cancelled", "لغو شده"),
    "eco.priority.critical": ("Critical", "بحرانی"),
    "eco.priority.high": ("High", "بالا"),
    "eco.priority.medium": ("Medium", "متوسط"),
    "eco.priority.low": ("Low", "پایین"),

    # ---------------- ECO: modal / view ----------------
    "eco.add_modal": ("Add ECO", "افزودن ECO"),
    "eco.edit_modal": ("Edit ECO", "ویرایش ECO"),
    "eco.auto_generated": ("Auto-generated", "تولید خودکار"),
    "eco.field.number": ("ECO Number", "شماره ECO"),
    "eco.field.status": ("Status", "وضعیت"),
    "eco.field.title": ("Title", "عنوان"),
    "eco.field.title_local": ("Title (FA)", "عنوان (فارسی)"),
    "eco.field.description": ("Description", "توضیحات"),
    "eco.field.product": ("Affected Product", "محصول متأثر"),
    "eco.field.priority": ("Priority", "اولویت"),
    "eco.field.reason": ("Reason", "دلیل"),
    "eco.field.impact": ("Impact Analysis", "تحلیل اثر"),
    "eco.field.risk": ("Risk Assessment", "ارزیابی ریسک"),
    "eco.view": ("ECO Details", "جزئیات ECO"),
    "eco.view.number": ("ECO #", "ECO #"),
    "eco.view.title_local": ("Title (FA)", "عنوان (فارسی)"),
    "eco.view.product": ("Product", "محصول"),
    "eco.view.priority": ("Priority", "اولویت"),
    "eco.view.description": ("Description", "توضیحات"),
    "eco.view.reason": ("Reason", "دلیل"),
    "eco.view.impact": ("Impact", "اثر"),
    "eco.view.risk": ("Risk", "ریسک"),
    "eco.view.requested": ("Requested", "درخواست شده"),

    # ---------------- ECO: JS messages ----------------
    "eco.required.title": ("Title is required", "عنوان الزامی است"),
    "eco.required.product": ("Affected product is required", "محصول متأثر الزامی است"),
    "eco.updated": ("ECO updated", "ECO به‌روزرسانی شد"),
    "eco.created": ("ECO created: {number}", "ECO ایجاد شد: {number}"),
    "eco.deleted": ("Deleted", "حذف شد"),
    "eco.confirm_delete": ("Delete this ECO?", "این ECO حذف شود؟"),
    "eco.action.submit": ("Submit for review", "ارسال برای بازبینی"),
    "eco.action.approve": ("Approve", "تأیید"),
    "eco.action.reject": ("Reject", "رد"),
    "eco.action.implement": ("Implement", "اجرا"),
    "eco.action.cancel": ("Cancel", "لغو"),
    "eco.action.confirm": (
        'Perform "{action}" on this ECO?',
        '«{action}» روی این ECO انجام شود؟',
    ),
    "eco.action.submitted": (
        "ECO moved to Review. The reviewer will see it in their pending list.",
        "ECO به بازبینی منتقل شد. بازبین آن را در فهرست در انتظار می‌بیند.",
    ),
    "eco.action.approved": ("ECO approved.", "ECO تأیید شد."),
    "eco.action.rejected": ("ECO rejected.", "ECO رد شد."),
    "eco.action.implemented": ("ECO marked as implemented.", "ECO به‌عنوان اجراشده علامت‌گذاری شد."),
    "eco.action.cancelled": ("ECO cancelled.", "ECO لغو شد."),
    "eco.action.failed": ("Action failed", "عملیات ناموفق بود"),
}

# Shared keys that already exist in t_Translations.  Listed here only so the
# coverage check below can explain why they are not seeded.
SHARED_GLOBAL_KEYS = (
    "global.all", "global.cancel", "global.close", "global.completed",
    "global.copy", "global.delete", "global.download", "global.edit",
    "global.error", "global.error_loading", "global.export_csv",
    "global.import_csv", "global.loading", "global.no_data", "global.none",
    "global.optional", "global.refresh", "global.reset", "global.save",
    "global.search", "global.status", "global.view",
)


def build_connection():
    if load_dotenv is not None:
        load_dotenv(os.environ.get("DOTENV_FILE", ".env"))

    server = os.environ.get("DB_SERVER", r".\SQLEXPRESS")
    port = os.environ.get("DB_PORT", "").strip()
    database = os.environ.get("DB_NAME", "MRP_database")
    user = os.environ.get("DB_USER", "mrp_user")
    password = os.environ.get("DB_PASSWORD", "")

    host = f"{server}:{port}" if port else server
    connection_string = (
        "DRIVER={ODBC Driver 17 for SQL Server};"
        f"SERVER={host};DATABASE={database};UID={user};PWD={password};"
        "TrustServerCertificate=yes;Encrypt=no"
    )
    return pyodbc.connect(connection_string, timeout=10)


def fetch_existing(cur):
    cur.execute("SELECT translation_key, Language, Value FROM t_Translations")
    return {(row[0], row[1]): row[2] for row in cur.fetchall()}


def insert_row(cur, key, language, value):
    cur.execute(
        "INSERT INTO t_Translations (translation_key, Language, Value, TranslationKey) "
        "VALUES (?, ?, ?, ?)",
        key, language, value, key,
    )


def update_value(cur, key, language, value):
    cur.execute(
        "UPDATE t_Translations SET Value = ?, TranslationKey = ? "
        "WHERE translation_key = ? AND Language = ?",
        value, key, key, language,
    )


def main():
    print(f"Seeding {len(TRANSLATIONS)} engineering-document keys (en + fa) ...")

    try:
        conn = build_connection()
    except Exception as exc:
        print(f"ERROR: cannot connect to the database: {exc}")
        return 1

    inserted = filled = untouched = 0
    try:
        cur = conn.cursor()
        existing = fetch_existing(cur)
        for key, (english, persian) in TRANSLATIONS.items():
            for language, value in (("en", english), ("fa", persian)):
                current = existing.get((key, language))
                if current is None:
                    insert_row(cur, key, language, value)
                    inserted += 1
                elif not str(current).strip():
                    update_value(cur, key, language, value)
                    filled += 1
                else:
                    untouched += 1
        conn.commit()
    except Exception as exc:
        conn.rollback()
        print(f"ERROR: translation seed failed: {exc}")
        return 1
    finally:
        conn.close()

    print(
        f"Done. {inserted} row(s) inserted, {filled} empty row(s) filled, "
        f"{untouched} existing row(s) left untouched."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
