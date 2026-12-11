"""Seed en/fa labels for the engineering product detail page.

Idempotent: safe to re-run.

Usage::

    python scripts/add_product_detail_translations.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from add_supply_chain_translations import build_connection, upsert  # noqa: E402

TRANSLATIONS = {
    "engineering.product_detail.title": ("Product Details", "جزئیات محصول"),
    "engineering.product_detail.back": ("Back to Products", "بازگشت به محصولات"),
    "engineering.product_detail.loading": (
        "Loading product details...",
        "در حال بارگذاری جزئیات محصول...",
    ),
    "engineering.product_detail.load_error": (
        "Could not load product details.",
        "بارگذاری جزئیات محصول ممکن نشد.",
    ),
    "engineering.product_detail.not_found": (
        "Product not found",
        "محصول یافت نشد",
    ),
    "engineering.product_detail.overview": ("Overview", "نمای کلی"),
    "engineering.product_detail.bom": ("BOM Components", "اجزای درخت محصول"),
    "engineering.product_detail.where_used": ("Where Used", "کاربرد در محصولات"),
    "engineering.product_detail.inventory": ("Inventory", "موجودی"),
    "engineering.product_detail.suppliers": ("Suppliers & Pricing", "تأمین‌کنندگان و قیمت‌ها"),
    "engineering.product_detail.projects": ("Projects", "پروژه‌ها"),
    "engineering.product_detail.general": ("General Information", "اطلاعات عمومی"),
    "engineering.product_detail.planning_quality": ("Planning & Quality", "برنامه‌ریزی و کیفیت"),
    "engineering.product_detail.notes": ("Notes", "یادداشت‌ها"),
    "engineering.product_detail.quick_notes": ("Quick Notes", "یادداشت سریع"),
    "engineering.product_detail.critical_points": (
        "Critical Quality Points",
        "نقاط بحرانی کیفیت",
    ),
    "engineering.product_detail.quantity": ("Quantity", "مقدار"),
    "engineering.product_detail.operation": ("Operation", "عملیات"),
    "engineering.product_detail.scrap_factor": ("Scrap Factor", "ضریب ضایعات"),
    "engineering.product_detail.status": ("Status", "وضعیت"),
    "engineering.product_detail.parent": ("Parent Product", "محصول والد"),
    "engineering.product_detail.on_hand": ("On Hand", "موجودی فعلی"),
    "engineering.product_detail.components": ("BOM Components", "اجزای محصول"),
    "engineering.product_detail.total_qty": ("Total Quantity", "مجموع مقدار"),
    "engineering.product_detail.warehouse": ("Warehouse", "انبار"),
    "engineering.product_detail.batch": ("Batch", "دسته"),
    "engineering.product_detail.unit_cost": ("Unit Cost", "بهای واحد"),
    "engineering.product_detail.currency": ("Currency", "ارز"),
    "engineering.product_detail.date": ("Date", "تاریخ"),
    "engineering.product_detail.supplier_prices": ("Supplier Prices", "قیمت تأمین‌کنندگان"),
    "engineering.product_detail.supplier": ("Supplier", "تأمین‌کننده"),
    "engineering.product_detail.unit_price": ("Unit Price", "بهای واحد"),
    "engineering.product_detail.min_qty": ("Min Qty", "حداقل مقدار"),
    "engineering.product_detail.effective": ("Effective", "تاریخ اعتبار"),
    "engineering.product_detail.expiry": ("Expiry", "تاریخ انقضا"),
    "engineering.product_detail.price_history": ("Price History", "تاریخچه قیمت"),
    "engineering.product_detail.price": ("Price", "قیمت"),
    "engineering.product_detail.price_type": ("Price Type", "نوع قیمت"),
    "engineering.product_detail.project": ("Project", "پروژه"),
    "engineering.product_detail.required_qty": ("Required Qty", "مقدار مورد نیاز"),
    "engineering.product_detail.delivery_date": ("Delivery Date", "تاریخ تحویل"),
    "engineering.product_detail.install_sequence": ("Installation Sequence", "ترتیب نصب"),
    "engineering.product_detail.site_location": ("Site Location", "محل نصب"),
    "engineering.product_detail.product_id": ("Product ID", "شناسه محصول"),
    "engineering.product_detail.name_en": ("English Name", "نام انگلیسی"),
    "engineering.product_detail.name_fa": ("Persian Name", "نام فارسی"),
    "engineering.product_detail.category": ("Category", "دسته‌بندی"),
    "engineering.product_detail.default_warehouse": ("Default Warehouse", "انبار پیش‌فرض"),
    "engineering.product_detail.default_supplier": ("Default Supplier", "تأمین‌کننده پیش‌فرض"),
    "engineering.product_detail.rahkaran": ("Rahkaran Part ID", "شناسه کالای راهکاران"),
    "engineering.product_detail.created": ("Created", "تاریخ ایجاد"),
    "engineering.product_detail.updated": ("Updated", "تاریخ به‌روزرسانی"),
    "engineering.product_detail.modified_by": ("Modified By", "آخرین ویرایش‌کننده"),
    "engineering.product_detail.manufactured": ("Manufactured", "ساختنی"),
    "engineering.product_detail.engineering_item": ("Engineering Item", "قلم مهندسی"),
    "engineering.product_detail.configurable": ("Configurable", "قابل پیکربندی"),
    "engineering.product_detail.inspection": ("Inspection Required", "نیازمند بازرسی"),
    "engineering.product_detail.quality_risk": ("Quality Risk Level", "سطح ریسک کیفیت"),
    "engineering.product_detail.quality_criticality": ("Quality Criticality", "بحرانیت کیفیت"),
    "engineering.product_detail.costing_method": ("Costing Method", "روش بهای تمام‌شده"),
    "engineering.product_detail.planning_priority": ("Planning Priority", "اولویت برنامه‌ریزی"),
    "engineering.product_detail.planning_fence": (
        "Planning Time Fence (days)",
        "افق زمانی برنامه‌ریزی (روز)",
    ),
    "engineering.product_detail.demand_fence": (
        "Demand Time Fence (days)",
        "افق زمانی تقاضا (روز)",
    ),
    "engineering.product_detail.yes": ("Yes", "بله"),
    "engineering.product_detail.no": ("No", "خیر"),
    "engineering.product_detail.no_bom": (
        "No BOM components defined",
        "هیچ جزء محصولی تعریف نشده است",
    ),
    "engineering.product_detail.no_where_used": (
        "Not used in any BOM",
        "در هیچ درخت محصولی استفاده نشده است",
    ),
    "engineering.product_detail.no_inventory": (
        "No inventory records",
        "رکوردی برای موجودی ثبت نشده است",
    ),
    "engineering.product_detail.no_suppliers": (
        "No supplier prices",
        "قیمتی از تأمین‌کننده ثبت نشده است",
    ),
    "engineering.product_detail.no_price_history": (
        "No price history",
        "تاریخچه قیمتی ثبت نشده است",
    ),
    "engineering.product_detail.no_projects": (
        "Not linked to any project",
        "به هیچ پروژه‌ای متصل نیست",
    ),
    "engineering.product_detail.preferred": ("Preferred", "ترجیحی"),
    # Shared status label surfaced by the product detail Project tab.
    "global.planned": ("Planned", "برنامه‌ریزی شده"),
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
