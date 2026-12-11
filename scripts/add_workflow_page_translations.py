"""Seed translations for the Service Requests and Workflow Designer pages.

Both templates already route their labels through ``get_translation()``, but
most of the keys had no Persian row, so ``fa`` sessions fell back to English.
This script fills only missing/empty rows and never overwrites curated text.

Usage::

    python scripts/add_workflow_page_translations.py
"""

import os
import sys

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from add_supply_chain_translations import build_connection  # noqa: E402

TRANSLATIONS = {
    # ---------------------------------------------------------------- service
    "service.open": ("Open", "باز"),
    "service.in_progress": ("In Progress", "در حال انجام"),
    "service.resolved": ("Resolved", "حل‌شده"),
    "service.closed": ("Closed", "بسته"),
    "service.under_warranty": ("Under Warranty", "تحت گارانتی"),
    "service.out_of_warranty": ("Out of Warranty", "خارج از گارانتی"),
    "service.search": ("Search", "جستجو"),
    "service.search_placeholder": ("Search...", "جستجو..."),
    "service.status": ("Status", "وضعیت"),
    "service.warranty_status": ("Warranty", "گارانتی"),
    "service.priority": ("Priority", "اولویت"),
    "service.request_number": ("Request #", "شماره درخواست"),
    "service.customer": ("Customer", "مشتری"),
    "service.serial_number": ("Serial #", "شماره سریال"),
    "service.product": ("Product", "محصول"),
    "service.issue_type": ("Issue Type", "نوع مشکل"),
    "service.assigned_to": ("Assigned To", "واگذارشده به"),
    "service.serial_placeholder": ("Enter serial number...", "شماره سریال را وارد کنید..."),
    "service.issue_description": ("Issue Description", "شرح مشکل"),
    "service.attachments": ("Attachments", "پیوست‌ها"),
    "service.attachments_placeholder": ("File paths or URLs", "مسیر فایل یا نشانی اینترنتی"),
    "service.technician": ("Technician", "تکنسین"),
    "service.notes": ("Notes", "یادداشت‌ها"),
    "service.resolution": ("Resolution", "راه‌حل"),
    "service.cost": ("Cost", "هزینه"),
    "service.unassigned": ("Unassigned", "بدون تخصیص"),
    "service.not_resolved": ("Not resolved yet", "هنوز حل نشده"),
    "service.no_technicians": ("No technicians available", "تکنسینی موجود نیست"),
    "service.error_loading_technicians": ("Error loading technicians", "خطا در بارگذاری تکنسین‌ها"),
    "service.error_loading_details": ("Error loading request details", "خطا در بارگذاری جزئیات درخواست"),
    "service.unknown_error": ("Unknown error", "خطای ناشناخته"),
    "service.confirm_close": ("Close this request?", "این درخواست بسته شود؟"),
    "global.yes": ("Yes", "بله"),
    "global.no": ("No", "خیر"),
    "service.request_detail": ("Request Detail", "جزئیات درخواست"),
    "service.priority.critical": ("Critical", "بحرانی"),
    "service.priority.high": ("High", "بالا"),
    "service.priority.medium": ("Medium", "متوسط"),
    "service.priority.low": ("Low", "پایین"),
    "service.status.open": ("Open", "باز"),
    "service.status.in_progress": ("In Progress", "در حال انجام"),
    "service.status.resolved": ("Resolved", "حل‌شده"),
    "service.status.closed": ("Closed", "بسته"),
    "service.issue.mechanical": ("Mechanical", "مکانیکی"),
    "service.issue.electrical": ("Electrical", "برقی"),
    "service.issue.performance": ("Performance", "عملکرد"),
    "service.issue.installation": ("Installation", "نصب"),
    "service.issue.calibration": ("Calibration", "کالیبراسیون"),
    "service.issue.software": ("Software", "نرم‌افزار"),
    "service.issue.other": ("Other", "سایر"),
    # ------------------------------------------------------- workflow designer
    "workflow.designer.total": ("Total Workflows", "کل گردش‌کارها"),
    "workflow.designer.active": ("Active Workflows", "گردش‌کارهای فعال"),
    "workflow.designer.pending": ("Pending Activations", "فعال‌سازی‌های در انتظار"),
    "workflow.designer.steps_total": ("Total Steps", "کل مراحل"),
    "workflow.designer.definitions": ("Workflow Definitions", "تعریف گردش‌کارها"),
    "workflow.designer.code": ("Code", "کد"),
    "workflow.designer.name": ("Name", "نام"),
    "workflow.designer.module": ("Module", "ماژول"),
    "workflow.designer.entity_type": ("Entity Type", "نوع موجودیت"),
    "workflow.designer.version": ("Version", "نسخه"),
    "workflow.designer.status": ("Status", "وضعیت"),
    "workflow.designer.workflow": ("Workflow", "گردش‌کار"),
    "workflow.designer.name_local": ("Workflow Name (Farsi)", "نام گردش‌کار (فارسی)"),
    "workflow.designer.create_new_version": (
        "Create new version (instead of updating current)",
        "ایجاد نسخه جدید (به‌جای به‌روزرسانی نسخه فعلی)",
    ),
    "workflow.designer.no_steps": ("No steps defined", "مرحله‌ای تعریف نشده"),
    "workflow.designer.reorder_hint": (
        "Use the ▲ ▼ buttons to reorder steps.",
        "برای جابه‌جایی مراحل از دکمه‌های ▲ ▼ استفاده کنید.",
    ),
    "workflow.designer.add_steps_to_visualize": (
        "Add steps to see the visual workflow representation.",
        "برای مشاهده نمایش گرافیکی، مرحله اضافه کنید.",
    ),
    "workflow.designer.applicable_to": ("Applicable To", "قابل اعمال بر"),
    "workflow.designer.step": ("Step", "مرحله"),
    "workflow.designer.step_name": ("Step Name", "نام مرحله"),
    "workflow.designer.step_name_local": ("Step Name (Farsi)", "نام مرحله (فارسی)"),
    "workflow.designer.role": ("Role", "نقش"),
    "workflow.designer.days": ("days", "روز"),
    "workflow.designer.due": ("Due", "مهلت"),
    "workflow.designer.condition": ("Condition", "شرط"),
    "workflow.designer.unassigned": ("Unassigned", "بدون تخصیص"),
    "workflow.designer.confirm_deactivate": ("Deactivate this workflow?", "این گردش‌کار غیرفعال شود؟"),
    "workflow.designer.confirm_delete_step": ("Delete this step?", "این مرحله حذف شود؟"),
    "workflow.designer.json": ("JSON", "JSON"),
    "workflow.designer.field": ("Field", "فیلد"),
    "workflow.designer.value": ("Value", "مقدار"),
    "workflow.designer.key_example": ("Key (e.g., projects)", "کلید (مثلاً projects)"),
    "workflow.designer.value_example": ("Value (JSON array or string)", "مقدار (آرایه JSON یا رشته)"),
    "workflow.designer.click_add_step": ("Click Add Step.", "روی افزودن مرحله کلیک کنید."),
    "workflow.designer.action_type": ("Action Type", "نوع اقدام"),
    "workflow.designer.approval_type": ("Approval Type", "نوع تأیید"),
    "workflow.designer.any_approver": ("Any approver", "هر تأییدکننده"),
    "workflow.designer.all_approvers": ("All approvers", "همه تأییدکنندگان"),
    "workflow.designer.due_days": ("Due Days (optional)", "مهلت (روز) (اختیاری)"),
    "workflow.designer.condition_expression": (
        "Condition Expression (optional)",
        "عبارت شرط (اختیاری)",
    ),
    "workflow.designer.required": (
        "Required (must be completed to progress)",
        "الزامی (برای پیشرفت باید تکمیل شود)",
    ),
    "workflow.designer.import_workflow": ("Import Workflow JSON", "ورود JSON گردش‌کار"),
    "workflow.designer.condition_examples": ("Condition Examples", "نمونه‌های شرط"),
    "workflow.designer.condition_help": (
        "Conditions allow you to restrict when this workflow is applicable based on entity data.",
        "شرایط به شما امکان می‌دهد زمان اعمال این گردش‌کار را بر اساس داده‌های موجودیت محدود کنید.",
    ),
    "workflow.designer.explanation": ("Explanation", "توضیح"),
    "workflow.designer.condition_example1": (
        'Only if department is "QC"',
        'فقط اگر واحد سازمانی "QC" باشد',
    ),
    "workflow.designer.condition_example2": (
        "Only if order total > 1000",
        "فقط اگر مبلغ سفارش بیش از ۱۰۰۰ باشد",
    ),
    "workflow.designer.condition_example3": (
        'Only if priority is "high"',
        'فقط اگر اولویت "بالا" باشد',
    ),
    "workflow.designer.applicable_examples": (
        "Applicable To Examples",
        "نمونه‌های قابل اعمال بر",
    ),
    "workflow.designer.applicable_help": (
        "Define which projects, products, or customers this workflow applies to.",
        "مشخص کنید این گردش‌کار برای کدام پروژه‌ها، محصولات یا مشتریان اعمال می‌شود.",
    ),
    "workflow.designer.applicable_example1": (
        "Only for specific projects",
        "فقط برای پروژه‌های مشخص",
    ),
    "workflow.designer.applicable_example2": (
        "Only for specific products",
        "فقط برای محصولات مشخص",
    ),
    "workflow.designer.edit_workflow": ("Edit Workflow", "ویرایش گردش‌کار"),
    "workflow.designer.status_active": ("Active", "فعال"),
    "workflow.designer.status_archived": ("Archived", "بایگانی‌شده"),
    "workflow.designer.status_draft": ("Draft", "پیش‌نویس"),
    # filter operators
    "workflow.designer.contains": ("contains", "شامل"),
    # module labels
    "workflow.module.quality": ("Quality", "کیفیت"),
    "workflow.module.production": ("Production", "تولید"),
    "workflow.module.purchasing": ("Purchasing", "خرید"),
    "workflow.module.sales": ("Sales", "فروش"),
    "workflow.module.supply_chain": ("Supply Chain", "زنجیره تأمین"),
    "workflow.module.manufacturing": ("Manufacturing", "ساخت و تولید"),
    "workflow.module.finance": ("Finance", "مالی"),
    "workflow.module.engineering": ("Engineering", "مهندسی"),
    # entity labels
    "workflow.entity.quality_plan": ("Quality Plan", "برنامه کیفیت"),
    "workflow.entity.defect": ("Defect", "نقص"),
    "workflow.entity.document": ("Document", "سند"),
    "workflow.entity.purchase_order": ("Purchase Order", "سفارش خرید"),
    "workflow.entity.sales_order": ("Sales Order", "سفارش فروش"),
    "workflow.entity.job_order": ("Job Order", "دستور کار"),
    "workflow.entity.production_order": ("Production Order", "دستور تولید"),
    "workflow.entity.ncr": ("NCR", "NCR"),
    "workflow.entity.capa": ("CAPA", "CAPA"),
    "workflow.entity.audit": ("Audit", "ممیزی"),
    "workflow.entity.service_request": ("Service Request", "درخواست سرویس"),
    "workflow.entity.expense_report": ("Expense Report", "گزارش هزینه"),
    # step action types
    "workflow.action.approval": ("✓ Approval", "✓ تأیید"),
    "workflow.action.review": ("⟳ Review", "⟳ بررسی"),
    "workflow.action.signoff": ("✍ Sign-off", "✍ امضا"),
    "workflow.action.notification": ("🔔 Notification", "🔔 اطلاع‌رسانی"),
    "workflow.action.condition": ("❓ Condition", "❓ شرط"),
    "workflow.action.enter_data": ("✏️ Enter Data", "✏️ ورود داده"),
    "workflow.action.assign": ("👤 Assign", "👤 تخصیص"),
}


def main():
    conn = build_connection()
    cur = conn.cursor()
    inserted = updated = 0
    try:
        for key, (english, persian) in TRANSLATIONS.items():
            for language, value in (("en", english), ("fa", persian)):
                row = cur.execute(
                    "SELECT Value FROM t_Translations "
                    "WHERE translation_key=? AND Language=?",
                    (key, language),
                ).fetchone()
                if row and row[0] and str(row[0]).strip():
                    continue
                if row:
                    cur.execute(
                        "UPDATE t_Translations SET Value=? "
                        "WHERE translation_key=? AND Language=?",
                        (value, key, language),
                    )
                    updated += 1
                else:
                    cur.execute(
                        "INSERT INTO t_Translations "
                        "(translation_key, Language, Value, TranslationKey) "
                        "VALUES (?, ?, ?, ?)",
                        (key, language, value, key),
                    )
                    inserted += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    print(
        f"{inserted} row(s) inserted, {updated} empty row(s) filled, "
        f"{len(TRANSLATIONS)} key(s) checked"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
