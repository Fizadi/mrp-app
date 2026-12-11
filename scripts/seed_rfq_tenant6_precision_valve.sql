/*
Seed meaningful RFQ demo data for TenantID = 6 (Precision Valve Company).

Why this script:
- RFQ tables are empty in many environments.
- RFQ screen filters by DemoIndustryCode, while dropdowns use tenant-scoped data.
- This script tries to stay aligned with tenant 6 by first using tenant-owned
  products/suppliers/projects, then falling back to valve defaults.

Safe to re-run:
- Uses fixed RFQIDs and checks existence before insert.
*/

SET NOCOUNT ON;

DECLARE @TenantID INT = 6;
DECLARE @Industry NVARCHAR(30) = N'valve';
DECLARE @TodayKey INT = CONVERT(INT, CONVERT(VARCHAR(8), GETDATE(), 112));

/* ------------------------------------------------------------
   Resolve demo industry from tenant data (product/supplier/project)
------------------------------------------------------------- */
SELECT TOP 1 @Industry = x.DemoIndustryCode
FROM (
    SELECT p.DemoIndustryCode, COUNT(*) AS Cnt
    FROM t_Product p
    WHERE p.TenantID = @TenantID
      AND ISNULL(NULLIF(p.DemoIndustryCode, N''), N'') <> N''
    GROUP BY p.DemoIndustryCode

    UNION ALL

    SELECT s.DemoIndustryCode, COUNT(*) AS Cnt
    FROM t_Suppliers s
    WHERE s.TenantID = @TenantID
      AND ISNULL(NULLIF(s.DemoIndustryCode, N''), N'') <> N''
    GROUP BY s.DemoIndustryCode

    UNION ALL

    SELECT pr.DemoIndustryCode, COUNT(*) AS Cnt
    FROM t_Project pr
    WHERE pr.TenantID = @TenantID
      AND ISNULL(NULLIF(pr.DemoIndustryCode, N''), N'') <> N''
    GROUP BY pr.DemoIndustryCode
) x
ORDER BY x.Cnt DESC;

/* ------------------------------------------------------------
   Resolve one project for linking RFQs
------------------------------------------------------------- */
DECLARE @ProjectID NVARCHAR(50) = NULL;

SELECT TOP 1 @ProjectID = CAST(pr.ProjectID AS NVARCHAR(50))
FROM t_Project pr
WHERE pr.TenantID = @TenantID
  AND (pr.DemoIndustryCode = @Industry OR pr.DemoIndustryCode IS NULL)
  AND ISNULL(NULLIF(CAST(pr.ProjectID AS NVARCHAR(50)), N''), N'') <> N''
ORDER BY TRY_CAST(pr.CreatedDateKey AS INT) DESC, CAST(pr.ProjectID AS NVARCHAR(50));

/* ------------------------------------------------------------
   Product pool: tenant first, then industry fallback
------------------------------------------------------------- */
DECLARE @P1 NVARCHAR(50), @P2 NVARCHAR(50), @P3 NVARCHAR(50), @P4 NVARCHAR(50), @P5 NVARCHAR(50), @P6 NVARCHAR(50);

;WITH ProductPool AS (
    SELECT
        CAST(p.ProductID AS NVARCHAR(50)) AS ProductID,
        ROW_NUMBER() OVER (
            ORDER BY
                CASE WHEN p.TenantID = @TenantID THEN 0 ELSE 1 END,
                CAST(p.ProductID AS NVARCHAR(50))
        ) AS rn
    FROM t_Product p
    WHERE ISNULL(NULLIF(CAST(p.ProductID AS NVARCHAR(50)), N''), N'') <> N''
      AND (
            p.TenantID = @TenantID
            OR (p.DemoIndustryCode = @Industry AND ISNULL(p.TenantID, 0) IN (0, 1, @TenantID))
          )
)
SELECT
    @P1 = MAX(CASE WHEN rn = 1 THEN ProductID END),
    @P2 = MAX(CASE WHEN rn = 2 THEN ProductID END),
    @P3 = MAX(CASE WHEN rn = 3 THEN ProductID END),
    @P4 = MAX(CASE WHEN rn = 4 THEN ProductID END),
    @P5 = MAX(CASE WHEN rn = 5 THEN ProductID END),
    @P6 = MAX(CASE WHEN rn = 6 THEN ProductID END)
FROM ProductPool;

SET @P1 = ISNULL(@P1, N'VALVE-300-BALL');
SET @P2 = ISNULL(@P2, N'VALVE-500-CTRL');
SET @P3 = ISNULL(@P3, N'ACTUATOR-ELEC');
SET @P4 = ISNULL(@P4, N'SEAL-KIT-PTFE');
SET @P5 = ISNULL(@P5, N'VALVE-BODY-500');
SET @P6 = ISNULL(@P6, @P1);

/* ------------------------------------------------------------
   Supplier pool: tenant first, then industry fallback
------------------------------------------------------------- */
DECLARE @S1 NVARCHAR(50), @S2 NVARCHAR(50), @S3 NVARCHAR(50);

;WITH SupplierPool AS (
    SELECT
        CAST(s.SupplierID AS NVARCHAR(50)) AS SupplierID,
        ROW_NUMBER() OVER (
            ORDER BY
                CASE WHEN s.TenantID = @TenantID THEN 0 ELSE 1 END,
                CAST(s.SupplierID AS NVARCHAR(50))
        ) AS rn
    FROM t_Suppliers s
    WHERE ISNULL(NULLIF(CAST(s.SupplierID AS NVARCHAR(50)), N''), N'') <> N''
      AND (
            s.TenantID = @TenantID
            OR s.DemoIndustryCode = @Industry
          )
      AND (s.Status IS NULL OR s.Status = N'Active')
)
SELECT
    @S1 = MAX(CASE WHEN rn = 1 THEN SupplierID END),
    @S2 = MAX(CASE WHEN rn = 2 THEN SupplierID END),
    @S3 = MAX(CASE WHEN rn = 3 THEN SupplierID END)
FROM SupplierPool;

SET @S1 = ISNULL(@S1, N'SUPP-001');
SET @S2 = ISNULL(@S2, N'SUPP-002');
SET @S3 = ISNULL(@S3, N'SUPP-003');

/* ------------------------------------------------------------
   RFQ 1: Open
------------------------------------------------------------- */
IF NOT EXISTS (SELECT 1 FROM t_RFQ WHERE RFQID = N'RFQ-T6-VALVE-001')
BEGIN
    INSERT INTO t_RFQ (
        RFQID, RFQNumber, Title, Description, Status,
        DueDateKey, ProjectID, CreatedDateKey, CreatedBy,
        DemoIndustryCode, DescriptionLocal
    )
    VALUES (
        N'RFQ-T6-VALVE-001',
        N'RFQ-T6-202612-001',
        N'Forged Trim Set for 300mm Ball Valve | مجموعه تریم فورج برای شیر توپی ۳۰۰',
        N'RFQ for forged trim components required for high-cycle ball valves in refinery service. Requesting heat-treatment and NACE compliance details.',
        N'Open',
        CONVERT(INT, CONVERT(VARCHAR(8), DATEADD(DAY, 14, GETDATE()), 112)),
        @ProjectID,
        @TodayKey,
        NULL,
        @Industry,
        N'استعلام برای قطعات تریم فورج موردنیاز شیرهای توپی سیکل‌بالا در سرویس پالایشگاهی. لطفاً جزئیات عملیات حرارتی و انطباق با NACE اعلام شود.'
    );

    INSERT INTO t_RFQItem (RFQID, ProductID, Quantity, Unit)
    VALUES
        (N'RFQ-T6-VALVE-001', @P1, 24.0000, N'EA'),
        (N'RFQ-T6-VALVE-001', @P4, 48.0000, N'SET');

    IF ISNULL(@S1, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status)
        VALUES (N'RFQ-T6-VALVE-001', @S1, N'Pending');

    IF ISNULL(@S2, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status)
        VALUES (N'RFQ-T6-VALVE-001', @S2, N'Pending');
END;

/* ------------------------------------------------------------
   RFQ 2: Sent
------------------------------------------------------------- */
IF NOT EXISTS (SELECT 1 FROM t_RFQ WHERE RFQID = N'RFQ-T6-VALVE-002')
BEGIN
    INSERT INTO t_RFQ (
        RFQID, RFQNumber, Title, Description, Status,
        DueDateKey, ProjectID, CreatedDateKey, CreatedBy,
        DemoIndustryCode, DescriptionLocal
    )
    VALUES (
        N'RFQ-T6-VALVE-002',
        N'RFQ-T6-202612-002',
        N'Electric Actuator Package for Shutdown Valves | پکیج عملگر برقی برای شیرهای قطع اضطراری',
        N'Inquiry for electric actuators with IP67 enclosure, torque certificate, and fail-safe options for ESD line valves.',
        N'Sent',
        CONVERT(INT, CONVERT(VARCHAR(8), DATEADD(DAY, 21, GETDATE()), 112)),
        @ProjectID,
        @TodayKey,
        NULL,
        @Industry,
        N'استعلام برای عملگر برقی با درجه حفاظت IP67، گواهی گشتاور و آپشن Fail-Safe برای شیرهای خط ESD.'
    );

    INSERT INTO t_RFQItem (RFQID, ProductID, Quantity, Unit)
    VALUES
        (N'RFQ-T6-VALVE-002', @P3, 12.0000, N'EA'),
        (N'RFQ-T6-VALVE-002', @P2, 12.0000, N'EA');

    IF ISNULL(@S1, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status, SentDateKey)
        VALUES (N'RFQ-T6-VALVE-002', @S1, N'Sent', @TodayKey);

    IF ISNULL(@S3, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status, SentDateKey)
        VALUES (N'RFQ-T6-VALVE-002', @S3, N'Sent', @TodayKey);
END;

/* ------------------------------------------------------------
   RFQ 3: Received (with quote comparison data)
------------------------------------------------------------- */
IF NOT EXISTS (SELECT 1 FROM t_RFQ WHERE RFQID = N'RFQ-T6-VALVE-003')
BEGIN
    INSERT INTO t_RFQ (
        RFQID, RFQNumber, Title, Description, Status,
        DueDateKey, ProjectID, CreatedDateKey, CreatedBy,
        DemoIndustryCode, DescriptionLocal
    )
    VALUES (
        N'RFQ-T6-VALVE-003',
        N'RFQ-T6-202612-003',
        N'Stainless Valve Body Casting Lot | بچ ریخته‌گری بدنه استنلس شیرآلات',
        N'RFQ for ASTM A351 CF8M body castings with radiography report and hydrotest readiness for export orders.',
        N'Received',
        CONVERT(INT, CONVERT(VARCHAR(8), DATEADD(DAY, 10, GETDATE()), 112)),
        @ProjectID,
        @TodayKey,
        NULL,
        @Industry,
        N'استعلام برای ریخته‌گری بدنه CF8M طبق ASTM A351 به‌همراه گزارش رادیوگرافی و آمادگی تست هیدرواستاتیک برای سفارش‌های صادراتی.'
    );

    INSERT INTO t_RFQItem (RFQID, ProductID, Quantity, Unit)
    VALUES
        (N'RFQ-T6-VALVE-003', @P5, 30.0000, N'EA'),
        (N'RFQ-T6-VALVE-003', @P2, 10.0000, N'EA');

    IF ISNULL(@S1, N'') <> N''
        INSERT INTO t_RFQResponse (
            RFQID, SupplierID, Status, QuoteAmount, Currency,
            ValidityDateKey, LeadTimeDays, Notes, SentDateKey, ResponseDateKey
        )
        VALUES (
            N'RFQ-T6-VALVE-003', @S1, N'Received', 78200.0000, N'USD',
            CONVERT(INT, CONVERT(VARCHAR(8), DATEADD(DAY, 30, GETDATE()), 112)),
            26,
            N'Includes material cert 3.1 and NDT summary.',
            @TodayKey,
            @TodayKey
        );

    IF ISNULL(@S2, N'') <> N''
        INSERT INTO t_RFQResponse (
            RFQID, SupplierID, Status, QuoteAmount, Currency,
            ValidityDateKey, LeadTimeDays, Notes, SentDateKey, ResponseDateKey
        )
        VALUES (
            N'RFQ-T6-VALVE-003', @S2, N'Received', 75550.0000, N'USD',
            CONVERT(INT, CONVERT(VARCHAR(8), DATEADD(DAY, 28, GETDATE()), 112)),
            29,
            N'Lower price with longer lead-time; machining tolerance +/-0.05mm.',
            @TodayKey,
            @TodayKey
        );

    IF ISNULL(@S3, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status, SentDateKey)
        VALUES (N'RFQ-T6-VALVE-003', @S3, N'Sent', @TodayKey);
END;

/* ------------------------------------------------------------
   RFQ 4: Open - maintenance spare set
------------------------------------------------------------- */
IF NOT EXISTS (SELECT 1 FROM t_RFQ WHERE RFQID = N'RFQ-T6-VALVE-004')
BEGIN
    INSERT INTO t_RFQ (
        RFQID, RFQNumber, Title, Description, Status,
        DueDateKey, ProjectID, CreatedDateKey, CreatedBy,
        DemoIndustryCode, DescriptionLocal
    )
    VALUES (
        N'RFQ-T6-VALVE-004',
        N'RFQ-T6-202612-004',
        N'Annual Spare Kit for Control Valve Fleet | کیت قطعات یدکی سالانه برای ناوگان شیر کنترلی',
        N'Annual blanket RFQ for stem seals, gland packing, and seat kits for after-sales maintenance contracts.',
        N'Open',
        CONVERT(INT, CONVERT(VARCHAR(8), DATEADD(DAY, 18, GETDATE()), 112)),
        @ProjectID,
        @TodayKey,
        NULL,
        @Industry,
        N'استعلام سالانه برای سیل استم، پکینگ گلند و کیت سیت جهت قراردادهای خدمات پس از فروش.'
    );

    INSERT INTO t_RFQItem (RFQID, ProductID, Quantity, Unit)
    VALUES
        (N'RFQ-T6-VALVE-004', @P4, 120.0000, N'SET'),
        (N'RFQ-T6-VALVE-004', @P6, 60.0000, N'EA');

    IF ISNULL(@S2, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status)
        VALUES (N'RFQ-T6-VALVE-004', @S2, N'Pending');

    IF ISNULL(@S3, N'') <> N''
        INSERT INTO t_RFQResponse (RFQID, SupplierID, Status)
        VALUES (N'RFQ-T6-VALVE-004', @S3, N'Pending');
END;

SELECT
    RFQID,
    RFQNumber,
    Title,
    Status,
    DueDateKey,
    DemoIndustryCode
FROM t_RFQ
WHERE RFQID IN (
    N'RFQ-T6-VALVE-001',
    N'RFQ-T6-VALVE-002',
    N'RFQ-T6-VALVE-003',
    N'RFQ-T6-VALVE-004'
)
ORDER BY RFQNumber;

