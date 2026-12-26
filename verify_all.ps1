# verify_all.ps1 v2 — captures SQL output to file + authenticates API calls
$ErrorActionPreference = 'Continue'
$db   = 'MRP_database'
$srv  = '.\SQLEXPRESS'
$base = 'http://localhost:8000'
$out  = 'verify_all_report.txt'
$baseUrl = $base.TrimEnd('/')

# ---- Credentials for the API (edit these) ----
$loginUser = 'admin'         # <-- your login username
$loginPass = 'admin'         # <-- your login password
$tenantId  = 9               # <-- the tenant to switch to after login

"" | Out-File $out -Encoding UTF8
function Log($t) { $t | Tee-Object -FilePath $out -Append | Out-Host }
function Sql($q) {
  Log "--- SQL: $($q.Substring(0,[Math]::Min(90,$q.Length).Substring(0,1)))..."
  $r = sqlcmd -S $srv -d $db -E -W -s "|" -Q $q 2>&1 | Out-String
  Log $r
}

Log "=== MRP POST-SPRINT VERIFICATION $(Get-Date) ==="

# ---------- 0. Migrations ----------
Log "### 0. Migrations"
Sql "SELECT 'PromotedFromPlanningNumber' AS item, COUNT(*) AS present FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='t_PlanningRuns' AND COLUMN_NAME='PromotedFromPlanningNumber' UNION ALL SELECT 'PromotedPONumber', COUNT(*) FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME='t_MRPRunResults' AND COLUMN_NAME='PromotedPONumber' UNION ALL SELECT 't_SupplierPartLeadTime', COUNT(*) FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_NAME='t_SupplierPartLeadTime'"

# ---------- 1. FX unification ----------
Log "### 1. Opportunity value vs lines (expect diff=0)"
Sql @"
WITH fx_ranked AS (
  SELECT CurrencyRef, RateToIRR, RateDateKey,
         ROW_NUMBER() OVER (PARTITION BY CurrencyRef ORDER BY RateDateKey DESC) rn
  FROM stg_Rahkaran_CurrencyRate WHERE TenantID=9
)
SELECT o.OpportunityID,
  CAST(SUM(op.Quantity * COALESCE(op.OverridePrice,op.EstimatedUnitPrice)
    * CASE WHEN op.Currency='IRR' THEN 1.0 ELSE ISNULL(fx.RateToIRR,1.0) END) AS DECIMAL(18,2)) AS lines_sum_irr,
  CAST(o.Value AS DECIMAL(18,2)) AS stored_value,
  CAST(ABS(o.Value - SUM(op.Quantity * COALESCE(op.OverridePrice,op.EstimatedUnitPrice)
    * CASE WHEN op.Currency='IRR' THEN 1.0 ELSE ISNULL(fx.RateToIRR,1.0) END)) AS DECIMAL(18,2)) AS diff
FROM t_Opportunity o
JOIN t_OpportunityProduct op ON op.OpportunityID=o.OpportunityID
OUTER APPLY (
  SELECT TOP 1 r.RateToIRR FROM fx_ranked r
  WHERE UPPER(r.CurrencyRef)=UPPER(op.Currency)
    AND r.RateDateKey <= ISNULL(op.CreatedDateKey, 20261224)
  ORDER BY r.rn
) fx
WHERE o.TenantID=9 AND o.OpportunityID='OPP-SOLAR-001'
GROUP BY o.OpportunityID, o.Value
"@

# ---------- 2. Forecast consumption ----------
Log "### 2. Forecast consumption"
Sql "SELECT TOP 5 LogID, RunID, Message FROM t_RunLogs WHERE Message LIKE 'Forecast consumption:%' ORDER BY LogID DESC"
Sql "SELECT ProductId, Qty, DateKey, [Timestamp] FROM t_Forecasts WHERE ProductId='PRT-PV-550'"
Sql "SELECT SONumber, PartRef, QtyOpen, DeliveryDateKey, Status FROM stg_Rahkaran_SalesOrder WHERE PartRef='PRT-PV-550' AND TenantID=9"
Sql "SELECT TOP 1 PlanningNumber, RunDate, HorizonDays FROM t_PlanningRuns WHERE TenantID=9 AND Mode='Live' ORDER BY RunDate DESC"
Sql "SELECT ProductID, DateKey, GrossRequirement, PlannedOrderReceipts FROM t_MRPRunResults WHERE RunID=(SELECT TOP 1 PlanningNumber FROM t_PlanningRuns WHERE TenantID=9 AND Mode='Live' ORDER BY RunDate DESC) AND ProductID='PRT-PV-550'"
Sql "SELECT ProductId, SafetyStock, MinOrderQty, BatchSize FROM t_Product WHERE ProductId='PRT-PV-550'"

# ---------- 3. Firm ----------
Log "### 3. Promoted-to-PO trace"
Sql "SELECT TOP 5 ProductID, IsFirmed, PromotedPONumber, PromotedMONumber, PromotedAt FROM t_MRPRunResults WHERE PromotedPONumber IS NOT NULL OR PromotedMONumber IS NOT NULL ORDER BY PromotedAt DESC"

# ---------- 4. Promote-to-live ----------
Log "### 4. Promote scenario to live"
Sql "SELECT TOP 5 PlanningNumber, RunDate, Status, Mode, IsSimulation, PromotedFromPlanningNumber FROM t_PlanningRuns WHERE TenantID=9 ORDER BY RunDate DESC"

# ---------- 5. BOM depth ----------
Log "### 5. BOM cascade depth (expect max_depth >= 3)"
Sql @"
WITH bom AS (
  SELECT ParentProductID, ComponentProductID, 1 AS lvl FROM t_BOM WHERE ParentProductID='SOL-SYS-500KW' AND TenantID=9
  UNION ALL
  SELECT b.ParentProductID, b.ComponentProductID, bom.lvl+1 FROM t_BOM b JOIN bom ON b.ParentProductID=bom.ComponentProductID WHERE b.TenantID=9 AND bom.lvl<6
)
SELECT MAX(lvl) AS max_depth, COUNT(*) AS edges FROM bom
"@

# ---------- API section — login first ----------
Log "### API authentication"
$session = $null
try {
  $body = @{ username = $loginUser; password = $loginPass } | ConvertTo-Json
  $resp = Invoke-WebRequest -Uri "$baseUrl/auth/login" -Method POST -Body $body -ContentType 'application/json' -SessionVariable session -UseBasicParsing -TimeoutSec 20
  Log "login response: $($resp.StatusCode)"
  # switch tenant
  $tb = @{ tenant_id = $tenantId } | ConvertTo-Json
  $resp2 = Invoke-WebRequest -Uri "$baseUrl/api/auth/switch-tenant" -Method POST -Body $tb -ContentType 'application/json' -WebSession $session -UseBasicParsing -TimeoutSec 20
  Log "switch tenant response: $($resp2.StatusCode)"
} catch {
  Log "LOGIN FAILED: $($_.Exception.Message)"
}

# ---------- 6. ATP ----------
Log "### 6. ATP endpoint"
foreach ($u in @(
  "$baseUrl/api/crm/atp?product_id=SOL-PANEL-550&qty=100&date_key=20260615",
  "$baseUrl/api/crm/atp?product_id=SOL-PANEL-550&qty=100&date_key=20261231"
)) {
  try { Log ("GET $u -> " + (Invoke-WebRequest -Uri $u -WebSession $session -UseBasicParsing -TimeoutSec 20).Content) }
  catch { Log ("GET $u FAILED: $($_.Exception.Message)") }
}

# ---------- 7. Changes API ----------
Log "### 7. Changes Since Last Run"
try {
  $c = (Invoke-WebRequest -Uri "$baseUrl/api/manufacturing/mrp/changes" -WebSession $session -UseBasicParsing -TimeoutSec 20).Content
  Log ("GET /api/manufacturing/mrp/changes -> " + $c.Substring(0,[Math]::Min(600,$c.Length)))
} catch { Log ("FAILED: $($_.Exception.Message)") }

# ---------- 8. Material Planning results API ----------
Log "### 8. Material Planning results"
$latest = (sqlcmd -S $srv -d $db -E -h -1 -W -Q "SET NOCOUNT ON; SELECT TOP 1 PlanningNumber FROM t_PlanningRuns WHERE TenantID=9 AND Mode='Live' ORDER BY RunDate DESC").Trim()
Log "latest run: $latest"
try {
  $r = (Invoke-WebRequest -Uri "$baseUrl/api/manufacturing/material-planning/results?run_id=$latest" -WebSession $session -UseBasicParsing -TimeoutSec 20).Content
  Log ("GET results -> " + $r.Substring(0,[Math]::Min(800,$r.Length)))
} catch { Log ("FAILED: $($_.Exception.Message)") }

Log "=== DONE. Report saved to $out ==="