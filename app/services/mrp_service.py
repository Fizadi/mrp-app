"""
MRP Engine — production-grade rewrite (v1).

Pipeline:
    load_demand → load_supply
    → process_demand_by_level (level-by-level BOM netting, SAP/Odoo pattern)
    → peg_demand_to_supply
    → build_purchase_overview
    → generate_reschedule_recommendations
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
        self.projected_on_hand = defaultdict(dict)   # product -> {datekey: poh}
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
                            ForecastScenarioID = :fcsid,
                            Status = 'Running'
                        WHERE PlanningNumber = :pn
                    """),
                    {'pn': self.planning_number,
                     'mode': 'Simulation' if self.is_simulation else 'Live',
                     'srcmode': (self.source_info or {}).get('source_mode', 'own_tables'),
                     'horizon': self.horizon_days,
                     'sim': '1' if self.is_simulation else '0',
                     'tid': self.tenant_id,
                     'desc': self.description,
                     'fcsid': self.params.get('forecast_scenario_id')}
                )
        except Exception as e:
            print(f"⚠️ header update skipped: {e}")

    # ================================================================== SOURCES
    # ============================================================================
    # SQL YOU MUST RUN MANUALLY (do not run from application code)
    # ----------------------------------------------------------------------------
    # CREATE TABLE dbo.t_SupplierPartLeadTime (
    #     SupplierPartLeadTimeID nvarchar(50) NOT NULL PRIMARY KEY,
    #     SupplierID             nvarchar(50) NOT NULL,
    #     ProductID              nvarchar(50) NOT NULL,
    #     LeadTimeDays           int          NOT NULL,
    #     IsDefault              bit          NOT NULL
    #         CONSTRAINT DF_t_SupplierPartLeadTime_IsDefault DEFAULT (0),
    #     EffectiveDateKey       int          NULL,
    #     TenantID               int          NOT NULL
    # );
    #
    # Until this table exists, MRP falls back to t_Product.ProcurementLeadTimeDays.
    # ============================================================================

    @staticmethod
    def _coerce_lead_days(value, default=30):
        """Safe nvarchar/None -> int coercion; blank or invalid falls back."""
        if value is None:
            return default
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                return int(value)
            except (TypeError, ValueError):
                return default
        text_value = str(value).strip()
        if not text_value:
            return default
        try:
            return int(float(text_value))
        except (TypeError, ValueError):
            return default

    def _get_parameters_map(self):
        """Load per-item planning params once, indexed by ProductId.
        Does NOT reference RahkaranPartID (INT column, incompatible with string ProductIds).

        Lead time precedence:
          1. t_SupplierPartLeadTime (IsDefault=1, EffectiveDateKey <= today or
             NULL, tenant-scoped)
          2. t_Product.ProcurementLeadTimeDays (TRY_CAST, safe on nvarchar)
          3. 30 days
        """
        try:
            with self.engine.connect() as conn:
                cols = {r[0] for r in conn.execute(text("""
                    SELECT COLUMN_NAME FROM INFORMATION_SCHEMA.COLUMNS
                    WHERE TABLE_NAME = 't_Product'
                """)).fetchall()}
        except Exception as e:
            print(f"⚠️ column probe failed: {e}")
            return {}

        lead_parts = []
        if 'ProcurementLeadTimeDays' in cols:
            lead_parts.append(
                "TRY_CAST(NULLIF(LTRIM(RTRIM(ProcurementLeadTimeDays)), '') AS INT)")
        if 'LeadTime' in cols:
            lead_parts.append(
                "TRY_CAST(NULLIF(LTRIM(RTRIM(LeadTime)), '') AS INT)")
        lead_parts.append('30')
        lead_expr = f"COALESCE({', '.join(lead_parts)})"

        sql = f"""
            SELECT ProductId,
                   COALESCE(ProcurementType, '')                           AS ProcurementType,
                   COALESCE(TRY_CAST(NULLIF(LTRIM(RTRIM(MinOrderQty)), '') AS DECIMAL(18,4)), 1) AS MOQ,
                   COALESCE(TRY_CAST(NULLIF(LTRIM(RTRIM(BatchSize)), '') AS DECIMAL(18,4)), 1)   AS BatchSize,
                   COALESCE(TRY_CAST(NULLIF(LTRIM(RTRIM(SafetyStock)), '') AS DECIMAL(18,4)), 0) AS SafetyStock,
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
                'lead_days': self._coerce_lead_days(r['LeadTimeDays'], 30),
                'lead_var': 0,
            }

        # Supplier-specific lead times (table created by manual SQL). Pick one
        # effective IsDefault=1 row per product, tenant-scoped, and override the
        # product lead time when present.
        try:
            with self.engine.connect() as conn:
                has_supplier_lt = conn.execute(text("""
                    SELECT 1 FROM INFORMATION_SCHEMA.TABLES
                    WHERE TABLE_NAME = 't_SupplierPartLeadTime'
                """)).first()
                if has_supplier_lt:
                    today_key = int(datetime.now().strftime('%Y%m%d'))
                    sup_rows = conn.execute(text("""
                        SELECT ProductID, LeadTimeDays
                        FROM (
                            SELECT ProductID,
                                   COALESCE(TRY_CAST(LeadTimeDays AS INT), 30) AS LeadTimeDays,
                                   ROW_NUMBER() OVER (
                                       PARTITION BY ProductID
                                       ORDER BY CASE WHEN EffectiveDateKey IS NULL THEN 1 ELSE 0 END,
                                                EffectiveDateKey DESC,
                                                SupplierPartLeadTimeID DESC
                                   ) AS rn
                            FROM t_SupplierPartLeadTime
                            WHERE IsDefault = 1
                              AND (EffectiveDateKey IS NULL OR EffectiveDateKey <= :today)
                              AND (TenantID = :tid OR :tid = 0)
                        ) effective_rows
                        WHERE rn = 1
                    """), {'today': today_key, 'tid': self.tenant_id}).mappings().all()
                    overridden = 0
                    for sr in sup_rows:
                        pid = sr['ProductID']
                        if pid in params_map:
                            params_map[pid]['lead_days'] = self._coerce_lead_days(
                                sr['LeadTimeDays'], 30)
                            overridden += 1
                    if overridden:
                        print(f"✅ Supplier lead times applied for {overridden} products")
        except Exception as e:
            print(f"⚠️ supplier lead-time lookup skipped: {e}")

        buy_count = sum(1 for v in params_map.values() if v['procurement_type'] == 'Purchased')
        make_count = sum(1 for v in params_map.values() if v['procurement_type'] == 'Manufacturing')
        print(f"✅ Loaded params for {len(params_map)} products "
              f"({buy_count} Buy, {make_count} Make)")
        return params_map

    # ================================================================== FORECAST (scenario-aware)
    def _load_forecast_demand(self, scenario_id, frozen_window_end):
        """Load demand from a forecast scenario (opportunities in CRM).
        Weighting depends on the scenario's ProbabilityMode:
          - 'Opportunity' → use t_Opportunity.Probability
          - 'Uniform'     → use scenario's UniformProbability for all
          - 'Scenario'    → use per-opportunity override from t_ForecastScenarioOpportunities
          - 'Unweighted'  → treat all as 100% (raw demand)
        Missing ExpectedCloseDateKey → skip + emit MissingForecastDate exception.
        Overdue ExpectedCloseDateKey → skip + emit OverdueForecastDate exception.
        Services (ProcurementType not in Purchased/Buy) → skipped from MRP demand
        (they go to project cost, not POs).
        """
        try:
            with self.engine.connect() as conn:
                scen = conn.execute(text("""
                    SELECT ScenarioID, ScenarioName, ScenarioType, StageFilter,
                           MinProbability, ProbabilityMode, UniformProbability
                    FROM dbo.t_ForecastScenarios
                    WHERE ScenarioID = :sid AND (TenantID = :tid OR :tid = 0)
                """), {'sid': scenario_id, 'tid': self.tenant_id}).mappings().first()
                if not scen:
                    print(f"⚠️ forecast scenario {scenario_id} not found")
                    return

                # Build opportunity-match filter (same logic as preview endpoint)
                where = ["(o.TenantID = :tid OR :tid = 0)"]
                params = {'tid': self.tenant_id, 'sid': scenario_id}

                if scen['ScenarioType'] in ('Pipeline', 'Conservative') and scen['StageFilter']:
                    stages = [s.strip() for s in str(scen['StageFilter']).split(',') if s.strip()]
                    ph = ', '.join([f':st{i}' for i in range(len(stages))])
                    for i, sv in enumerate(stages):
                        params[f'st{i}'] = sv
                    where.append(f"o.Stage IN ({ph})")

                if scen['ScenarioType'] in ('Pipeline', 'Conservative') and scen['MinProbability']:
                    where.append("ISNULL(TRY_CAST(o.Probability AS INT), 0) >= :minp")
                    params['minp'] = int(scen['MinProbability'])

                where.append("""
                    NOT EXISTS (
                        SELECT 1 FROM dbo.t_ForecastScenarioOpportunities fso
                        WHERE fso.ScenarioID = :sid
                          AND fso.OpportunityID = o.OpportunityID
                          AND fso.Included = 0
                    )
                """)
                where_sql = " AND ".join(where)

                rows = conn.execute(text(f"""
                    SELECT o.OpportunityID, o.OpportunityName, o.Stage,
                           TRY_CAST(o.Probability AS INT) AS OppProb,
                           o.ExpectedCloseDateKey,
                           op.ProductID, op.Quantity AS Qty,
                           fso.ProbabilityOverride,
                           p.ProcurementType
                    FROM dbo.t_Opportunity o
                    JOIN dbo.t_OpportunityProduct op ON op.OpportunityID = o.OpportunityID
                    LEFT JOIN dbo.t_ForecastScenarioOpportunities fso
                           ON fso.ScenarioID = :sid AND fso.OpportunityID = o.OpportunityID
                    LEFT JOIN dbo.t_Product p ON p.ProductId = op.ProductID
                    WHERE {where_sql}
                """), params).mappings().all()

            loaded = 0
            skipped_no_date = 0
            skipped_service = 0
            no_date_prods = set()

            for r in rows:
                # Classify: purchased materials only → MRP demand. Services → skip.
                ptype = (r['ProcurementType'] or '').strip().lower()
                is_material = ptype in ('purchased', 'buy', 'buyed', 'external')
                if not is_material:
                    skipped_service += 1
                    continue

                # Date — Option 5: skip & flag if missing
                if not r['ExpectedCloseDateKey']:
                    skipped_no_date += 1
                    no_date_prods.add(r['ProductID'])
                    continue

                # Overdue — skip & flag if date is in the past
                today_key_int = date_to_key(self.today)
                dk_int = int(r['ExpectedCloseDateKey'])
                if dk_int < today_key_int:
                    self.exceptions.append({
                        'product': r['ProductID'],
                        'date_key': dk_int,
                        'type': 'OverdueForecastDate',
                        'details': f"Forecast demand for {r['ProductID']} skipped — expected close {dk_int} is before today {today_key_int}",
                        'priority': 2,
                    })
                    continue

                # Determine effective probability based on scenario mode
                if scen['ProbabilityMode'] == 'Unweighted':
                    prob = 100.0
                elif scen['ProbabilityMode'] == 'Uniform' and scen['UniformProbability'] is not None:
                    prob = float(scen['UniformProbability'])
                elif scen['ProbabilityMode'] == 'Scenario' and r['ProbabilityOverride'] is not None:
                    prob = float(r['ProbabilityOverride'])
                else:
                    prob = float(r['OppProb'] or 0)

                qty = float(r['Qty'] or 0) * prob / 100.0
                if qty <= 0:
                    continue

                dk = int(r['ExpectedCloseDateKey'])
                prod = r['ProductID']

                self.gross_demand[prod][dk] = self.gross_demand[prod].get(dk, 0) + qty
                self.demand_meta[prod].append({
                    'datekey': dk,
                    'qty': qty,
                    'so_id': None,
                    'project_id': r['OpportunityID'],
                    'priority': 3,
                    'is_firmed': False,
                    'frozen': dk <= frozen_window_end,
                    'from_forecast': True,
                    'scenario_id': scenario_id,
                    'opportunity_name': r['OpportunityName'],
                })
                loaded += 1

            # Emit MissingForecastDate exceptions for skipped products
            for prod in no_date_prods:
                self.exceptions.append({
                    'product': prod,
                    'date_key': None,
                    'type': 'MissingForecastDate',
                    'details': f"Forecast demand for {prod} skipped — an opportunity has no ExpectedCloseDateKey",
                    'priority': 2,
                })

            self.log_step("DemandLoad",
                          f"Forecast scenario {scenario_id}: loaded {loaded} demand rows, "
                          f"skipped {skipped_no_date} (no date), {skipped_service} (services)")
        except Exception as e:
            print(f"⚠️ forecast scenario demand load failed: {e}")
            import traceback; traceback.print_exc()

    # ================================================================== DEMAND
    def _consume_forecast_demand(self, so_by_prod_month):
        """Consume forecast/scenario demand against same-month sales order demand.

        Monthly buckets use DateKey // 100 (YYYYMM).  SO rows are never modified;
        only forecast-derived demand_meta lines (tagged from_forecast=True) are
        reduced or dropped, and gross_demand is rebuilt from the remaining lines.
        Hypothetical demand is left untouched.
        """
        remaining_so = {
            prod: dict(months) for prod, months in so_by_prod_month.items()
        }
        reduced_lines = 0
        consumed_qty = 0.0

        for prod in list(self.demand_meta.keys()):
            kept_lines = []
            for line in self.demand_meta[prod]:
                if not line.get('from_forecast'):
                    kept_lines.append(line)
                    continue

                line_qty = float(line.get('qty') or 0)
                if line_qty <= 0:
                    continue

                month = int(line.get('datekey') or 0) // 100
                available_so = remaining_so.get(prod, {}).get(month, 0.0)
                if available_so <= 0:
                    kept_lines.append(line)
                    continue

                consume = min(line_qty, available_so)
                if consume <= 0:
                    kept_lines.append(line)
                    continue

                # Count every forecast line that is actually reduced, including
                # lines fully consumed and therefore dropped below.
                reduced_lines += 1
                consumed_qty += consume

                line_qty -= consume
                remaining_so[prod][month] = available_so - consume

                if line_qty > 0:
                    line['qty'] = line_qty
                    kept_lines.append(line)

            if kept_lines:
                self.demand_meta[prod] = kept_lines
            else:
                self.demand_meta.pop(prod, None)

        # Rebuild aggregated gross demand from the surviving demand lines.
        self.gross_demand.clear()
        for prod, lines in self.demand_meta.items():
            for line in lines:
                qty = float(line.get('qty') or 0)
                if qty <= 0:
                    continue
                dk = int(line['datekey'])
                self.gross_demand[prod][dk] = self.gross_demand[prod].get(dk, 0) + qty

        consumed_display = (int(consumed_qty)
                            if consumed_qty.is_integer() else round(consumed_qty, 6))
        self.log_step(
            "DemandLoad",
            f"Forecast consumption: reduced {reduced_lines} forecast lines, "
            f"consumed {consumed_display} units"
        )

    def load_demand(self):
        """Load gross demand. Never overwrites gross. Keeps per-row pegging metadata."""
        self.log_step("DemandLoad", "Loading demand from sales orders and forecasts")
        src = self.source_info['demand_table']
        tenant = self.tenant_id
        so_by_prod_month = {}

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
            month = dk // 100
            month_bucket = so_by_prod_month.setdefault(prod, {})
            month_bucket[month] = month_bucket.get(month, 0.0) + qty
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
        # BUT: skip if a forecast scenario is specified (scenario is the demand source)
        scenario_id = self.params.get('forecast_scenario_id')
        if not scenario_id:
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
                        'from_forecast': True,
                    })
            except Exception as e:
                print(f"⚠️ forecast load skipped: {e}")

        # NEW: if a forecast scenario was specified, load opportunity-based demand
        if scenario_id:
            self._load_forecast_demand(scenario_id, frozen_window_end)

        # NEW: hypothetical demand (what-if manual lines from Scenario Analysis)
        hyp = self.params.get('hypothetical_demand') or []
        hyp_loaded = 0
        for h in hyp:
            try:
                prod = h.get('product_id')
                qty = float(h.get('qty') or 0)
                dk = int(h.get('delivery_date_key') or 0)
                prio = int(h.get('priority') or 2)
                if not prod or qty <= 0 or not dk:
                    continue
                self.gross_demand[prod][dk] = self.gross_demand[prod].get(dk, 0) + qty
                self.demand_meta[prod].append({
                    'datekey': dk, 'qty': qty,
                    'so_id': None, 'project_id': None,
                    'priority': prio, 'is_firmed': False,
                    'frozen': dk <= frozen_window_end,
                    'from_hypothetical': True,
                })
                hyp_loaded += 1
            except Exception as he:
                print(f"⚠️ hypothetical demand line skipped: {he}")
        if hyp_loaded:
            self.log_step("DemandLoad", f"Loaded {hyp_loaded} hypothetical demand lines")

        # Consume forecast/scenario demand with same-month sales order demand.
        self._consume_forecast_demand(so_by_prod_month)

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

    def _explode_product_one_level(self, parent_product_id, parent_qty,
                                    due_date_key, parent_level):
        """Explode ONE level of BOM for a product.
        Returns list of child demand entries:
        [{product_id, qty, datekey, level, parent_product_id}]."""
        date_col = self._pick_bom_date_col()
        now_key = date_to_key(datetime.now())

        try:
            with self.engine.connect() as conn:
                bom_rows = conn.execute(text(f"""
                    SELECT ComponentProductID, Quantity, ScrapFactor,
                           COALESCE(TRY_CAST(BOMLevel AS INT), 0) AS BOMLevelInt
                    FROM t_BOM
                    WHERE ParentProductID = :pid
                      AND (IsActive = '1' OR IsActive = 1 OR IsActive IS NULL)
                      AND ({date_col} IS NULL OR 
                           TRY_CAST({date_col} AS INT) <= :now)
                      AND (ObsoleteDateKey IS NULL 
                           OR TRY_CAST(ObsoleteDateKey AS INT) > :now)
                    ORDER BY TRY_CAST(BOMLevel AS INT), ComponentProductID
                """), {'pid': parent_product_id, 'now': now_key}).mappings().all()
        except Exception as e:
            print(f"⚠️ BOM read failed for {parent_product_id}: {e}")
            return []

        children = []
        for b in bom_rows:
            comp_id = b['ComponentProductID']
            comp_qty = (parent_qty * float(b['Quantity'] or 1)
                        * (1 + float(b['ScrapFactor'] or 0) / 100.0))
            children.append({
                'product_id': comp_id,
                'qty': comp_qty,
                'datekey': due_date_key,
                'level': parent_level + 1,
                'parent_product_id': parent_product_id,
            })
        return children

    def process_demand_by_level(self, params_map):
        """Level-by-level MRP netting — SAP/Odoo pattern.

        Level 0 = top-level demand (gross_demand).
        For each level:
          - Net demands at this level (consume on-hand + receipts once)
          - Generate planned orders for the net requirements
          - Explode the planned order quantity → next level demand
        On-hand + scheduled receipts are consumed ONLY at the first level
        the product appears — preventing double-counting.
        Planned orders carry the BOM level at which they were netted.
        """
        self.log_step("LevelNetting", "Starting level-by-level netting")

        current_demand = defaultdict(lambda: defaultdict(float))
        for prod, dmap in self.gross_demand.items():
            for dk, q in dmap.items():
                current_demand[prod][dk] += q

        product_levels = {}
        planned_orders_this_run = []

        # Track remaining on-hand and receipts — consumed once per product
        remaining_onhand = dict(self.onhand)
        remaining_receipts = defaultdict(dict)
        for prod, rmap in self.scheduled_receipts.items():
            for dk, q in rmap.items():
                remaining_receipts[prod][dk] = q

        MAX_LEVEL = 12
        level = 0

        while current_demand and level <= MAX_LEVEL:
            self.log_step("LevelNetting",
                          f"Processing level {level} — {len(current_demand)} products")

            next_demand = defaultdict(lambda: defaultdict(float))

            for prod, req_by_date in current_demand.items():
                if not req_by_date:
                    continue

                is_first_level_for_product = prod not in product_levels
                if is_first_level_for_product:
                    product_levels[prod] = level

                p = params_map.get(prod, {'safety': 0.0})
                safety = float(p.get('safety') or 0)

                # Starting POH — subtract safety only at the FIRST occurrence
                poh = remaining_onhand.get(prod, 0.0)
                if is_first_level_for_product:
                    poh -= safety

                receipts = remaining_receipts.get(prod, {})
                demand_dates = set(req_by_date.keys())
                receipt_dates = set(receipts.keys())
                all_dates = sorted(demand_dates | receipt_dates)

                for dk in all_dates:
                    if dk in receipts:
                        poh += float(receipts[dk])
                        remaining_receipts[prod].pop(dk, None)

                    req = float(req_by_date.get(dk, 0) or 0)
                    if req <= 0:
                        continue

                    poh -= req
                    net_req = 0.0
                    if poh < 0:
                        net_req = -poh
                        poh = 0.0
                        any_frozen = any(
                            d.get('frozen')
                            for d in self.demand_meta.get(prod, [])
                            if d.get('datekey') == dk
                        )
                        self.exceptions.append({
                            'product': prod,
                            'date_key': dk,
                            'type': 'FrozenStockConflict' if any_frozen else 'Shortage',
                            'details': f"Shortage of {net_req:.2f} units on {dk}"
                                       + (" (within frozen window)" if any_frozen else ""),
                            'priority': 1 if any_frozen else 2,
                        })

                    if net_req <= 0:
                        continue

                    # Keep total net requirement per product/date across levels
                    self.net_requirements[prod][dk] = (
                        self.net_requirements[prod].get(dk, 0.0) + net_req)

                    # MOQ + batch rounding
                    order_qty = net_req
                    if order_qty < p.get('moq', 1):
                        order_qty = p.get('moq', 1)
                    batch = p.get('batch', 1)
                    if batch > 1:
                        order_qty = ((int(order_qty) + int(batch) - 1)
                                     // int(batch)) * int(batch)

                    # Lead-time offset
                    receipt_dt = date_key_to_date(dk)
                    release_dt = receipt_dt - timedelta(days=int(p.get('lead_days', 30)))
                    release_key = date_to_key(release_dt)

                    if release_key < date_to_key(self.today):
                        self.exceptions.append({
                            'product': prod,
                            'date_key': dk,
                            'type': 'PastDue',
                            'details': f"Release date {release_key} is in the past",
                            'priority': 1,
                        })

                    order_type = ('Purchase' if p.get('procurement_type') == 'Purchased'
                                  else 'Manufacturing')

                    unit_price, currency, fx = (None, None, None)
                    if order_type == 'Purchase':
                        with self.engine.connect() as conn:
                            unit_price, currency, fx = self._price_lookup(prod, conn)
                        if unit_price is None:
                            self.exceptions.append({
                                'product': prod,
                                'date_key': dk,
                                'type': 'MissingPrice',
                                'details': f"No price on file for {prod}",
                                'priority': 2,
                            })

                    planned_orders_this_run.append({
                        'prod': prod, 'dk': dk,
                        'gross': net_req, 'qty': order_qty,
                        'release_key': release_key,
                        'order_type': order_type,
                        'unit_price': unit_price, 'currency': currency, 'fx': fx,
                        'bom_level': level,
                    })

                    # Explode BOM only for Manufacturing
                    if order_type == 'Manufacturing':
                        children = self._explode_product_one_level(
                            prod, order_qty, dk, level
                        )
                        for child in children:
                            next_demand[child['product_id']][child['datekey']] += child['qty']

                # Persist the consumed on-hand back to the remaining map
                remaining_onhand[prod] = poh if poh > 0 else 0.0

            current_demand = next_demand
            level += 1

        # Insert all planned orders — note BOMLevel is now the actual level
        count = 0
        with self.engine.begin() as conn:
            for po in planned_orders_this_run:
                conn.execute(text("""
                    INSERT INTO t_MRPRunResults
                    (RunID, ProductID, DateKey, GrossRequirement, PlannedOrderReceipts,
                     PlannedOrderReleases, OrderType, ReleaseDateKey, BOMLevel,
                     SourceSOID, SourceProjectID, Currency, UnitPrice, FXRate, IsSimulation)
                    VALUES (:rid, :pid, :dk, :gross, :receipt, :release, :otype,
                            :relkey, :bomlevel, NULL, NULL, :cur, :price, :fx, :sim)
                """), {
                    'rid': self.planning_number,
                    'pid': po['prod'],
                    'dk': po['dk'],
                    'gross': Decimal(str(po['gross'])),
                    'receipt': Decimal(str(po['qty'])),
                    'release': Decimal(str(po['qty'])),
                    'otype': po['order_type'],
                    'relkey': po['release_key'],
                    'bomlevel': po['bom_level'],
                    'cur': po['currency'],
                    'price': po['unit_price'] if po['unit_price'] is not None else None,
                    'fx': po['fx'] if po['fx'] is not None else None,
                    'sim': 1 if self.is_simulation else 0,
                })
                count += 1

        self.log_step("LevelNetting",
                      f"Generated {count} planned orders across {level} levels")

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
    # ===================================================== RESCHEDULE RECS
    def generate_reschedule_recommendations(self):
        """Compare planned orders vs existing open POs — emit actionable exceptions.

        Compares stg_Rahkaran_PurchaseOrder (open POs) with t_MRPRunResults (planned
        for this run). For each product, matches PO lines with planned orders by
        date proximity and quantity, and emits one of:

        - 'RescheduleIn'    — PO arrives > 7 days LATER than the planned receipt date
        - 'RescheduleOut'   — PO arrives > 30 days EARLIER than the planned receipt date
        - 'CancelSuggested' — total PO QtyOpen exceeds total planned quantity
        - 'ExpediteSuggested' — PO arrives late AND product has Shortage exception
        """
        self.log_step("RescheduleRecs", "Generating reschedule/cancel recommendations")

        tenant = self.tenant_id

        # Load open POs grouped by product
        open_pos_by_product = defaultdict(list)
        try:
            with self.engine.connect() as conn:
                po_rows = conn.execute(text("""
                    SELECT PONumber, PartRef, SupplierRef, SupplierName,
                           QtyOpen, ExpectedDateKey, OrderDateKey, Status
                    FROM stg_Rahkaran_PurchaseOrder
                    WHERE TenantID = :tid
                      AND QtyOpen > 0
                      AND Status IN ('Open','Approved')
                      AND ExpectedDateKey IS NOT NULL
                """), {'tid': tenant}).mappings().all()
            for po in po_rows:
                open_pos_by_product[po['PartRef']].append(dict(po))
        except Exception as e:
            print(f"⚠️ RescheduleRecs: could not load open POs: {e}")
            return

        if not open_pos_by_product:
            self.log_step("RescheduleRecs", "No open POs — nothing to compare")
            return

        # Load planned orders grouped by product (this run)
        planned_by_product = defaultdict(list)
        try:
            with self.engine.connect() as conn:
                plan_rows = conn.execute(text("""
                    SELECT ProductID, DateKey, ReleaseDateKey, PlannedOrderReceipts
                    FROM t_MRPRunResults
                    WHERE RunID = :rid AND OrderType = 'Purchase'
                    ORDER BY ProductID, DateKey
                """), {'rid': self.planning_number}).mappings().all()
            for pr in plan_rows:
                planned_by_product[pr['ProductID']].append(dict(pr))
        except Exception as e:
            print(f"⚠️ RescheduleRecs: could not load planned orders: {e}")
            return

        # Load shortage exceptions (so we can detect ExpediteSuggested)
        shortage_products = set()
        for exc in self.exceptions:
            if exc.get('type') == 'Shortage':
                shortage_products.add(exc['product'])

        import json as _json
        rec_count = 0

        def _po_ref(po):
            ref = str(po['PONumber'] or '').strip()
            return ref if ref.upper().startswith('PO') else f"PO {ref}"

        for product_id, pos in open_pos_by_product.items():
            plans = planned_by_product.get(product_id, [])

            # Case 1 — product has PO(s) but NO planned orders (not needed in this plan)
            if not plans:
                for po in pos:
                    details = {
                        'po_number': po['PONumber'],
                        'po_supplier': po['SupplierName'] or po['SupplierRef'],
                        'po_qty_open': float(po['QtyOpen'] or 0),
                        'po_expected_date_key': po['ExpectedDateKey'],
                        'planned_date_key': None,
                        'planned_qty': 0,
                        'date_delta_days': None,
                        'suggested_date_key': None,
                        'action': f"Cancel {_po_ref(po)} — no demand in the plan",
                        'reason': f"Product {product_id} is not required in the current plan horizon",
                    }
                    self.exceptions.append({
                        'product': product_id,
                        'date_key': po['ExpectedDateKey'],
                        'type': 'CancelSuggested',
                        'details': _json.dumps(details),
                        'priority': 2,
                    })
                    rec_count += 1
                continue

            # Case 2 — product has both POs and planned orders — match by date
            for po in pos:
                try:
                    po_date = int(po['ExpectedDateKey'])
                except (TypeError, ValueError):
                    continue
                po_qty = float(po['QtyOpen'] or 0)

                # Find the closest planned order (by date)
                closest = None
                min_delta = None
                po_dt = date_key_to_date(po_date)
                for pl in plans:
                    try:
                        plan_date = int(pl['DateKey'])
                    except (TypeError, ValueError):
                        continue
                    plan_dt = date_key_to_date(plan_date)
                    if plan_dt is None:
                        continue
                    delta = (po_dt - plan_dt).days
                    if min_delta is None or abs(delta) < abs(min_delta):
                        min_delta = delta
                        closest = pl

                if closest is None:
                    continue

                planned_qty = float(closest['PlannedOrderReceipts'] or 0)
                planned_date = int(closest['DateKey'])

                # RescheduleIn — PO arrives LATER than planned by > 7 days
                if min_delta > 7:
                    # ExpediteSuggested if this product is in shortage
                    if product_id in shortage_products:
                        exc_type = 'ExpediteSuggested'
                        priority = 1
                        action = (f"Expedite {_po_ref(po)} — arrives {min_delta} days "
                                  f"after the needed date {planned_date}")
                        reason = (f"PO arrives {min_delta} days too late AND the product "
                                  f"has a shortage")
                    else:
                        exc_type = 'RescheduleIn'
                        priority = 2
                        action = (f"Move {_po_ref(po)} receipt from {po_date} to "
                                  f"{planned_date} ({min_delta} days earlier)")
                        reason = (f"PO arrives {min_delta} days after the planned receipt "
                                  f"date — reschedule in")

                    details = {
                        'po_number': po['PONumber'],
                        'po_supplier': po['SupplierName'] or po['SupplierRef'],
                        'po_qty_open': po_qty,
                        'po_expected_date_key': po_date,
                        'planned_date_key': planned_date,
                        'planned_qty': planned_qty,
                        'date_delta_days': min_delta,
                        'suggested_date_key': planned_date,
                        'action': action,
                        'reason': reason,
                    }
                    self.exceptions.append({
                        'product': product_id,
                        'date_key': planned_date,
                        'type': exc_type,
                        'details': _json.dumps(details),
                        'priority': priority,
                    })
                    rec_count += 1

                # RescheduleOut — PO arrives EARLIER than planned by > 30 days
                elif min_delta < -30:
                    details = {
                        'po_number': po['PONumber'],
                        'po_supplier': po['SupplierName'] or po['SupplierRef'],
                        'po_qty_open': po_qty,
                        'po_expected_date_key': po_date,
                        'planned_date_key': planned_date,
                        'planned_qty': planned_qty,
                        'date_delta_days': min_delta,
                        'suggested_date_key': planned_date,
                        'action': (f"Move {_po_ref(po)} receipt from {po_date} to "
                                  f"{planned_date} ({abs(min_delta)} days later)"),
                        'reason': (f"PO arrives {abs(min_delta)} days before the planned "
                                  f"receipt date — reschedule out to reduce holding cost"),
                    }
                    self.exceptions.append({
                        'product': product_id,
                        'date_key': planned_date,
                        'type': 'RescheduleOut',
                        'details': _json.dumps(details),
                        'priority': 3,
                    })
                    rec_count += 1

                # CancelSuggested — PO qty exceeds planned qty by > 20%
                if po_qty > planned_qty * 1.2 and planned_qty > 0:
                    excess = po_qty - planned_qty
                    details = {
                        'po_number': po['PONumber'],
                        'po_supplier': po['SupplierName'] or po['SupplierRef'],
                        'po_qty_open': po_qty,
                        'planned_qty': planned_qty,
                        'excess_qty': excess,
                        'po_expected_date_key': po_date,
                        'action': (f"Cancel {excess:.0f} units of {_po_ref(po)} — "
                                  f"excess over plan"),
                        'reason': (f"PO quantity {po_qty:.0f} exceeds planned "
                                  f"{planned_qty:.0f} by {excess:.0f} units"),
                    }
                    self.exceptions.append({
                        'product': product_id,
                        'date_key': planned_date,
                        'type': 'CancelSuggested',
                        'details': _json.dumps(details),
                        'priority': 2,
                    })
                    rec_count += 1

        self.log_step("RescheduleRecs",
                      f"Generated {rec_count} reschedule/cancel recommendations")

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
                      f"sim={self.is_simulation}"
                      + (f" scenario={self.params.get('forecast_scenario_id')}"
                         if self.params.get('forecast_scenario_id') else ""))

        params_map = self._get_parameters_map()
        self.load_demand()
        self.load_supply()
        self.process_demand_by_level(params_map)
        self.peg_demand_to_supply()
        self.build_purchase_overview()
        self.generate_reschedule_recommendations()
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