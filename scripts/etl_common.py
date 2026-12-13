"""Shared helpers for all Rahkaran ETL scripts. SQL Server only.
Wraps app.core.db_config's ODBC string into a SQLAlchemy engine."""
import os
import sys
from datetime import datetime
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection, URL

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from app.core.db_config import get_db_connection_string  # noqa: E402

TENANT_ID = 9


def _make_engine(database=None):
    """Build a SQLAlchemy engine on top of the project's ODBC string.
    db_config returns a pyodbc-style ODBC string; we wrap it via
    URL.create(..., query={'odbc_connect': ...}) — SQLAlchemy's
    officially supported way to reuse an existing ODBC string."""
    odbc_str = get_db_connection_string(database=database) if database else get_db_connection_string()
    if not odbc_str or not isinstance(odbc_str, str):
        raise RuntimeError(f"db_config returned invalid ODBC string: {odbc_str!r}")
    url = URL.create("mssql+pyodbc", query={"odbc_connect": odbc_str})
    return create_engine(url, pool_pre_ping=True, future=True)


def get_connections():
    """Return (source_engine, target_engine).
    Source = Hamkaran_Database, Target = mrp_database."""
    src = _make_engine('Hamkaran_Database')
    tgt = _make_engine()  # default = MRP_database
    return src, tgt


def get_watermark(conn: Connection, target_table: str, source_name: str):
    """Last successful max(LastSyncAt) for this target+source, as INT YYYYMMDD."""
    sql = text("""
        SELECT MAX(WatermarkAfter) FROM dbo.t_EtlRunLog
        WHERE TargetName = :t AND SourceName = :s AND Status = 'Success'
    """)
    return conn.execute(sql, {'t': target_table, 's': source_name}).scalar()


def coerce_datekey(value):
    """Accept date/datetime/str/None -> INT YYYYMMDD or None."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return int(value.strftime('%Y%m%d'))
    if isinstance(value, int):
        return value
    s = str(value).strip()
    if len(s) >= 10:
        return int(s[:10].replace('-', '').replace('/', ''))
    return int(s)


def write_run_log(conn: Connection, *, script, source, target, tenant_id,
                  started, finished, read, inserted, updated, skipped,
                  status, error=None, wm_before=None, wm_after=None):
    conn.execute(text("""
        INSERT INTO dbo.t_EtlRunLog
        (ScriptName, SourceName, TargetName, TenantID, StartedAt, FinishedAt,
         RowsRead, RowsInserted, RowsUpdated, RowsSkipped, Status, ErrorMessage,
         WatermarkBefore, WatermarkAfter)
        VALUES (:script, :src, :tgt, :tid, :started, :finished,
                :read, :ins, :upd, :skip, :status, :err, :wmb, :wma)
    """), dict(script=script, src=source, tgt=target, tid=tenant_id,
               started=started, finished=finished, read=read,
               ins=inserted, upd=updated, skip=skipped, status=status,
               err=error, wmb=wm_before, wma=wm_after))


def log_data_quality_exception(conn: Connection, run_id, part_ref, msg):
    """Write to t_MRPExceptions so bad rows are visible in the UI."""
    conn.execute(text("""
        INSERT INTO dbo.t_MRPExceptions
        (PlanningNumber, ProductID, MessageType, Details, RunDate, Priority, DateKey, Status)
        VALUES (:pn, :pid, 'EtlDataQuality', :msg, :rd, 2, NULL, 'Open')
    """), dict(pn=f'ETL-{run_id}', pid=part_ref, msg=msg,
               rd=datetime.now().strftime('%Y-%m-%d %H:%M:%S')))


def upsert_batch(conn: Connection, table: str, rows: list, key_cols: list):
    """MERGE rows into table by key_cols. Returns (inserted, updated, skipped).
    NB: SQL Server MERGE requires a semi-colon terminator."""
    if not rows:
        return (0, 0, 0)
    all_cols = list(rows[0].keys())
    set_cols = [c for c in all_cols if c not in key_cols]
    key_match = " AND ".join([f"t.[{k}] = s.[{k}]" for k in key_cols])
    insert_cols = ", ".join(f"[{c}]" for c in all_cols)
    insert_vals = ", ".join(f"s.[{c}]" for c in all_cols)
    update_set  = ", ".join([f"t.[{c}] = s.[{c}]" for c in set_cols]) or "t.[x]=t.[x]"

    merge_sql = text(f"""
        MERGE dbo.[{table}] AS t
        USING (SELECT {', '.join(f':{c} AS [{c}]' for c in all_cols)}) AS s
        ON {key_match}
        WHEN MATCHED THEN UPDATE SET {update_set}
        WHEN NOT MATCHED THEN INSERT ({insert_cols}) VALUES ({insert_vals});
    """)
    inserted = updated = 0
    for row in rows:
        conn.execute(merge_sql, row)
        updated += 1  # conservative estimate; RowsRead is authoritative
    return (inserted, updated, 0)