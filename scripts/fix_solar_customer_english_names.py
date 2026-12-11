"""Give the SheedSun (tenant 9) demo customers an English name.

The bilingual model in ``t_companies`` is:

    Name    -> English / default name
    NameFa  -> Farsi name

The tenant 9 customers were imported from Rahkaran with the Farsi name in
*both* columns, so an English page had no English name to display.  This
script only replaces ``Name`` while it still equals the original imported
Farsi value; a name that has already been edited in the UI is left alone.

Run from the project root:

    python scripts/fix_solar_customer_english_names.py
"""

import os
import sys

import pyodbc

sys.stdout.reconfigure(encoding="utf-8")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.core.db_config import get_db_connection_string  # noqa: E402

# companyID -> (original imported Farsi name, English name)
CUSTOMERS = {
    "CUST-SOLAR-001": ("مزرعه خورشیدی شیراز", "Shiraz Solar Farm"),
    "CUST-SOLAR-002": ("پارک فتوولتائیک یزد", "Yazd Photovoltaic Park"),
    "CUST-SOLAR-003": ("شرکت تجدیدپذیر کرمان", "Kerman Renewable Energy Co."),
    "RK-PARTY-104": ("نیروگاه خورشیدی اصفهان", "Isfahan Solar Power Plant"),
    "RK-PARTY-105": ("انرژی سبز تبریز", "Tabriz Green Energy"),
    "RK-PARTY-201": ("صنایع پنل پارس", "Pars Panel Industries"),
    "RK-PARTY-202": ("اینورترسازان البرز", "Alborz Inverter Manufacturers"),
    "RK-PARTY-203": ("سازه‌های فلزی سپاهان", "Sepahan Metal Structures"),
    "RK-PARTY-204": ("کابل و سیم شفق", "Shafaq Cable & Wire"),
    "RK-PARTY-205": ("پیمانکاری نصب نور خورشید", "Noor Solar Installation Contractors"),
}

TENANT_ID = 9


def main():
    conn = pyodbc.connect(get_db_connection_string(), timeout=10)
    try:
        cur = conn.cursor()
        updated = 0
        skipped = 0
        for company_id, (original_name, english_name) in CUSTOMERS.items():
            cur.execute(
                """
                UPDATE t_companies
                   SET Name = ?,
                       NameFa = COALESCE(NULLIF(NameFa, ''), ?)
                 WHERE companyID = ?
                   AND TenantID = ?
                   AND Name = ?
                """,
                english_name,
                original_name,
                company_id,
                TENANT_ID,
                original_name,
            )
            if cur.rowcount:
                updated += cur.rowcount
                print(f"  updated {company_id}: {english_name}")
            else:
                # The English name was already applied on an earlier run.
                # Still fill a missing Farsi name without touching Name.
                cur.execute(
                    """
                    UPDATE t_companies
                       SET NameFa = ?
                     WHERE companyID = ?
                       AND TenantID = ?
                       AND (NameFa IS NULL OR NameFa = '')
                    """,
                    original_name,
                    company_id,
                    TENANT_ID,
                )
                if cur.rowcount:
                    updated += cur.rowcount
                    print(f"  filled NameFa for {company_id}: {original_name}")
                else:
                    skipped += 1
                    print(f"  skipped {company_id} (already changed or missing)")
        conn.commit()
        print(f"\n{updated} row(s) updated, {skipped} skipped")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
