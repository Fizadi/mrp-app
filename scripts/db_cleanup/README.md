# Database cleanup — unused/redundant tables

Script: `scripts/db_cleanup/cleanup_tables.py`
Audit date: 13 Dec 2026
Database: `MRP_database` on `.\SQLEXPRESS`

## Applied

Tiers **0, 1 and 3** were applied on **13 Dec 2026, 07:18**.
Result: **36 tables dropped, 0 failed**, 4,691 rows preserved in
`archive.<table>_20261213` and exported to `backups/db_cleanup_20261213_071830/`.

Tier 2 (17 never-read tables holding demo/reference rows) was **not** dropped.
It remains available in the script if you decide to remove it later.

## How candidates were chosen

A table is listed only when **all** of these are true:

1. its exact name has **zero references** in the repository
   (`app/**/*.py`, `templates/**/*.html`, `static/js/**/*.js`, `scripts/**/*.py|sql`,
   case-insensitive, whole-word match);
2. no foreign key points at it (the database has exactly one FK, between
   `t_DocumentCirculationThread` and `t_DocumentCirculationLine`, both kept);
3. the database has no views, stored procedures, functions or triggers that could
   reference it;
4. no table-level permission grant exists on it.

Empty tables that *are* referenced by code were deliberately excluded, because
dropping them would turn a working endpoint into a 500. Examples:
`t_NotificationSettings`, `t_EntityPermission`, `t_QualityPlanTemplateDetail`,
`t_ReceivingAttachments`, `t_Reminder`, `t_RFQ`, `t_RFQItem`, `t_RFQResponse`,
`t_SalesOrderLine`, `t_Shipments`, `t_ShipmentLines`, `t_SupplierScorecard`,
`t_JobOrderDocument`, `t_DocumentComment`, `t_DocumentRevisions`.

Also kept: `t_EngineeringParameterSet` / `t_EngineeringParameterValue`
(parameter feature), every `stg_Rahkaran_*` table (ETL/MRP), `DimDate`,
`t_EtlRunLog` and all MRP result tables.

## Tiers

| Tier | Meaning | Tables |
|------|---------|--------|
| 0 | SQLite migration artefacts (`sqlite_sequence`, `sqlite_stat1`) | 2 |
| 1 | Empty **and** zero code references | 27 |
| 2 | Never read by the app, but contain demo/reference rows | 17 |
| 3 | Explicit `*_backup_*` copies of older tables | 7 |

Total: 53 tables.

Tier 2 includes three tables you may prefer to keep as future reference data:
`t_Currency` (currency names/symbols), `t_FinancialPeriod` (Persian quarters)
and `t_DocumentECO` (seed links for a document-ECO tab whose endpoint is
currently missing). Remove them from the script's tier 2 list before applying if
you want to keep them.

## What the script does

For each table, in one transaction per table:

1. exports every row to `backups/db_cleanup_<timestamp>/<table>.csv`
   (UTF-8 with BOM, Excel-friendly);
2. copies the table to schema `archive` as
   `archive.<table>_<yyyymmdd>`, and verifies the row count;
3. `DROP TABLE dbo.<table>`;
4. writes `cleanup.log` with the row counts and result.

The default is a **dry run**. Nothing is exported, archived or dropped until
`--apply` is passed. A confirmation prompt is shown unless `--yes` is used.

## Commands

Dry run (recommended first):

```powershell
python scripts/db_cleanup/cleanup_tables.py --dry-run --tiers 0,1,2,3
```

Apply the safe tiers (empty + zero-reference tables):

```powershell
python scripts/db_cleanup/cleanup_tables.py --apply --tiers 0,1
```

Apply everything, including backup copies:

```powershell
python scripts/db_cleanup/cleanup_tables.py --apply --tiers 0,1,2,3 --yes
```

Useful flags:

- `--no-export` — skip CSV files (not recommended)
- `--no-archive` — skip the `archive` schema copy (not recommended)
- `--backup-dir <path>` — choose where the CSVs go

## Rollback

- CSV files are in `backups/db_cleanup_<timestamp>/`.
- The full table copy is in `archive.<table>_<yyyymmdd>` in the same database.
- Take a SSMS full backup before running with `--apply` for a database-level
  rollback point.

## Before you apply

- Confirm that no external BI/report, Excel workbook or integration reads any
  Tier 2/3 table directly. The repository scan cannot see outside consumers.
- Tier 3 tables are the project's own pre-fix snapshots; drop them only if you
  are comfortable relying on the CSV/archive copies.
- Restart is not required after dropping tables; the app does not create tables
  at startup.
