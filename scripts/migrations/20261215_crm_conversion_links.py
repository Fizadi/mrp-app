"""Minimal schema support for CRM opportunity conversion links.

Adds only nullable linkage columns/type alignments needed so opportunity
documents/contacts/tasks/activities can be associated with a converted
project without changing existing table contracts.

Usage:
    python scripts/migrations/20261215_crm_conversion_links.py          # dry run
    python scripts/migrations/20261215_crm_conversion_links.py --apply  # apply
"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pyodbc  # noqa: E402
from app.core.db_config import get_db_connection_string  # noqa: E402


DDL = [
    # Link existing opportunity-related records to the converted project while
    # preserving their original OpportunityID relationship.
    ("t_OpportunityContact", "ProjectID", "ALTER TABLE dbo.t_OpportunityContact ADD ProjectID nvarchar(50) NULL"),
    ("t_OpportunityTask", "ProjectID", "ALTER TABLE dbo.t_OpportunityTask ADD ProjectID nvarchar(50) NULL"),
    ("t_OpportunityActivity", "ProjectID", "ALTER TABLE dbo.t_OpportunityActivity ADD ProjectID nvarchar(50) NULL"),
    ("t_ActivityDocument", "ProjectID", "ALTER TABLE dbo.t_ActivityDocument ADD ProjectID nvarchar(50) NULL"),
    # Existing document write code scopes by TenantID; live table was missing it.
    ("t_ActivityDocument", "TenantID", "ALTER TABLE dbo.t_ActivityDocument ADD TenantID int NULL"),
]

# Align document ID columns with the nvarchar(50) IDs used by CRM tables so
# documents can be attached to both GUID and legacy numeric opportunities.
TYPE_ALIGNMENTS = [
    ("t_ActivityDocument", "OpportunityID",
     "ALTER TABLE dbo.t_ActivityDocument ALTER COLUMN OpportunityID nvarchar(50) NULL"),
    ("t_ActivityDocument", "ActivityID",
     "ALTER TABLE dbo.t_ActivityDocument ALTER COLUMN ActivityID nvarchar(50) NULL"),
]

TRANSLATIONS = [
    ('crm.opportunities.converting', 'en', 'Converting...'),
    ('crm.opportunities.converting', 'fa', 'در حال تبدیل...'),
    ('crm.opportunities.convert_quote_success', 'en', 'Quote ready'),
    ('crm.opportunities.convert_quote_success', 'fa', 'پیش‌فاکتور آماده شد'),
    ('crm.opportunities.convert_project_success', 'en', 'Project ready'),
    ('crm.opportunities.convert_project_success', 'fa', 'پروژه آماده شد'),
    ('crm.opportunities.convert_failed', 'en', 'Conversion failed'),
    ('crm.opportunities.convert_failed', 'fa', 'تبدیل ناموفق بود'),
    ('crm.opportunities.convert_loading', 'en', 'Loading conversion details...'),
    ('crm.opportunities.convert_loading', 'fa', 'در حال بارگذاری جزئیات تبدیل...'),
    ('crm.opportunities.convert_preview_quote', 'en', 'Quote Preview & Confirmation'),
    ('crm.opportunities.convert_preview_quote', 'fa', 'پیش‌نمایش و تأیید پیش‌فاکتور'),
    ('crm.opportunities.convert_preview_project', 'en', 'Project Preview & Confirmation'),
    ('crm.opportunities.convert_preview_project', 'fa', 'پیش‌نمایش و تأیید پروژه'),
    ('crm.opportunities.convert_confirm_quote', 'en', 'Confirm & Create Quote'),
    ('crm.opportunities.convert_confirm_quote', 'fa', 'تأیید و ایجاد پیش‌فاکتور'),
    ('crm.opportunities.convert_open_quote', 'en', 'Open Existing Draft'),
    ('crm.opportunities.convert_open_quote', 'fa', 'باز کردن پیش‌نویس موجود'),
    ('crm.opportunities.convert_confirm_project', 'en', 'Confirm & Create Project'),
    ('crm.opportunities.convert_confirm_project', 'fa', 'تأیید و ایجاد پروژه'),
    ('crm.opportunities.convert_open_project', 'en', 'Open Existing Project'),
    ('crm.opportunities.convert_open_project', 'fa', 'باز کردن پروژه موجود'),
    ('crm.opportunities.convert_customer', 'en', 'Customer'),
    ('crm.opportunities.convert_customer', 'fa', 'مشتری'),
    ('crm.opportunities.convert_select_customer', 'en', 'Select customer'),
    ('crm.opportunities.convert_select_customer', 'fa', 'انتخاب مشتری'),
    ('crm.opportunities.convert_subject', 'en', 'Quote Subject'),
    ('crm.opportunities.convert_subject', 'fa', 'موضوع پیش‌فاکتور'),
    ('crm.opportunities.convert_valid_until', 'en', 'Valid Until'),
    ('crm.opportunities.convert_valid_until', 'fa', 'معتبر تا'),
    ('crm.opportunities.convert_tax_rate', 'en', 'Tax Rate (%)'),
    ('crm.opportunities.convert_tax_rate', 'fa', 'نرخ مالیات (٪)'),
    ('crm.opportunities.convert_copy_products', 'en', 'Copy opportunity products'),
    ('crm.opportunities.convert_copy_products', 'fa', 'کپی محصولات فرصت'),
    ('crm.opportunities.convert_project_name', 'en', 'Project Name'),
    ('crm.opportunities.convert_project_name', 'fa', 'نام پروژه'),
    ('crm.opportunities.convert_project_name_local', 'en', 'Project Name (Persian)'),
    ('crm.opportunities.convert_project_name_local', 'fa', 'نام پروژه (فارسی)'),
    ('crm.opportunities.convert_description', 'en', 'Description'),
    ('crm.opportunities.convert_description', 'fa', 'توضیحات'),
    ('crm.opportunities.convert_description_local', 'en', 'Description (Persian)'),
    ('crm.opportunities.convert_description_local', 'fa', 'توضیحات (فارسی)'),
    ('crm.opportunities.convert_project_number', 'en', 'Project Number'),
    ('crm.opportunities.convert_project_number', 'fa', 'شماره پروژه'),
    ('crm.opportunities.convert_project_type', 'en', 'Project Type'),
    ('crm.opportunities.convert_project_type', 'fa', 'نوع پروژه'),
    ('crm.opportunities.convert_status', 'en', 'Status'),
    ('crm.opportunities.convert_status', 'fa', 'وضعیت'),
    ('crm.opportunities.convert_priority', 'en', 'Priority'),
    ('crm.opportunities.convert_priority', 'fa', 'اولویت'),
    ('crm.opportunities.convert_priority_high', 'en', 'High'),
    ('crm.opportunities.convert_priority_high', 'fa', 'زیاد'),
    ('crm.opportunities.convert_priority_medium', 'en', 'Medium'),
    ('crm.opportunities.convert_priority_medium', 'fa', 'متوسط'),
    ('crm.opportunities.convert_priority_low', 'en', 'Low'),
    ('crm.opportunities.convert_priority_low', 'fa', 'کم'),
    ('crm.opportunities.convert_project_manager', 'en', 'Project Manager'),
    ('crm.opportunities.convert_project_manager', 'fa', 'مدیر پروژه'),
    ('crm.opportunities.convert_start_date', 'en', 'Start Date'),
    ('crm.opportunities.convert_start_date', 'fa', 'تاریخ شروع'),
    ('crm.opportunities.convert_end_date', 'en', 'End Date'),
    ('crm.opportunities.convert_end_date', 'fa', 'تاریخ پایان'),
    ('crm.opportunities.convert_budget', 'en', 'Budget'),
    ('crm.opportunities.convert_budget', 'fa', 'بودجه'),
    ('crm.opportunities.convert_currency', 'en', 'Currency'),
    ('crm.opportunities.convert_currency', 'fa', 'ارز'),
    ('crm.opportunities.convert_notes', 'en', 'Notes'),
    ('crm.opportunities.convert_notes', 'fa', 'یادداشت‌ها'),
    ('crm.opportunities.convert_notes_local', 'en', 'Notes (Persian)'),
    ('crm.opportunities.convert_notes_local', 'fa', 'یادداشت‌ها (فارسی)'),
    ('crm.opportunities.convert_subject_local', 'en', 'Quote Subject (Persian)'),
    ('crm.opportunities.convert_subject_local', 'fa', 'موضوع پیش‌فاکتور (فارسی)'),
    ('crm.opportunities.convert_summary', 'en', 'Opportunity Information'),
    ('crm.opportunities.convert_summary', 'fa', 'اطلاعات فرصت'),
    ('crm.opportunities.convert_products_preview', 'en', 'Products to Copy'),
    ('crm.opportunities.convert_products_preview', 'fa', 'محصولات قابل کپی'),
    ('crm.opportunities.convert_related_preview', 'en', 'Related Records to Link'),
    ('crm.opportunities.convert_related_preview', 'fa', 'سوابق مرتبط برای اتصال'),
    ('crm.opportunities.convert_no_products', 'en', 'No opportunity products to copy.'),
    ('crm.opportunities.convert_no_products', 'fa', 'محصولی برای کپی از فرصت وجود ندارد.'),
    ('crm.opportunities.convert_existing_draft', 'en', 'A draft quote already exists for this opportunity.'),
    ('crm.opportunities.convert_existing_draft', 'fa', 'یک پیش‌نویس پیش‌فاکتور برای این فرصت وجود دارد.'),
    ('crm.opportunities.convert_existing_draft_new', 'en', 'Create a new draft instead'),
    ('crm.opportunities.convert_existing_draft_new', 'fa', 'ایجاد پیش‌نویس جدید'),
    ('crm.opportunities.convert_existing_project', 'en', 'This opportunity is already linked to a project.'),
    ('crm.opportunities.convert_existing_project', 'fa', 'این فرصت قبلاً به یک پروژه متصل شده است.'),
    ('crm.opportunities.convert_value', 'en', 'Opportunity Value'),
    ('crm.opportunities.convert_value', 'fa', 'ارزش فرصت'),
    ('crm.opportunities.convert_expected_close', 'en', 'Expected Close Date'),
    ('crm.opportunities.convert_expected_close', 'fa', 'تاریخ بستن مورد انتظار'),
    ('crm.opportunities.convert_products_count', 'en', 'Products'),
    ('crm.opportunities.convert_products_count', 'fa', 'محصولات'),
    ('crm.opportunities.convert_contacts_count', 'en', 'Contacts'),
    ('crm.opportunities.convert_contacts_count', 'fa', 'مخاطبین'),
    ('crm.opportunities.convert_tasks_count', 'en', 'Tasks'),
    ('crm.opportunities.convert_tasks_count', 'fa', 'وظایف'),
    ('crm.opportunities.convert_activities_count', 'en', 'Activities'),
    ('crm.opportunities.convert_activities_count', 'fa', 'فعالیت‌ها'),
    ('crm.opportunities.convert_documents_count', 'en', 'Documents'),
    ('crm.opportunities.convert_documents_count', 'fa', 'اسناد'),
    ('crm.opportunities.convert_customer_required', 'en', 'Customer is required'),
    ('crm.opportunities.convert_customer_required', 'fa', 'مشتری الزامی است'),
    ('crm.opportunities.convert_subject_required', 'en', 'Quote subject is required'),
    ('crm.opportunities.convert_subject_required', 'fa', 'موضوع پیش‌فاکتور الزامی است'),
    ('crm.opportunities.convert_project_name_required', 'en', 'Project name is required'),
    ('crm.opportunities.convert_project_name_required', 'fa', 'نام پروژه الزامی است'),
    ('crm.opportunities.convert_product', 'en', 'Product'),
    ('crm.opportunities.convert_product', 'fa', 'محصول'),
    ('crm.opportunities.convert_qty', 'en', 'Qty'),
    ('crm.opportunities.convert_qty', 'fa', 'تعداد'),
    ('crm.opportunities.convert_unit_price', 'en', 'Unit Price'),
    ('crm.opportunities.convert_unit_price', 'fa', 'قیمت واحد'),
    ('crm.opportunities.convert_line_total', 'en', 'Line Total'),
    ('crm.opportunities.convert_line_total', 'fa', 'جمع ردیف'),
    ('crm.opportunities.convert_no_customer', 'en', 'No customer linked'),
    ('crm.opportunities.convert_no_customer', 'fa', 'مشتری متصل نشده'),
]


def _translation_exists(conn, key, lang):
    row = conn.execute(
        "SELECT 1 FROM dbo.t_Translations "
        "WHERE translation_key=? AND Language=?",
        (key, lang),
    ).fetchone()
    return row is not None


def _column_info(conn, table, column):
    row = conn.execute(
        "SELECT DATA_TYPE, CHARACTER_MAXIMUM_LENGTH, IS_NULLABLE "
        "FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA='dbo' AND TABLE_NAME=? AND COLUMN_NAME=?",
        (table, column),
    ).fetchone()
    return tuple(row) if row else None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true', help='Apply DDL (default: dry run)')
    args = parser.parse_args()

    conn = pyodbc.connect(get_db_connection_string(), timeout=30, autocommit=False)
    try:
        cur = conn.cursor()
        actions = []
        for table, column, sql in DDL:
            info = _column_info(conn, table, column)
            if info is None:
                actions.append(('ADD', table, column, sql))
            else:
                print(f"SKIP {table}.{column}: already exists ({info})")

        for table, column, sql in TYPE_ALIGNMENTS:
            info = _column_info(conn, table, column)
            if info and str(info[0]).lower() != 'nvarchar':
                actions.append(('ALTER', table, column, sql))
            else:
                print(f"SKIP {table}.{column}: already compatible ({info})")

        translations_to_add = []
        for key, lang, value in TRANSLATIONS:
            if _translation_exists(conn, key, lang):
                print(f"SKIP translation {key} [{lang}]: already exists")
            else:
                translations_to_add.append((key, lang, value))

        if not actions and not translations_to_add:
            print('Nothing to do.')
            return

        for kind, table, column, sql in actions:
            print(f"{kind} {table}.{column}: {sql}")
        for key, lang, value in translations_to_add:
            print(f"INSERT translation {key} [{lang}] = {value}")

        if not args.apply:
            print('\nDry run only. Re-run with --apply to execute.')
            return

        for _, _, _, sql in actions:
            cur.execute(sql)
        for key, lang, value in translations_to_add:
            cur.execute(
                "INSERT INTO dbo.t_Translations "
                "(TranslationKey, translation_key, Language, Value) "
                "VALUES (?, ?, ?, ?)",
                (key, key, lang, value),
            )
        conn.commit()
        print(f"Applied {len(actions)} schema change(s) and "
              f"{len(translations_to_add)} translation row(s).")
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


if __name__ == '__main__':
    main()
