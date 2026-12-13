"""MRP data-source resolution.

Priority chain:
  1. staging  — stg_Rahkaran_* tables are fresh (< 24h) → use them
  2. own      — fall back to t_InventoryOnHand / t_PurchaseOrder / t_SalesOrder
  3. simulation — read-only from either source, results go to a sandbox run
"""
from datetime import datetime, timedelta
from sqlalchemy import text


def _max_sync_age_hours(conn, tenant_id=None):
    """Return max age (hours) of this tenant's newest stg_Rahkaran_* LastSyncAt, or None if empty.

    Staging tables are shared by every tenant in one database, so freshness must be
    evaluated per tenant; a fresh sync for tenant 9 must not hide the fact that the
    current tenant has no staging rows at all.
    """
    tenant_clause = "WHERE TenantID = :tenant_id" if tenant_id not in (None, 0) else ""
    sql = text(f"""
        SELECT MAX(DATEDIFF(MINUTE, LastSyncAt, SYSDATETIME())) / 60.0
        FROM (
            SELECT MAX(LastSyncAt) AS LastSyncAt FROM dbo.stg_Rahkaran_Inventory {tenant_clause}
            UNION ALL SELECT MAX(LastSyncAt) FROM dbo.stg_Rahkaran_PurchaseOrder {tenant_clause}
            UNION ALL SELECT MAX(LastSyncAt) FROM dbo.stg_Rahkaran_SalesOrder {tenant_clause}
            UNION ALL SELECT MAX(LastSyncAt) FROM dbo.stg_Rahkaran_PriceList {tenant_clause}
            UNION ALL SELECT MAX(LastSyncAt) FROM dbo.stg_Rahkaran_CurrencyRate {tenant_clause}
        ) x
    """)
    params = {} if tenant_id in (None, 0) else {'tenant_id': tenant_id}
    return conn.execute(sql, params).scalar()


def resolve_source(engine, mode='staging', tenant_id=9):
    """Return {'demand_table', 'supply_table', 'po_table', 'source_mode'}.
    source_mode is one of: 'staging', 'own_tables', 'own_tables_fallback'."""
    if mode == 'simulation_own':
        return {
            'demand_table': 't_SalesOrder',
            'supply_table': 't_InventoryOnHand',
            'po_table': 't_PurchaseOrder',
            'source_mode': 'own_tables',
        }

    # Try staging first
    try:
        with engine.connect() as conn:
            age_h = _max_sync_age_hours(conn, tenant_id=tenant_id)
            if age_h is not None and age_h <= 24:
                return {
                    'demand_table': 'stg_Rahkaran_SalesOrder',
                    'supply_table': 'stg_Rahkaran_Inventory',
                    'po_table': 'stg_Rahkaran_PurchaseOrder',
                    'source_mode': 'staging',
                }
            # staging empty or stale → fall back
            return {
                'demand_table': 't_SalesOrder',
                'supply_table': 't_InventoryOnHand',
                'po_table': 't_PurchaseOrder',
                'source_mode': 'own_tables_fallback',
            }
    except Exception as e:
        print(f"⚠️ resolve_source fell back after error: {e}")
        return {
            'demand_table': 't_SalesOrder',
            'supply_table': 't_InventoryOnHand',
            'po_table': 't_PurchaseOrder',
            'source_mode': 'own_tables_fallback',
        }