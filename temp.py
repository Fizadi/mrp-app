"""Manual test harness for MRPEngine."""
import sys
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from app.core.db_config import get_db_connection_string
from app.services.mrp_service import MRPEngine


# --- 1. RUN_ID from argv (default TEST-001) ---
RUN_ID = sys.argv[1] if len(sys.argv) > 1 else 'TEST-001'


# --- 2. Engine ---
engine = create_engine(
    URL.create("mssql+pyodbc", query={"odbc_connect": get_db_connection_string()}),
    future=True
)


# --- 3. Clean previous run (idempotent) ---
with engine.begin() as conn:
    for tbl, col in [('t_MRPRunResults', 'RunID'),
                     ('t_MRPPegging',    'RunID'),
                     ('t_MRPExceptions', 'PlanningNumber'),
                     ('t_RunLogs',       'RunID')]:
        conn.execute(text(f"DELETE FROM {tbl} WHERE {col} = :rid"),
                     {'rid': RUN_ID})
    conn.execute(text("DELETE FROM t_PlanningRuns WHERE PlanningNumber = :rid"),
                 {'rid': RUN_ID})


# --- 4. Ensure planning run row exists ---
with engine.begin() as conn:
    conn.execute(text("""
        INSERT INTO t_PlanningRuns
            (PlanningNumber, RunDate, Status, Mode, IsSimulation, TenantID)
        VALUES (:pn, CONVERT(NVARCHAR(30), SYSDATETIME(), 120), 'Draft', 'Live', '0', 9)
    """), {'pn': RUN_ID})


# --- 5. Run MRP ---
mrp = MRPEngine(engine, RUN_ID, {
    'planningHorizonDays': 90,
    'tenant_id': 9,
    'mode': 'staging',
    'isSimulation': False,          # change to True to test simulation
    'description': 'Manual test',
})
mrp.run()


# --- 6. Verify ---
with engine.connect() as conn:
    print("\n--- t_MRPRunResults ---")
    row = conn.execute(text("""
        SELECT COUNT(*)                                                AS planned_orders,
               COUNT(DISTINCT ProductID)                               AS products,
               SUM(CASE WHEN ReleaseDateKey IS NOT NULL THEN 1 ELSE 0 END) AS with_release_date,
               SUM(CASE WHEN GrossRequirement IS NOT NULL THEN 1 ELSE 0 END) AS with_gross,
               SUM(CASE WHEN UnitPrice IS NOT NULL THEN 1 ELSE 0 END)  AS with_price
        FROM t_MRPRunResults WHERE RunID = :rid
    """), {'rid': RUN_ID}).mappings().first()
    print(dict(row))

    peg = conn.execute(text(
        "SELECT COUNT(*) FROM t_MRPPegging WHERE RunID = :rid"
    ), {'rid': RUN_ID}).scalar()
    print(f"\n--- t_MRPPegging --- {peg} rows")

    print("\n--- t_MRPExceptions by type ---")
    for r in conn.execute(text("""
        SELECT MessageType, COUNT(*) AS cnt
        FROM t_MRPExceptions WHERE PlanningNumber = :rid
        GROUP BY MessageType ORDER BY cnt DESC
    """), {'rid': RUN_ID}).mappings():
        print(f"  {r['MessageType']:25s} {r['cnt']}")

    print("\n--- t_PlanningRuns ---")
    run = conn.execute(text("""
        SELECT PlanningNumber, Status, Mode, SourceMode, HorizonDays, IsSimulation
        FROM t_PlanningRuns WHERE PlanningNumber = :rid
    """), {'rid': RUN_ID}).mappings().first()
    print(dict(run) if run else "(missing)")