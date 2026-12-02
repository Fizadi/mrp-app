"""Seed English + Persian translations used by /workflow/my-tasks.

The page reads its labels through ``get_translation`` (server side) and
``window.i18n`` (client side), both backed by ``t_Translations``.  The
``workflow.my_tasks.*`` namespace was English-only, so the page stayed in
English after switching to Persian.

This script is idempotent: it updates ``Value`` for an existing
``(translation_key, Language)`` pair and inserts the pair when missing.
Safe to re-run after changing any text below.

Usage:
    python scripts/add_workflow_translations.py
"""

import os
import sys

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - dotenv ships with the app requirements
    load_dotenv = None

import pyodbc


TRANSLATIONS = {
    # ---- Page chrome / KPI cards -------------------------------------------
    "workflow.my_tasks.title": ("My Tasks", "وظایف من"),
    "workflow.my_tasks.pending": ("Pending", "در انتظار"),
    "workflow.my_tasks.due_week": ("Due This Week", "سررسید این هفته"),
    "workflow.my_tasks.overdue": ("Overdue", "عقب‌افتاده"),
    "workflow.my_tasks.completed_today": ("Completed Today", "تکمیل‌شده امروز"),

    # ---- Filters / table headers -------------------------------------------
    "workflow.my_tasks.search": ("Search", "جستجو"),
    "workflow.my_tasks.search_placeholder": (
        "Search by task, workflow...",
        "جستجو بر اساس وظیفه، گردش کار...",
    ),
    "workflow.my_tasks.module": ("Module", "ماژول"),
    "workflow.my_tasks.status": ("Status", "وضعیت"),
    "workflow.my_tasks.priority": ("Priority", "اولویت"),
    "workflow.my_tasks.workflow": ("Workflow", "گردش کار"),
    "workflow.my_tasks.step": ("Step", "مرحله"),
    "workflow.my_tasks.entity": ("Entity", "موجودیت"),
    "workflow.my_tasks.due_date": ("Due Date", "تاریخ سررسید"),

    # ---- Actions -----------------------------------------------------------
    "workflow.my_tasks.approve": ("Approve", "تأیید"),
    "workflow.my_tasks.reject": ("Reject", "رد"),
    "workflow.my_tasks.complete": ("Complete", "تکمیل"),
    "workflow.my_tasks.view": ("View", "مشاهده"),
    "workflow.my_tasks.delegate": ("Delegate", "واگذاری"),

    # ---- Delegate modal ----------------------------------------------------
    "workflow.my_tasks.new_assignee": ("New Assignee", "مسئول جدید"),
    "workflow.my_tasks.reason": ("Reason", "دلیل"),
    "workflow.my_tasks.reason_placeholder": (
        "Reason for delegation...",
        "دلیل واگذاری...",
    ),
    "workflow.my_tasks.current_assignee": ("Current Assignee", "مسئول فعلی"),
    "workflow.my_tasks.comment": ("Comment", "نظر"),
    "workflow.my_tasks.comment_placeholder": ("Add a comment...", "افزودن نظر..."),
    "workflow.my_tasks.task_detail": ("Task Detail", "جزئیات وظیفه"),
    "workflow.my_tasks.task_id": ("Task ID", "شناسه وظیفه"),

    # ---- Row rendering / messages (client side) ---------------------------
    "workflow.my_tasks.step_number": ("Step {n}", "مرحله {n}"),
    "workflow.my_tasks.step_type.approval": ("Approval", "تأیید"),
    "workflow.my_tasks.step_type.task": ("Task", "وظیفه"),
    "workflow.my_tasks.step_type.review": ("Review", "بررسی"),
    "workflow.my_tasks.confirm_approve": (
        "Approve this task?",
        "این وظیفه تأیید شود؟",
    ),
    "workflow.my_tasks.confirm_reject": (
        "Reject this task?",
        "این وظیفه رد شود؟",
    ),
    "workflow.my_tasks.reason_prompt": ("Reason for rejection:", "دلیل رد:"),
    "workflow.my_tasks.select_user": (
        "Please select a user",
        "لطفاً یک کاربر انتخاب کنید",
    ),
    "workflow.my_tasks.error_loading_users": (
        "Error loading users",
        "خطا در بارگذاری کاربران",
    ),
    "workflow.my_tasks.unknown_response": (
        "Unknown response format",
        "قالب پاسخ نامشخص است",
    ),
    "workflow.my_tasks.view_coming_soon": (
        "View task {id} - Feature coming soon",
        "مشاهده وظیفه {id} - به‌زودی",
    ),
    "workflow.my_tasks.approve_success": (
        "Task approved successfully",
        "وظیفه با موفقیت تأیید شد",
    ),
    "workflow.my_tasks.reject_success": (
        "Task rejected successfully",
        "وظیفه با موفقیت رد شد",
    ),
    "workflow.my_tasks.delegate_success": (
        "Task delegated successfully",
        "وظیفه با موفقیت واگذار شد",
    ),
    "workflow.my_tasks.failed": ("Failed", "ناموفق"),

    # ---- Status values (raw API values are English) -----------------------
    "workflow.closed": ("Closed", "بسته‌شده"),
    "workflow.open": ("Open", "باز"),
    "workflow.overdue": ("Overdue", "معوق"),

    # ---- Priority values ---------------------------------------------------
    "priority_critical": ("Critical", "بحرانی"),
    "priority_high": ("High", "زیاد"),
    "priority_medium": ("Medium", "متوسط"),
    "priority_low": ("Low", "کم"),

    # ---- Module names ------------------------------------------------------
    "module.manufacturing": ("Manufacturing", "تولید"),
    "module.quality": ("Quality", "کیفیت"),
    "module.engineering": ("Engineering", "مهندسی"),
    "module.supply_chain": ("Supply Chain", "زنجیره تأمین"),
    "module.finance": ("Finance", "مالی"),
    "module.general": ("General", "عمومی"),
    "module.hr": ("Human Resources", "منابع انسانی"),

    # ---- Entity types (raw API values are English) ------------------------
    "entity.document": ("Document", "سند"),
    "entity.production_order": ("Production Order", "سفارش تولید"),
    "entity.defect": ("Defect", "نقص"),
    "entity.quality_plan": ("Quality Plan", "برنامه کیفیت"),

    # ---- Legacy flat keys kept for compatibility --------------------------
    "workflow_my_tasks_view": ("View", "مشاهده"),
    "workflow_my_tasks_approve": ("Approve", "تأیید"),
    "workflow_my_tasks_reject": ("Reject", "رد"),
    "workflow_my_tasks_delegate": ("Delegate", "واگذاری"),
    "workflow_my_tasks_complete": ("Complete", "تکمیل"),
}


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
    inserted = updated = 0
    try:
        conn = build_connection()
    except Exception as exc:
        print(f"ERROR: cannot connect to the database: {exc}")
        return 1

    try:
        cur = conn.cursor()
        for key, (english, persian) in TRANSLATIONS.items():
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
        f"({len(TRANSLATIONS)} keys, en + fa)."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
