"""Seed English + Persian translations for the supply-chain pages.

The six pages below already call ``get_translation('auto.<hash>', 'English')``
for their server-rendered labels, but none of those keys exist in
``t_Translations``, so Persian users still saw English.  Client-side strings in
the inline ``<script>`` blocks are plain English literals.

This script:

* scans the templates for every ``get_translation('auto.x', 'Default')`` pair
  and seeds ``en`` = Default, ``fa`` = Persian translation;
* seeds the plain English text as its own key as well, so the inline JS can use
  ``window.i18n.t('English text', 'English text')`` via a tiny ``tr()`` helper;
* keeps a small list of extra JS-only strings that never appear in the markup.

It is idempotent: existing ``(translation_key, Language)`` pairs are updated.

Usage:
    python scripts/add_supply_chain_translations.py
"""

import os
import re
import sys

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv ships with the app requirements
    load_dotenv = None

import pyodbc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMPLATE_DIR = os.path.join(ROOT, "templates", "supply_chain")
TEMPLATES = [
    "stock_overview.html",
    "stock_movements.html",
    "inventory_valuation.html",
    "receiving.html",
    "shipping.html",
    "warehouses.html",
]

# English -> Persian.  Keys must match the template default text exactly.
PERSIAN = {
    "+ Add Warehouse": "+ افزودن انبار",
    "+ Create Shipment": "+ ایجاد محموله",
    "0%": "۰٪",
    "Actions": "عملیات",
    "Active": "فعال",
    "Add Warehouse": "افزودن انبار",
    "Address": "آدرس",
    "Adjust Standard Cost": "اصلاح بهای استاندارد",
    "Adjust Stock": "اصلاح موجودی",
    "Adjustment": "تعدیل",
    "All": "همه",
    "All Types": "همه انواع",
    "All Warehouses": "همه انبارها",
    "Apply Adjustment": "اعمال تعدیل",
    "Attach Documents (optional)": "پیوست اسناد (اختیاری)",
    "Available": "قابل استفاده",
    "Avg. Utilisation": "میانگین بهره‌برداری",
    "Bin configuration is not yet implemented in this version.":
        "پیکربندی محل‌های نگهداری در این نسخه پیاده‌سازی نشده است.",
    "By Carrier": "بر اساس حمل‌کننده",
    "Cancelled": "لغو شده",
    "Capacity": "ظرفیت",
    "Capacity (units)": "ظرفیت (واحد)",
    "Carrier": "حمل‌کننده",
    "Carrier (manual)": "حمل‌کننده (دستی)",
    "Click Run Valuation to generate report":
        "برای تولید گزارش روی «اجرای ارزش‌گذاری» کلیک کنید",
    "Close": "بستن",
    "Code": "کد",
    "Configure Bins": "پیکربندی محل‌های نگهداری",
    "Confirm Receipt": "تأیید دریافت",
    "Contact Person": "شخص تماس",
    "Create Quality Inspection Batch": "ایجاد دسته بازرسی کیفیت",
    "Create Shipment": "ایجاد محموله",
    "Currency": "ارز",
    "Customer": "مشتری",
    "Date (Key)": "تاریخ (کد)",
    "Date From": "از تاریخ",
    "Date To": "تا تاریخ",
    "Delivered": "تحویل شده",
    "Details": "جزئیات",
    "Draft": "پیش‌نویس",
    "Expected Date": "تاریخ مورد انتظار",
    "Expected Receipts (Open POs)": "دریافت‌های مورد انتظار (سفارش‌های خرید باز)",
    "Expected Today": "مورد انتظار امروز",
    "Export CSV": "خروجی CSV",
    "Finished Goods": "کالای ساخته‌شده",
    "From Warehouse *": "از انبار *",
    "Goods Receipt": "رسید کالا",
    "Import CSV": "ورود CSV",
    "Inactive": "غیرفعال",
    "Inventory Valuation": "ارزش‌گذاری موجودی",
    "Lines to Ship": "اقلام قابل ارسال",
    "Loading...": "در حال بارگذاری...",
    "Location": "محل",
    "Low Stock Only": "فقط موجودی کم",
    "Low Stock Products": "محصولات با موجودی کم",
    "Name": "نام",
    "Name *": "نام *",
    "New Standard Cost": "بهای استاندارد جدید",
    "New Status": "وضعیت جدید",
    "Notes": "یادداشت‌ها",
    "On Hand": "موجودی فیزیکی",
    "Other": "سایر",
    "Outstanding Qty": "مقدار باقی‌مانده",
    "Overdue Receipts": "دریافت‌های معوق",
    "PO#": "شماره سفارش خرید",
    "Packed": "بسته‌بندی شده",
    "Pending Inspection": "در انتظار بازرسی",
    "Pending Shipments": "محموله‌های در انتظار",
    "Phone": "تلفن",
    "Please contact system administrator for future enhancement.":
        "لطفاً برای ارتقای آینده با مدیر سیستم تماس بگیرید.",
    "Product": "محصول",
    "Product *": "محصول *",
    "Product Category / Search": "دسته / جستجوی محصول",
    "Product ID or Name": "شناسه یا نام محصول",
    "Product Search": "جستجوی محصول",
    "Production Issue": "حواله تولید",
    "Purchase Receipt": "رسید خرید",
    "Quantity": "مقدار",
    "Quantity (+ increase, - decrease) *": "مقدار (+ افزایش، - کاهش) *",
    "Quantity *": "مقدار *",
    "Raw Material": "مواد اولیه",
    "Reason *": "دلیل *",
    "Receive Against PO": "دریافت در برابر سفارش خرید",
    "Receiving": "دریافت",
    "Receiving Dashboard": "داشبورد دریافت",
    "Reference": "مرجع",
    "Refresh": "بازخوانی",
    "Reserved": "رزرو شده",
    "Return to Supplier": "برگشت به تأمین‌کننده",
    "Run Valuation": "اجرای ارزش‌گذاری",
    "Sales Issue": "حواله فروش",
    "Sales Order": "سفارش فروش",
    "Save": "ذخیره",
    "Shipment Date": "تاریخ محموله",
    "Shipment#": "شماره محموله",
    "Shipments": "محموله‌ها",
    "Shipped": "ارسال شده",
    "Shipping": "ارسال",
    "Shipping Management": "مدیریت ارسال",
    "Standard Cost": "بهای استاندارد",
    "Status": "وضعیت",
    "Stock Movements": "گردش موجودی",
    "Stock Overview": "نمای کلی موجودی",
    "Stock Records": "رکوردهای موجودی",
    "Supplier": "تأمین‌کننده",
    "Supplier name or code": "نام یا کد تأمین‌کننده",
    "PO number": "شماره سفارش خرید",
    "Customer name or SO#": "نام مشتری یا شماره سفارش فروش",
    "e.g., DHL, FedEx": "مثلاً DHL، FedEx",
    "Supply Chain": "زنجیره تأمین",
    "To Warehouse *": "به انبار *",
    "Today": "امروز",
    "Today's Transactions": "تراکنش‌های امروز",
    "Today's Shipments": "محموله‌های امروز",
    "Top Categories": "برترین دسته‌ها",
    "Total Capacity": "ظرفیت کل",
    "Total Inventory Value": "ارزش کل موجودی",
    "Total Quantity On Hand": "مجموع موجودی فیزیکی",
    "Total Value": "ارزش کل",
    "Total Warehouses": "تعداد کل انبارها",
    "Tracking Number": "شماره رهگیری",
    "Tracking#": "شماره رهگیری",
    "Transaction Details": "جزئیات تراکنش",
    "Transaction History": "تاریخچه تراکنش‌ها",
    "Transaction Type": "نوع تراکنش",
    "Transfer": "انتقال",
    "Transfer Stock": "انتقال موجودی",
    "Type": "نوع",
    "Type *": "نوع *",
    "Unit Cost": "بهای واحد",
    "Unit Cost (for positive adjustment, optional)":
        "بهای واحد (برای تعدیل مثبت، اختیاری)",
    "Update": "به‌روزرسانی",
    "Update Shipment Status": "به‌روزرسانی وضعیت محموله",
    "Utilisation": "بهره‌برداری",
    "Valuation Date (optional)": "تاریخ ارزش‌گذاری (اختیاری)",
    "Valuation Details": "جزئیات ارزش‌گذاری",
    "Valuation Method": "روش ارزش‌گذاری",
    "Value by Warehouse": "ارزش بر اساس انبار",
    "WIP": "در جریان ساخت",
    "Warehouse": "انبار",
    "Warehouse *": "انبار *",
    "Warehouse Code *": "کد انبار *",
    "Warehouse Management": "مدیریت انبار",
    "Warehouses": "انبارها",
    "Weighted Average Cost": "بهای میانگین موزون",
}

# Client-side strings that never appear in server-rendered markup.
EXTRA = {
    "No stock records found": "رکورد موجودی یافت نشد",
    "No inventory records found": "رکورد موجودی یافت نشد",
    "Please select a product and enter a valid cost": "لطفاً یک محصول انتخاب کنید و بهای معتبر وارد کنید",
    "Standard cost updated": "بهای استاندارد به‌روزرسانی شد",
    "Update Status": "به‌روزرسانی وضعیت",
    "Select Sales Order": "انتخاب سفارش فروش",
    "No open lines for this order.": "خط باز برای این سفارش وجود ندارد.",
    "Already Shipped": "قبلاً ارسال‌شده",
    "Quantity to ship:": "مقدار برای ارسال:",
    "Serial Numbers (comma separated):": "شماره‌های سری (جداشده با کاما):",
    "Please select a Sales Order": "لطفاً یک سفارش فروش انتخاب کنید",
    "No quantity entered to ship": "مقداری برای ارسال وارد نشده است",
    "Shipment {n} created": "محموله {n} ایجاد شد",
    "Creation failed": "ایجاد ناموفق بود",
    "Optional": "اختیاری",
    "Receive": "دریافت",
    "No pending receipts found": "دریافت در انتظار یافت نشد",
    "All lines already received": "همه اقلام قبلاً دریافت شده‌اند",
    "Ordered": "سفارش‌شده",
    "Received": "دریافت‌شده",
    "Remaining": "باقی‌مانده",
    "Quantity to receive:": "مقدار برای دریافت:",
    "Error loading PO details": "خطا در بارگذاری جزئیات سفارش خرید",
    "No quantity entered": "مقداری وارد نشده است",
    "Receiving attachment": "پیوست دریافت",
    "Attachment upload failed, but receipt will continue": "بارگذاری پیوست ناموفق بود، اما دریافت ادامه می‌یابد",
    "Edit": "ویرایش",
    "Deactivate": "غیرفعال‌سازی",
    "Edit Warehouse": "ویرایش انبار",
    "Warehouse Code, Name and Type are required": "کد، نام و نوع انبار الزامی است",
    "Save failed": "ذخیره ناموفق بود",
    "Deactivate warehouse {id}? This will set it to inactive. Stock records remain.":
        "انبار {id} غیرفعال شود؟ با این کار انبار غیرفعال می‌شود. رکوردهای موجودی باقی می‌مانند.",
    "Delete failed": "حذف ناموفق بود",
    "Import completed: {ok} rows imported. Errors: {err}":
        "ورود کامل شد: {ok} ردیف وارد شد. خطاها: {err}",
    "Import failed": "ورود ناموفق بود",
    "No transaction types": "نوع تراکنشی وجود ندارد",
    "No transactions found": "تراکنشی یافت نشد",
    "Transaction ID": "شناسه تراکنش",
    "Full details can be shown here by implementing a separate endpoint.":
        "جزئیات کامل را می‌توان با پیاده‌سازی یک نقطه پایانی جداگانه در اینجا نمایش داد.",
    "View": "مشاهده",
    "Low Stock": "موجودی کم",
    "OK": "مطلوب",
    "Select Warehouse": "انتخاب انبار",
    "Select Product": "انتخاب محصول",
    "Please fill all required fields": "لطفاً همه فیلدهای الزامی را پر کنید",
    "All fields required": "همه فیلدها الزامی هستند",
    "Source and destination warehouses must be different":
        "انبار مبدأ و مقصد باید متفاوت باشند",
    "No movements found": "گردش موجودی یافت نشد",
    "No valuation data": "داده ارزش‌گذاری موجود نیست",
    "No receipts found": "دریافت‌یافت نشد",
    "No shipments found": "محموله‌ای یافت نشد",
    "No warehouses found": "انباری یافت نشد",
    "Select": "انتخاب کنید",
    "Select an option": "یک گزینه انتخاب کنید",
    "Error": "خطا",
    "Success": "موفق",
    "Failed": "ناموفق",
    "Unknown": "نامشخص",
}

PATTERN = re.compile(
    r"get_translation\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*['\"]"
    r"((?:[^'\"\\]|\\.)*)['\"]"
)


def slugify(text):
    text = text.strip().lower().replace("+", " ")
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_") or "label"


def collect_template_pairs():
    """Return {key: english_default} found in the templates."""
    pairs = {}
    for name in TEMPLATES:
        path = os.path.join(TEMPLATE_DIR, name)
        if not os.path.exists(path):
            print(f"WARNING: template not found: {path}")
            continue
        text = open(path, encoding="utf-8", errors="ignore").read()
        for key, default in PATTERN.findall(text):
            # Undo Jinja/Python escaping such as Today\'s
            default = default.replace("\\'", "'").replace('\\"', '"')
            pairs.setdefault(key, default)
    return pairs


def build_translations():
    """Build the {key: (english, persian)} map to seed."""
    result = {}

    for key, default in collect_template_pairs().items():
        if default.strip() in ("", "0"):
            continue
        # `global.*` rows already exist and are shared with other pages.
        if key.startswith("global."):
            continue
        persian = PERSIAN.get(default)
        if persian is None:
            print(f"WARNING: no Persian text for {default!r} ({key})")
            continue
        result[key] = (default, persian)

    for english, persian in EXTRA.items():
        result.setdefault("supply_chain." + slugify(english), (english, persian))

    return result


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


def upsert(cur, key, language, value):
    cur.execute(
        "UPDATE t_Translations SET Value = ?, TranslationKey = ? "
        "WHERE translation_key = ? AND Language = ?",
        value, key, key, language,
    )
    if cur.rowcount == 0:
        cur.execute(
            "INSERT INTO t_Translations (translation_key, Language, Value, TranslationKey) "
            "VALUES (?, ?, ?, ?)",
            key, language, value, key,
        )
        return "inserted"
    return "updated"


def main():
    translations = build_translations()
    print(f"Seeding {len(translations)} keys (en + fa) ...")

    inserted = updated = 0
    try:
        conn = build_connection()
    except Exception as exc:
        print(f"ERROR: cannot connect to the database: {exc}")
        return 1

    try:
        cur = conn.cursor()
        for key, (english, persian) in translations.items():
            for language, value in (("en", english), ("fa", persian)):
                result = upsert(cur, key, language, value)
                if result == "inserted":
                    inserted += 1
                else:
                    updated += 1
        conn.commit()
    except Exception as exc:
        conn.rollback()
        print(f"ERROR: translation seed failed: {exc}")
        return 1
    finally:
        conn.close()

    print(
        f"Done. {inserted} row(s) inserted, {updated} row(s) updated "
        f"({len(translations)} keys, en + fa)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
