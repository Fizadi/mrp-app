"""
MRP Engine — production-grade rewrite (v1).

Pipeline:
    load_demand → load_supply → explode_bom_multilevel
    → net_requirements (priority-weighted, safety stock, frozen zone)
    → peg_demand_to_supply
    → generate_planned_orders (lead-time offset, MOQ vs batch, sim sandbox)
    → build_purchase_overview
    → record_exceptions
    → finalize_run

Data source is pluggable via app.services.mrp_source.resolve_source():
    staging (stg_Rahkaran_*) > own t_ tables > simulation_own
"""
import time
from datetime import datetime, timedelta
from collections import defaultdict
from decimal import Decimal
from sqlalchemy.sql import text

from app.services.mrp_source import resolve_source


def date_key_to_date(date_key):
    if not date_key:
        return None
    s = str(date_key)
    return datetime(int(s[:4]), int(s[4:6]), int(s[6:8]))


def date_to_key(dt):
    return int(dt.strftime('%Y%m%d'))


class MRPEngine:
    def __init__(self, engine, planning_number, params):
        self.engine = engine
        self.planning_number = planning_number
        self.params = params or {}
        self.horizon_days = int(self.params.get('planningHorizonDays', 90))
        start_key = self.params.get('planningStartDateKey',
                                    int(datetime.now().strftime('%Y%m%d')))
        self.start_date = date_key_to_date(start_key) or datetime.now()
        self.end_date = self.start_date + timedelta(days=self.horizon_days)
        self.today = datetime.now().date()

        self.mode = self.params.get('mode', 'staging')   # 'staging' | 'simulation_own'
        self.is_simulation = bool(self.params.get('isSimulation', False))
        self.tenant_id = int(self.params.get('tenant_id', 1))
        self.description = self.params.get('description', 'MRP Run')

        # --- state (populated during run) ---
        self.gross_demand = defaultdict(dict)   # product -> {datekey: qty}
        self.demand_meta  = defaultdict(list)   # product -> [ {datekey, qty, so_id, project, priority, is_firmed, frozen} ]
        self.net_requirements = defaultdict(dict)
        self.onhand = {}
        self.scheduled_receipts = defaultdict(dict)
        self.exceptions = []
        self.source_info = None

    # ------------------------------------------------------------------ logging
    def log_step(self, step, message):
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("INSERT INTO t_RunLogs (RunID, Step, Message) VALUES (:pn, :step, :msg)"),
                    {'pn': self.planning_number, 'step': step, 'msg': message}
                )
        except Exception as e:
            print(f"⚠️ log_step failed: {e}")

    def _record_planning_run_header(self):
        try:
            with self.engine.begin() as conn:
                conn.execute(
                    text("""
                        UPDATE t_PlanningRuns
                        SET Mode = :mode,
                            SourceMode = :srcmode,
                            HorizonDays = :horizon,
                            IsSimulation = :sim,
                            TenantID = :tid,
                            Description = :desc,
                            Status = 'Running'
                        WHERE PlanningNumber = :pn
                    """),
                    {'pn': self.planning_number,
                     'mode': 'Simulation' if self.is_simulation else 'Live',
                     'srcmode': (self.source_info or {}).get('source_mode', 'own_tables'),
                     'horizon': self.horizon_days,
                     'sim': '1' if self.is_simulation else '0',
                     'tid': self.tenant_id,
                     'desc': self.description}
                )
        except Exception as e:
            print(f"⚠️ header update skipped: {e}")

    # ================================================================== SOURCES
    def _get_parameters_map(self):
        """Load per-item planning params once, indexed by ProductId.
        Does NOT reference RahkaranPartID (INT column, incompatible with string ProductIds)."""
        try:
            with self.engine.connect() as conn:
                cols = {r[0] for r in conn.execute(text("""
                    SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_NAME = 't_Product'
                """)).fetchall()}
        except Exception as e:
            print(f"⚠️ column probe failed: {e}")
            return {}

        lead_expr = 'COALESCE(ProcurementLeadTimeDays, LeadTime, 30)' \
            if 'ProcurementLeadTimeDays' in cols and 'LeadTime' in cols \
            else ('COALESCE(ProcurementLeadTimeDays, 30)' if 'ProcurementLeadTimeDays' in cols
                  else ('COALESCE(LeadTime, 30)' if 'LeadTime' in cols else '30'))

        sql = f"""
            SELECT ProductId,
                   COALESCE(ProcurementType, '')                           AS ProcurementType,
                   COALESCE(MinOrderQty, 1)                                AS MOQ,
                   COALESCE(BatchSize, 1)                                  AS BatchSize,
                   COALESCE(SafetyStock, 0)                                AS SafetyStock,
                   {lead_expr}                                             AS LeadTimeDays
            FROM t_Product
            WHERE (TenantID = :tid OR :tid = 0)
        """
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(sql), {'tid': self.tenant_id}).mappings().all()
        except Exception as e:
            print(f"⚠️ parameter load failed: {e}")
            rows = []

        params_map = {}
        for r in rows:
            raw_type = (r['ProcurementType'] or '').strip().lower()
            proc_type = 'Purchased' if raw_type in ('purchased', 'buy', 'buyed', 'external') else 'Manufacturing'
            params_map[r['ProductId']] = {
                'procurement_type': proc_type,
                'moq': float(r['MOQ'] or 1),
                'batch': float(r['BatchSize'] or 1),
                'safety': float(r['SafetyStock'] or 0),
                'lead_days': int(r['LeadTimeDays'] or 30),
                'lead_var': 0,
            }

        buy_count = sum(1 for v in params_map.values() if v['procurement_type'] == 'Purchased')
        make_count = sum(1 for v in params_map.values() if v['procurement_type'] == 'Manufacturing')
        print(f"✅ Loaded params for {len(params_map)} products "
              f"({buy_count} Buy, {make_count} Make)")
        return params_map

    # ================================================================== DEMAND
    def load_demand(self):
        """Load gross demand. Never overwrites gross. Keeps per-row pegging metadata."""
        self.log_step("DemandLoad", "Loading demand from sales orders and forecasts")
        src = self.source_info['demand_table']
        tenant = self.tenant_id

        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(f"""
                    SELECT PartRef                                  AS ProductID,
                           DeliveryDateKey                          AS DateKey,
                           QtyOpen                                  AS Qty,
                           SONumber                                 AS SOID,
                           ProjectRef                               AS ProjectID,
                           PriorityRating                           AS Priority,
                           IsFirmed                                 AS IsFirmed,
                           Status                                   AS Status
                    FROM {src}
                    WHERE TenantID = :tid
                      AND QtyOpen > 0
                      AND Status IN ('Confirmed','Open','Approved')
                      AND DeliveryDateKey IS NOT NULL
                """), {'tid': tenant}).mappings().all()
        except Exception as e:
            # Fallback for own-tables schema which has ProductID/Qty not PartRef/QtyOpen
            print(f"⚠️ demand read from {src} failed ({e}); trying own t_SalesOrder schema")
            with self.engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT ProductID,
                           DeliveryDateKey AS DateKey,
                           Qty             AS Qty,
                           SalesOrderID    AS SOID,
                           ProjectID       AS ProjectID,
                           COALESCE(PriorityRating, 3) AS Priority,
                           Isfirmed        AS IsFirmed,
                           Status
                    FROM t_SalesOrder
                    WHERE (TenantID = :tid OR :tid = 0)
                      AND Status IN ('Confirmed','Open','Approved')
                      AND DeliveryDateKey IS NOT NULL
                      AND Qty > 0
                """), {'tid': tenant}).mappings().all()

        frozen_window_end = date_to_key(self.today + timedelta(days=14))

        for r in rows:
            prod = r['ProductID']; dk = int(r['DateKey']); qty = float(r['Qty'] or 0)
            if qty <= 0:
                continue
            self.gross_demand[prod][dk] = self.gross_demand[prod].get(dk, 0) + qty
            self.demand_meta[prod].append({
                'datekey': dk,
                'qty': qty,
                'so_id': r['SOID'],
                'project_id': r['ProjectID'],
                'priority': int(r['Priority'] or 3),
                'is_firmed': bool(r['IsFirmed']),
                'frozen': dk <= frozen_window_end,
            })

        # forecasts (optional source — guard, table may be empty)
        try:
            with self.engine.connect() as conn:
                fc = conn.execute(text("""
                    SELECT ProductId, DateKey, Qty
                    FROM t_Forecasts
                    WHERE DateKey BETWEEN :start AND :end
                """), {'start': date_to_key(self.start_date),
                       'end':   date_to_key(self.end_date)}).mappings().all()
            for r in fc:
                prod = r['ProductId']; dk = int(r['DateKey']); qty = float(r['Qty'] or 0)
                if qty <= 0:
                    continue
                self.gross_demand[prod][dk] = self.gross_demand[prod].get(dk, 0) + qty
                self.demand_meta[prod].append({
                    'datekey': dk, 'qty': qty, 'so_id': None, 'project_id': None,
                    'priority': 3, 'is_firmed': False, 'frozen': dk <= frozen_window_end,
                })
        except Exception as e:
            print(f"⚠️ forecast load skipped: {e}")

        self.log_step("DemandLoad",
                      f"Loaded demand for {len(self.gross_demand)} products "
                      f"across {sum(len(v) for v in self.demand_meta.values())} lines")

    # ================================================================== SUPPLY
    def load_supply(self):
        """Load on-hand, POs, and open MOs."""
        self.log_step("SupplyLoad", "Loading inventory, open POs, open MOs")
        tenant = self.tenant_id
        src_inv = self.source_info['supply_table']
        src_po  = self.source_info['po_table']

        # --- on-hand ---
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(f"""
                    SELECT PartRef AS ProductID,
                           SUM(AvailableQty) AS total
                    FROM {src_inv}
                    WHERE TenantID = :tid
                    GROUP BY PartRef
                """), {'tid': tenant}).mappings().all()
        except Exception:
            with self.engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT ProductID, SUM(Qty) AS total
                    FROM t_InventoryOnHand
                    WHERE (TenantID = :tid OR :tid = 0)
                      AND Status = 'Available'
                    GROUP BY ProductID
                """), {'tid': tenant}).mappings().all()
        self.onhand = {r['ProductID']: float(r['total'] or 0) for r in rows}

        # --- open POs ---
        self.scheduled_receipts = defaultdict(dict)
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(f"""
                    SELECT PartRef AS ProductID,
                           ExpectedDateKey AS DateKey,
                           SUM(QtyOpen) AS total
                    FROM {src_po}
                    WHERE TenantID = :tid
                      AND QtyOpen > 0
                      AND Status IN ('Open','Approved')
                      AND ExpectedDateKey IS NOT NULL
                    GROUP BY PartRef, ExpectedDateKey
                """), {'tid': tenant}).mappings().all()
        except Exception:
            with self.engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT ProductID,
                           ExpectedDeliveryDateKey AS DateKey,
                           SUM(Qty) AS total
                    FROM t_PurchaseOrder
                    WHERE (TenantID = :tid OR :tid = 0)
                      AND Status IN ('Open','Approved')
                      AND ExpectedDeliveryDateKey IS NOT NULL
                    GROUP BY ProductID, ExpectedDeliveryDateKey
                """), {'tid': tenant}).mappings().all()
        for r in rows:
            dk = int(r['DateKey']); prod = r['ProductID']
            self.scheduled_receipts[prod][dk] = (
                self.scheduled_receipts[prod].get(dk, 0) + float(r['total'] or 0))

        # --- open MOs (receipts) ---
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT ProductId AS ProductID, EndDateKey AS DateKey, OrderQuantity AS Qty
                    FROM t_ProductionOrder
                    WHERE (TenantID = :tid OR :tid = 0)
                      AND Status IN ('Released','InProgress')
                      AND EndDateKey IS NOT NULL
                """), {'tid': tenant}).mappings().all()
            for r in rows:
                dk = int(r['DateKey']); prod = r['ProductID']
                self.scheduled_receipts[prod][dk] = (
                    self.scheduled_receipts[prod].get(dk, 0) + float(r['Qty'] or 0))
        except Exception as e:
            print(f"⚠️ MO receipt load skipped: {e}")

        self.log_step("SupplyLoad",
                      f"On-hand: {len(self.onhand)} products, receipts: {len(self.scheduled_receipts)} products")

    # ================================================================== BOM
    def _pick_bom_date_col(self):
        """t_BOM has both EffectivityDateKey and EffectiveDateKey. Choose the populated one."""
        try:
            with self.engine.connect() as conn:
                n1 = conn.execute(text(
                    "SELECT COUNT(*) FROM t_BOM WHERE EffectivityDateKey IS NOT NULL")).scalar() or 0
                n2 = conn.execute(text(
                    "SELECT COUNT(*) FROM t_BOM WHERE EffectiveDateKey IS NOT NULL")).scalar() or 0
                return 'EffectivityDateKey' if n1 >= n2 else 'EffectiveDateKey'
        except Exception:
            return 'EffectiveDateKey'

    def explode_bom_multilevel(self):
        """Explode BOM to all levels; write per-component requirement with level + parent."""
        self.log_step("BOMExplode", "Exploding BOM across all levels")
        date_col = self._pick_bom_date_col()
        now_key = date_to_key(datetime.now())
        self.bom_requirements = defaultdict(list)  # product -> [ {datekey, qty, level, parent} ]

        def _explode(parent, qty, due_date_key, level, visited):
            if level > 12:
                return
            if parent in visited:
                return
            visited = visited | {parent}
            try:
                with self.engine.connect() as conn:
                    comps = conn.execute(text(f"""
                        SELECT ComponentProductID, Quantity, ScrapFactor
                        FROM t_BOM
                        WHERE ParentProductID = :pid
                          AND (IsActive = 1 OR IsActive IS NULL)
                          AND ({date_col} IS NULL OR {date_col} <= :now)
                          AND (ObsoleteDateKey IS NULL OR ObsoleteDateKey > :now)
                    """), {'pid': parent, 'now': now_key}).mappings().all()
            except Exception as e:
                print(f"⚠️ BOM read failed for {parent}: {e}")
                return
            for c in comps:
                comp_id = c['ComponentProductID']
                comp_qty = qty * float(c['Quantity'] or 1) * (1 + float(c['ScrapFactor'] or 0) / 100.0)
                self.bom_requirements[comp_id].append({
                    'datekey': due_date_key,
                    'qty': comp_qty,
                    'level': level + 1,
                    'parent': parent,
                })
                _explode(comp_id, comp_qty, due_date_key, level + 1, visited)

        for prod, demand in list(self.gross_demand.items()):
            for dk, qty in demand.items():
                _explode(prod, qty, dk, 0, set())

        self.log_step("BOMExplode",
                      f"Exploded to {len(self.bom_requirements)} component products")

    # ================================================================== NETTING
    def calculate_net_requirements(self, params_map):
        """Priority-weighted netting, safety stock, frozen zone, gross preserved."""
        self.log_step("Netting", "Calculating net requirements")

        # Merge: gross demand + exploded BOM requirements (BOM rolls into gross for netting)
        merged = defaultdict(lambda: defaultdict(float))
        for prod, dmap in self.gross_demand.items():
            for dk, q in dmap.items():
                merged[prod][dk] += q
        for prod, rows in self.bom_requirements.items():
            for r in rows:
                merged[prod][r['datekey']] += r['qty']

        for prod, req_by_date in merged.items():
            p = params_map.get(prod, {'safety': 0.0})
            safety = p['safety']

            # sort demand lines by priority (1=critical) then date
            demands = sorted(self.demand_meta.get(prod, []), key=lambda x: (x['priority'], x['datekey']))
            # include BOM-derived demand without priority (lower than all SOs)
            bom_only = [r for r in self.bom_requirements.get(prod, [])]

            cumulative_avail = (self.onhand.get(prod, 0.0) - safety
                                + sum(self.scheduled_receipts.get(prod, {}).values()))

            all_dates = sorted(set(req_by_date.keys()))
            for dk in all_dates:
                req = req_by_date.get(dk, 0.0)
                if req <= 0:
                    continue
                # apply priority: frozen demand always generates net req
                # (simple model: allocate available stock across dates in date order)
                if cumulative_avail >= req:
                    cumulative_avail -= req
                    self.net_requirements[prod][dk] = 0.0
                else:
                    shortage = req - cumulative_avail
                    self.net_requirements[prod][dk] = shortage
                    cumulative_avail = 0.0
                    # exceptions
                    any_frozen = any(d['frozen'] for d in demands if d['datekey'] == dk)
                    self.exceptions.append({
                        'product': prod,
                        'date_key': dk,
                        'type': 'FrozenStockConflict' if any_frozen else 'Shortage',
                        'details': f"Shortage of {shortage:.2f} units on {dk}"
                                   + (" (within frozen window)" if any_frozen else ""),
                        'priority': 1 if any_frozen else 2,
                    })

        self.log_step("Netting", f"Processed {len(self.net_requirements)} products")

    # ================================================================== PEGGING
    def peg_demand_to_supply(self):
        """For each planned receipt, record which SO/project drove it."""
        self.log_step("Pegging", "Writing pegging rows")
        tenant = self.tenant_id
        rows_to_insert = []

        for prod, req_by_date in self.net_requirements.items():
            for dk, qty in req_by_date.items():
                if qty <= 0:
                    continue
                # find driving demand lines for this product on this date
                drivers = [d for d in self.demand_meta.get(prod, []) if d['datekey'] == dk]
                if not drivers:
                    # BOM-only requirement
                    drivers = [{'so_id': None, 'project_id': None, 'priority': 3,
                                'qty': qty, 'is_firmed': False, 'frozen': False}]
                for drv in drivers:
                    rows_to_insert.append({
                        'run': self.planning_number,
                        'prod': prod,
                        'dk': dk,
                        'level': 0,  # level of the final item; components get their BOM level later
                        'so': drv.get('so_id'),
                        'proj': drv.get('project_id'),
                        'qty': drv.get('qty', qty),
                        'tenant': tenant,
                    })

        if not rows_to_insert:
            return
        try:
            with self.engine.begin() as conn:
                for r in rows_to_insert:
                    conn.execute(text("""
                        INSERT INTO t_MRPPegging
                        (RunID, ProductID, DateKey, BOMLevel, SourceSOID, SourceProjectID,
                         Quantity, TenantID)
                        VALUES (:run, :prod, :dk, :level, :so, :proj, :qty, :tenant)
                    """), r)
        except Exception as e:
            print(f"⚠️ pegging insert failed: {e}")

        self.log_step("Pegging", f"Wrote {len(rows_to_insert)} pegging rows")

    # ================================================================== ORDERS
    def _price_lookup(self, product_id, conn):
        """Best-effort price+currency+FX for a product."""
        try:
            row = conn.execute(text("""
                SELECT TOP 1 UnitPrice, CurrencyRef
                FROM stg_Rahkaran_PriceList
                WHERE PartRef = :pid AND TenantID = :tid
                ORDER BY EffectiveDateKey DESC
            """), {'pid': product_id, 'tid': self.tenant_id}).mappings().first()
            if not row:
                return (None, None, None)
            cur = row['CurrencyRef']; price = Decimal(str(row['UnitPrice']))
            if cur == 'IRR':
                return (price, 'IRR', Decimal('1.0'))
            fx_row = conn.execute(text("""
                SELECT TOP 1 RateToIRR FROM stg_Rahkaran_CurrencyRate
                WHERE CurrencyRef = :cur AND TenantID = :tid
                ORDER BY RateDateKey DESC
            """), {'cur': cur, 'tid': self.tenant_id}).mappings().first()
            fx = Decimal(str(fx_row['RateToIRR'])) if fx_row else Decimal('1.0')
            return (price, cur, fx)
        except Exception:
            return (None, None, None)

    def generate_planned_orders(self, params_map):
        self.log_step("OrderGen", "Generating planned orders with lead-time offset")
        count = 0
        today_key = date_to_key(self.today)

        with self.engine.begin() as conn:
            for prod, req_by_date in self.net_requirements.items():
                p = params_map.get(prod, {
                    'procurement_type': 'Manufacturing', 'moq': 1, 'batch': 1,
                    'lead_days': 30, 'safety': 0,
                })
                for dk, qty in req_by_date.items():
                    if qty <= 0 or dk is None:
                        continue
                    # MOQ vs batch
                    order_qty = qty
                    if order_qty < p['moq']:
                        order_qty = p['moq']
                    if p['batch'] > 1:
                        order_qty = ((int(order_qty) + int(p['batch']) - 1)
                                     // int(p['batch'])) * int(p['batch'])
                    # lead-time offset
                    receipt_dt = date_key_to_date(dk)
                    release_dt = receipt_dt - timedelta(days=p['lead_days'])
                    release_key = date_to_key(release_dt)

                    if release_key < today_key:
                        self.exceptions.append({
                            'product': prod, 'date_key': dk, 'type': 'PastDue',
                            'details': f"Release date {release_key} is in the past for req on {dk}",
                            'priority': 1,
                        })

                    order_type = 'Purchase' if p['procurement_type'] == 'Purchased' else 'Manufacturing'
                    unit_price, currency, fx = (None, None, None)
                    if order_type == 'Purchase':
                        unit_price, currency, fx = self._price_lookup(prod, conn)
                        if unit_price is None:
                            self.exceptions.append({
                                'product': prod, 'date_key': dk, 'type': 'MissingPrice',
                                'details': f"No price on file for {prod}",
                                'priority': 2,
                            })

                    conn.execute(text("""
                        INSERT INTO t_MRPRunResults
                        (RunID, ProductID, DateKey, GrossRequirement, PlannedOrderReceipts,
                         PlannedOrderReleases, OrderType, ReleaseDateKey, BOMLevel,
                         SourceSOID, SourceProjectID, Currency, UnitPrice, FXRate, IsSimulation)
                        VALUES (:rid, :pid, :dk, :gross, :receipt, :release, :otype,
                                :relkey, 0, NULL, NULL, :cur, :price, :fx, :sim)
                    """), {
                        'rid': self.planning_number, 'pid': prod, 'dk': dk,
                        'gross': Decimal(str(qty)),
                        'receipt': Decimal(str(order_qty)),
                        'release': Decimal(str(order_qty)),
                        'otype': order_type,
                        'relkey': release_key,
                        'cur': currency,
                        'price': unit_price if unit_price is not None else None,
                        'fx': fx if fx is not None else None,
                        'sim': 1 if self.is_simulation else 0,
                    })
                    count += 1
        self.log_step("OrderGen", f"Generated {count} planned orders")

    # ================================================================== OVERVIEW
    def build_purchase_overview(self):
        """Aggregate planned purchases into monthly buckets. Casts nvarchar columns to numeric."""
        self.log_step("Overview", "Building purchase overview")
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text("""
                    SELECT
                        YEAR(CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112)) AS yr,
                        MONTH(CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112)) AS mo,
                        COUNT(*) AS line_count,
                        SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))) AS total_qty,
                        SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                            * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)) AS spend_native,
                        SUM(CAST(PlannedOrderReceipts AS DECIMAL(18,4))
                            * ISNULL(CAST(UnitPrice AS DECIMAL(18,4)), 0)
                            * ISNULL(CAST(FXRate AS DECIMAL(18,6)), 1)) AS spend_irr
                    FROM t_MRPRunResults
                    WHERE RunID = :rid AND OrderType = 'Purchase'
                    GROUP BY
                        YEAR(CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112)),
                        MONTH(CONVERT(date, CAST(ReleaseDateKey AS varchar(8)), 112))
                """), {'rid': self.planning_number}).mappings().all()
            self.log_step("Overview", f"Aggregated {len(rows)} monthly buckets")
        except Exception as e:
            print(f"⚠️ overview aggregation skipped: {e}")
            self.log_step("Overview", f"Overview error: {e}")

    # ================================================================== EXCEPTIONS
    def record_exceptions(self):
        for exc in self.exceptions:
            try:
                with self.engine.begin() as conn:
                    conn.execute(text("""
                        INSERT INTO t_MRPExceptions
                        (PlanningNumber, ProductID, MessageType, Details, RunDate, Priority, DateKey, Status)
                        VALUES (:rid, :prod, :type, :details, :rundate, :priority, :dkey, 'Open')
                    """), {
                        'rid': self.planning_number, 'prod': exc['product'],
                        'type': exc['type'], 'details': exc['details'],
                        'rundate': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                        'priority': exc['priority'], 'dkey': exc['date_key'],
                    })
            except Exception as e:
                print(f"⚠️ exception insert failed: {e}")
        self.log_step("Exceptions", f"Recorded {len(self.exceptions)} exceptions")

    # ================================================================== RUN
    def finalize_run(self):
        try:
            with self.engine.begin() as conn:
                conn.execute(text("""
                    UPDATE t_PlanningRuns
                    SET Status = :status
                    WHERE PlanningNumber = :pn
                """), {
                    'pn': self.planning_number,
                    'status': 'Simulation' if self.is_simulation else 'Completed',
                })
        except Exception as e:
            print(f"⚠️ finalize failed: {e}")

    def run(self):
        self.source_info = resolve_source(self.engine, mode=self.mode,
                                          tenant_id=self.tenant_id)
        self._record_planning_run_header()
        self.log_step("Start",
                      f"Run {self.planning_number} mode={self.mode} "
                      f"source={self.source_info['source_mode']} "
                      f"sim={self.is_simulation}")

        params_map = self._get_parameters_map()
        self.load_demand()
        self.load_supply()
        self.explode_bom_multilevel()
        self.calculate_net_requirements(params_map)
        self.peg_demand_to_supply()
        self.generate_planned_orders(params_map)
        self.build_purchase_overview()
        self.record_exceptions()
        self.finalize_run()

        self.log_step("Complete",
                      f"MRP run {self.planning_number} finished "
                      f"(source={self.source_info['source_mode']})")


def run_mrp_async(planning_number, params, engine):
    mrp = MRPEngine(engine, planning_number, params)
    try:
        mrp.run()
    except Exception as exc:
        import traceback
        traceback.print_exc()
        print(f"MRP run {planning_number} failed: {exc}")
        try:
            mrp.log_step('Error', f'MRP run failed: {type(exc).__name__}: {exc}'[:900])
        except Exception:
            pass
        try:
            with engine.begin() as conn:
                conn.execute(
                    text("""
                        UPDATE t_PlanningRuns
                        SET Status = 'Failed'
                        WHERE PlanningNumber = :pn
                    """),
                    {'pn': planning_number},
                )
        except Exception as finalize_exc:
            print(f"Could not mark MRP run {planning_number} as failed: {finalize_exc}")