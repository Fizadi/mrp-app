#!/usr/bin/env python
"""Safe cleanup of unused tables in MRP_database.

Default is a dry run: it prints what would happen and changes nothing.

    python scripts/db_cleanup/cleanup_tables.py --dry-run
    python scripts/db_cleanup/cleanup_tables.py --apply --tiers 0,1
    python scripts/db_cleanup/cleanup_tables.py --apply --tiers 0,1,2,3 --yes

For every table it:
  1. exports all rows to  backups/db_cleanup_<timestamp>/<table>.csv
  2. copies the table to  archive.<table>_<yyyymmdd>  (same database, rollback copy)
  3. verifies the archive row count
  4. drops dbo.<table>
  5. writes a log file next to the CSVs

A full database backup in SSMS is still recommended before --apply.

Evidence used to build these tiers (December 2026):
  * zero references in app/*.py, templates/*.html, static/js/*.js and scripts/*.py|sql
    (case-insensitive, whole-word table-name search)
  * no foreign keys pointing at the table (only one FK exists in the DB and it is
    between the two circulation tables, which are not touched)
  * no views, stored procedures, functions or triggers in MRP_database
"""
import argparse
import csv
import os
import sys
from datetime import date, datetime
from decimal import Decimal

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from app.core.db_config import get_db_connection_string  # noqa: E402
import pyodbc  # noqa: E402

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))

# ---------------------------------------------------------------------------
# Tier 0 - SQLite migration artefacts. SQL Server never uses these.
# ---------------------------------------------------------------------------
TIERS = {
    '0': {
        'name': 'SQLite artefacts',
        'tables': {
            'sqlite_sequence': 'SQLite autoincrement bookkeeping, left over from migration',
            'sqlite_stat1':    'SQLite query-planner statistics, left over from migration',
        },
    },
    # Tier 1 - empty and unreferenced. Nothing to lose, nothing to break.
    '1': {
        'name': 'Empty + zero code references',
        'tables': {
            't_AlternativeBOM':            'BOM versioning never implemented; t_BOM is used',
            't_AlternativeRouting':        'Routing alternatives never implemented',
            't_BOMVersion':                'BOM version headers never implemented',
            't_Calibration':               'Calibration is stored in t_EquipmentMaintenance (MaintenanceType=Calibration)',
            't_CashFlowManualInputs':      'Finance cash flow uses t_CashFlowLine / t_CashFlowProjection',
            't_ComponentSpec':             'Superseded by t_EngineeringParameterDefinition/Value',
            't_CustomerInvoices':          'Invoicing is not implemented; project billing uses t_ProgressCertificate',
            't_CustomerItem':              'Customer tag/item register never implemented',
            't_CustomerItemTag':           'Child of the unused t_CustomerItem',
            't_DocumentBOMLinks':          'Document-BOM linking never implemented',
            't_DocumentRelations':         'Document relation graph never implemented',
            't_DocumentVersionLink':       'Old per-version client-approval sheet, unused',
            't_Employee':                  'HR module is not installed (hr module not found)',
            't_EngineeringToProduct':      'Superseded by direct ProductID / EngineeringEntityID columns',
            't_FinancialJournal':          'Accounting journal import never implemented',
            't_FinancialJournalImport':    'Accounting import log never implemented',
            't_ImportStaging':             'Generic import staging, superseded by stg_Rahkaran_*',
            't_InventoryProjections':      'MRP writes t_MRPRunResults instead',
            't_LoanPaymentSchedule':       'Loan scheduling never implemented',
            't_LoanSchedule':              'Loan scheduling never implemented',
            't_PaymentTermAnalysis':       'Payment-term analytics never implemented',
            't_ProjectItem':               'Project item/tag register never implemented',
            't_ProjectRoleAssignment':     'Project roles are stored in t_ProjectContact',
            't_QualityPerformance':        'Quality KPI table never populated or read',
            't_SupplierQualityPlan':       'Supplier quality plans never implemented',
            't_SupplierQuoteSubmission':   'RFQ responses use t_RFQResponse',
            't_SeedManifest':              'Seed-run log, not read by the app',
        },
    },
    # Tier 2 - contain demo/reference rows but are never read by the app.
    '2': {
        'name': 'Unused but contains rows',
        'tables': {
            't_AutomatedActions':          'Status-automation engine is not wired into any route',
            't_Currency':                  'Currency lookup unused; the app reads t_CurrencyRates',
            't_DocumentECO':               'Document-ECO links are not read (ECO tab endpoint is missing)',
            't_DocumentExchangeThread':    'Old customer-item exchange threads, superseded by circulation',
            't_EscalationRules':           'Escalation engine is not wired into any route',
            't_FinancialPeriod':           'Persian financial periods are not read by finance code',
            't_IndustryCompany':           'Industry-era branding, replaced by t_Tenants',
            't_InventoryProjectionScenarios': 'MRP scenarios are not read; MRP uses planning runs',
            't_ManufacturingConstraints':  'Constraint table is not read by the MRP engine',
            't_MasterProductionSchedule':  'MPS is not read; MRP reads forecasts and sales orders',
            't_ProductManufacturingParams':'Duplicate of t_Product manufacturing columns',
            't_ProjectRole':               'Project roles are stored in t_ProjectContact',
            't_SubcontractOperation':      'Subcontract operations use t_ProductionOrderPurchaseOrder',
            't_WorkflowAssignments':       'Not read; workflow uses t_Workflow / t_WorkflowDefinitions',
            't_WorkflowDelegation':        'Delegation feature not implemented',
            't_WorkflowTriggers':          'Trigger table not read; definitions carry the steps',
            't_MachineLayout':            'Machine coordinates already live in t_Machine (CoordinatesX/Y)',
        },
    },
    # Tier 3 - explicit backup copies. Not application tables.
    '3': {
        'name': 'Backup copies',
        'tables': {
            't_CurrencyRates_Backup_20261128':        'Pre-fix copy of t_CurrencyRates',
            't_DocumentRevisions_backup_20261209':     'Empty pre-fix copy of t_DocumentRevisions',
            't_ECO_backup_20261208':                    'Pre-fix copy of t_ECO',
            't_EngineeringDocument_backup_20261208':    'Pre-fix copy of t_EngineeringDocument',
            't_EngineeringDocument_backup_20261209':    'Pre-fix copy of t_EngineeringDocument',
            't_Product_backup_20261208':                'Pre-fix copy of t_Product',
            't_Translations_backup_20260917_141525':    'September translation snapshot',
        },
    },
}

# Deliberately kept: empty but referenced by code (dropping would break an endpoint)
# t_NotificationSettings, t_EntityPermission, t_QualityPlanTemplateDetail,
# t_ReceivingAttachments, t_Reminder, t_RFQ, t_RFQItem, t_RFQResponse,
# t_SalesOrderLine, t_Shipments, t_ShipmentLines, t_SupplierScorecard,
# t_JobOrderDocument, t_DocumentComment, t_DocumentRevisions.
# Also kept: t_EngineeringParameterSet/Value (parameter feature) and every stg_* table.


def qname(name):
    return '[' + name.replace(']', ']]') + ']'


def table_exists(cur, name):
    return cur.execute(
        "SELECT 1 FROM sys.tables WHERE name = ?", name
    ).fetchone() is not None


def row_count(cur, name):
    return cur.execute(f"SELECT COUNT(*) FROM dbo.{qname(name)}").fetchone()[0]


def fk_refs(cur, name):
    return cur.execute("""
        SELECT OBJECT_NAME(fk.parent_object_id)
        FROM sys.foreign_keys fk
        WHERE OBJECT_NAME(fk.referenced_object_id) = ?
    """, name).fetchall()


def csv_value(value):
    if value is None:
        return ''
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.hex()
    return value


def export_csv(cur, name, folder, log):
    path = os.path.join(folder, f'{name}.csv')
    cur.execute(f"SELECT * FROM dbo.{qname(name)}")
    columns = [d[0] for d in cur.description]
    with open(path, 'w', newline='', encoding='utf-8-sig') as fh:
        writer = csv.writer(fh)
        writer.writerow(columns)
        n = 0
        while True:
            batch = cur.fetchmany(1000)
            if not batch:
                break
            writer.writerows([[csv_value(v) for v in row] for row in batch])
            n += len(batch)
    log(f"  exported {n} rows -> {os.path.relpath(path, ROOT)}")
    return n


def archive_table(cur, name, schema, suffix, log):
    target = f'{name}_{suffix}'
    cur.execute("SELECT 1 FROM sys.schemas WHERE name = ?", schema)
    if not cur.fetchone():
        cur.execute(f"CREATE SCHEMA {qname(schema)}")
    exists = cur.execute(
        "SELECT 1 FROM sys.tables t JOIN sys.schemas s ON s.schema_id=t.schema_id "
        "WHERE s.name=? AND t.name=?", schema, target).fetchone()
    if exists:
        raise RuntimeError(f'archive.{target} already exists; refusing to overwrite')
    cur.execute(f"SELECT * INTO {qname(schema)}.{qname(target)} FROM dbo.{qname(name)}")
    archived = cur.execute(f"SELECT COUNT(*) FROM {qname(schema)}.{qname(target)}").fetchone()[0]
    log(f"  archived as {schema}.{target} ({archived} rows)")
    return target, archived


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--tiers', default='0,1', help='comma-separated tiers to process (default 0,1)')
    ap.add_argument('--apply', action='store_true', help='actually export/archive/drop')
    ap.add_argument('--dry-run', action='store_true', help='explicit no-op; this is the default')
    ap.add_argument('--yes', action='store_true', help='skip the interactive confirmation')
    ap.add_argument('--no-export', action='store_true', help='skip CSV export')
    ap.add_argument('--no-archive', action='store_true', help='skip the archive schema copy')
    ap.add_argument('--backup-dir', default=None, help='folder for CSV exports')
    args = ap.parse_args()

    selected = [t.strip() for t in args.tiers.split(',') if t.strip()]
    unknown = [t for t in selected if t not in TIERS]
    if unknown:
        sys.exit(f'unknown tier(s): {", ".join(unknown)}; valid: {", ".join(TIERS)}')

    stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_dir = args.backup_dir or os.path.join(ROOT, 'backups', f'db_cleanup_{stamp}')
    log_path = os.path.join(backup_dir, 'cleanup.log')
    os.makedirs(backup_dir, exist_ok=True)

    lines = []
    def log(msg):
        print(msg)
        lines.append(msg)
        with open(log_path, 'w', encoding='utf-8') as fh:
            fh.write('\n'.join(lines) + '\n')

    log(f"MRP table cleanup — {'APPLY' if args.apply else 'DRY RUN'} — {stamp}")
    log(f"tiers: {', '.join(selected)}")
    log(f"backup folder: {os.path.relpath(backup_dir, ROOT)}")

    conn = pyodbc.connect(get_db_connection_string(), timeout=60, autocommit=False)
    cur = conn.cursor()
    suffix = datetime.now().strftime('%Y%m%d')

    plan = []
    for tier in selected:
        info = TIERS[tier]
        log(f"\n== Tier {tier} — {info['name']}")
        for name, reason in info['tables'].items():
            if not table_exists(cur, name):
                log(f"  SKIP {name}: not present")
                continue
            n = row_count(cur, name)
            fks = fk_refs(cur, name)
            if fks:
                log(f"  SKIP {name}: referenced by FK(s) {[r[0] for r in fks]}")
                continue
            log(f"  OK   {name} ({n} rows) — {reason}")
            plan.append((tier, name, n))

    log(f"\n{len(plan)} table(s) selected.")
    if not args.apply:
        log("\nDry run only. Re-run with --apply --tiers ... --yes to execute.")
        conn.close()
        return

    if not args.yes:
        answer = input(f"\nDrop {len(plan)} table(s) after export/archive? Type DROP to continue: ")
        if answer.strip() != 'DROP':
            log("Cancelled by user.")
            conn.close()
            return

    dropped, failed = [], []
    for tier, name, n in plan:
        log(f"\n-- {name} ({n} rows)")
        try:
            if not args.no_export:
                export_csv(cur, name, backup_dir, log)
            if not args.no_archive:
                target, archived = archive_table(cur, name, 'archive', suffix, log)
                if archived != n:
                    raise RuntimeError(f'archive row mismatch: source {n}, archive {archived}')
            cur.execute(f"DROP TABLE dbo.{qname(name)}")
            conn.commit()
            log(f"  dropped dbo.{name}")
            dropped.append(name)
        except Exception as exc:
            conn.rollback()
            log(f"  FAILED: {exc}")
            failed.append((name, str(exc)))

    log(f"\nDone. dropped={len(dropped)} failed={len(failed)}")
    if failed:
        for name, err in failed:
            log(f"  {name}: {err}")
    log(f"CSV + log: {os.path.relpath(backup_dir, ROOT)}")
    conn.close()


if __name__ == '__main__':
    main()
