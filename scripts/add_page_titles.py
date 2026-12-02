"""Give every page a translated browser-tab title.

Model: ``templates/quality/plan_assignment.html``, which uses

    {% block title %}{{ get_translation('auto.qlt_title', 'Product Quality Plans') }}{% endblock %}

base.html renders that block inside ``<title> ... | {{ tenant_company_name }}</title>``,
so a Persian session gets the Persian title in the browser tab.

This script:
  * adds a ``{% block title %}`` to pages that had none,
  * replaces hard-coded English titles with ``get_translation(...)``,
  * seeds the ``en`` + ``fa`` rows in ``t_Translations``.

Idempotent: re-running only rewrites the same block content.

Usage:
    python scripts/add_page_titles.py
"""

import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

# path -> (translation_key, English title, Persian title)
TITLES = {
    # ---- project -------------------------------------------------------
    "project/customer_project_detail.html": (
        "project.customer_project.title", "Customer Project", "پروژه مشتری"),
    "project/customer_projects_list.html": (
        "project.customer_projects.title", "Customer Projects", "پروژه‌های مشتری"),
    "project/product_tree.html": (
        "project.product_tree.title", "Project Product Tree", "درخت محصول پروژه"),
    "project/project_bom.html": (
        "project.bom.title", "Project BOM", "فهرست مواد پروژه (BOM)"),
    "project/project_boq.html": (
        "boq.title", "Bill of Quantities", "فهرست مقادیر"),
    "project/project_certificate_detail.html": (
        "certificate.detail_title", "Progress Certificate", "گواهی پیشرفت"),
    "project/project_certificates_list.html": (
        "certificate.list_title", "Progress Certificates", "گواهی‌های پیشرفت"),
    "project/project_dashboard.html": (
        "project.dashboard.title", "Project Dashboard", "داشبورد پروژه"),
    "project/project_deliverables.html": (
        "project.deliverables.title", "Project Deliverables", "تحویل‌دادنی‌های پروژه"),
    "project/project_milestones.html": (
        "project.milestones.title", "Project Milestones", "نقاط عطف پروژه"),
    "project/project_ms_integration.html": (
        "ms_project.title", "MS Project Integration", "یکپارچه‌سازی MS Project"),
    "project/project_portfolio.html": (
        "project.portfolio.title", "Project Portfolio", "سبد پروژه‌ها"),
    "project/project_resources.html": (
        "project.resources.title", "Resource Allocation", "تخصیص منابع"),

    # ---- admin ---------------------------------------------------------
    "admin/audit_log.html": ("admin.audit_log.title", "Audit Log", "گزارش ممیزی"),
    "admin/document_type_detail.html": (
        "admin.document_type.detail_title", "Document Type Details", "جزئیات نوع سند"),
    "admin/document_types.html": (
        "admin.document_types.title", "Document Types", "انواع سند"),
    "admin/external_users.html": (
        "admin.external_users.title", "External Users (Portal Accounts)",
        "کاربران خارجی (حساب‌های پورتال)"),
    "admin/internal_users.html": (
        "admin.internal_users.title", "Internal Users Administration",
        "مدیریت کاربران داخلی"),
    "admin/portal_settings.html": (
        "admin.portal_settings.title", "Portal Settings", "تنظیمات پورتال"),
    "admin/project_roles.html": (
        "admin.project_roles.title", "Project Roles & Permissions",
        "نقش‌ها و مجوزهای پروژه"),
    "admin/role_permissions.html": (
        "admin.role_permissions.title", "Role & Permissions", "نقش‌ها و مجوزها"),
    "admin/system_config.html": (
        "admin.system_config.title", "System Configuration", "پیکربندی سیستم"),

    # ---- auth ----------------------------------------------------------
    "auth/login.html": ("auth.login.title", "Login - SCM", "ورود به سیستم - SCM"),
    "auth/portal_login.html": (
        "auth.portal_login.title", "Supplier Portal Login",
        "ورود به پورتال تأمین‌کنندگان"),
    "login.html": ("auth.login.title", "Login - SCM", "ورود به سیستم - SCM"),

    # ---- crm -----------------------------------------------------------
    "crm/ai_test.html": (
        "crm.ai_test.title", "AI Parser Test", "آزمون تجزیه‌گر هوش مصنوعی"),

    # ---- engineering ---------------------------------------------------
    "engineering/documents.html": (
        "engineering.documents.title", "Engineering Documents", "اسناد مهندسی"),
    "engineering/handover.html": (
        "engineering.handover.title", "Engineering Handover", "تحویل مهندسی"),
    "engineering/product_categories.html": (
        "engineering.product_categories.title", "Product Categories", "دسته‌بندی محصولات"),

    # ---- finance -------------------------------------------------------
    "finance/job_costing.html": (
        "finance.job_costing.title", "Job Costing", "بهای تمام‌شده سفارش"),

    # ---- manufacturing -------------------------------------------------
    "manufacturing/job_order_detail.html": (
        "manufacturing.job_order.detail_title", "Job Order Detail", "جزئیات سفارش کار"),

    # ---- quality -------------------------------------------------------
    "quality/audit_management.html": (
        "quality.audit_management.title", "Audit Management", "مدیریت ممیزی"),
    "quality/calibration_management.html": (
        "quality.calibration_management.title", "Calibration Management",
        "مدیریت کالیبراسیون"),
    "quality/capa.html": (
        "quality.capa.title", "CAPA - Corrective & Preventive Actions",
        "CAPA - اقدامات اصلاحی و پیشگیرانه"),
    "quality/certificates.html": (
        "quality.certificates.title", "Certificate Management", "مدیریت گواهی‌ها"),
    "quality/inspection_workbench.html": (
        "quality.inspection_workbench.title",
        "Inspection Workbench - Quality Management",
        "میز کار بازرسی - مدیریت کیفیت"),
    "quality/ncr_register.html": (
        "quality.ncr_register.title", "NCR Register - Quality Management",
        "ثبت NCR - مدیریت کیفیت"),
    "quality/project_quality_plans.html": (
        "quality.project_quality_plans.title",
        "Project Quality Plans - Quality Management",
        "برنامه‌های کیفیت پروژه - مدیریت کیفیت"),
    "quality/quality_templates.html": (
        "quality.templates.title", "Quality Templates", "قالب‌های کیفیت"),
    "quality/supplier_quality_plans.html": (
        "quality.supplier_quality_plans.title",
        "Supplier Quality Plans - Quality Management",
        "برنامه‌های کیفیت تأمین‌کننده - مدیریت کیفیت"),

    # ---- supply chain --------------------------------------------------
    "supply_chain/subcontract_orders.html": (
        "supply_chain.subcontract_orders.title", "Subcontract Purchase Orders",
        "سفارش‌های خرید پیمانکاری"),
    "supply_chain/suppliers.html": (
        "supply_chain.suppliers.title", "Supplier Management", "مدیریت تأمین‌کنندگان"),

    # ---- workflow ------------------------------------------------------
    "workflow/workflow_tasks.html": (
        "workflow.tasks.title", "My Tasks", "وظایف من"),
}

# Titles that append a runtime value, e.g. "Job Order Detail - JO-123".
SUFFIX = {
    "manufacturing/job_order_detail.html": " - {{ order_id }}",
}

# Title keys already used by existing pages that had no Persian row.
EXTRA_KEYS = {
    "admin.tenant_branding.title": ("Tenant branding", "برندینگ شرکت"),
    "admin.tenant_branding.edit_title": ("Edit branding", "ویرایش برندینگ"),
    "service.title": ("Service Requests", "درخواست‌های سرویس"),
    "workflow.designer.title": ("Workflow Designer", "طراح گردش کار"),
}

BLOCK = re.compile(r"\{%\s*block\s+title\s*%\}.*?\{%\s*endblock\s*%\}", re.S)
EXTENDS = re.compile(r"\{%\s*extends\s+[^%]+%\}[ \t]*\r?\n")


def render_block(key, english):
    safe = english.replace("'", "\\'")
    return "{%% block title %%}{{ get_translation('%s', '%s') }}{%% endblock %%}" % (key, safe)


def main():
    changed = 0
    for rel, (key, english, persian) in TITLES.items():
        path = os.path.join(ROOT, "templates", rel.replace("/", os.sep))
        if not os.path.exists(path):
            print(f"SKIP (missing): {rel}")
            continue

        text = open(path, encoding="utf-8", newline="", errors="ignore").read()
        block = render_block(key, english)
        if rel in SUFFIX:
            block = block.replace("{% endblock %}", SUFFIX[rel] + "{% endblock %}")

        if BLOCK.search(text):
            new_text, n = BLOCK.subn(block, text, count=1)
            action = "replaced"
        else:
            m = EXTENDS.search(text)
            if not m:
                print(f"SKIP (no extends): {rel}")
                continue
            new_text = text[: m.end()] + block + "\n" + text[m.end():]
            action = "added"

        if new_text != text:
            open(path, "w", encoding="utf-8", newline="").write(new_text)
            changed += 1
            print(f"{action}: {rel}  ->  {key}")

    print(f"\n{changed} template(s) updated")

    # ---- seed translations --------------------------------------------
    from add_supply_chain_translations import build_connection, upsert

    conn = build_connection()
    cur = conn.cursor()
    inserted = updated = 0
    seed = {}
    for key, english, persian in TITLES.values():
        seed[key] = (english, persian)
    seed.update(EXTRA_KEYS)
    for key, (english, persian) in seed.items():
        for language, value in (("en", english), ("fa", persian)):
            if upsert(cur, key, language, value) == "inserted":
                inserted += 1
            else:
                updated += 1
    conn.commit()
    conn.close()
    print(f"translations: {inserted} inserted, {updated} updated "
          f"({len(seed)} keys x en/fa)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
