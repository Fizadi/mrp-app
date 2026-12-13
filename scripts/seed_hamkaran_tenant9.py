"""
Seed Hamkaran_Database with deterministic, coherent tenant-9 (solar EPC) sample data.
Idempotent: safe to re-run; each run wipes and re-inserts.
Requires: Hamkaran_Database with GNR3/LGS3/SLS3 schemas + 5 stg views.

Usage:
    python scripts/seed_hamkaran_tenant9.py
    python scripts/seed_hamkaran_tenant9.py --dry-run
"""
import os, sys, random, argparse
from datetime import date, datetime, timedelta
from decimal import Decimal
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
from app.core.db_config import get_db_connection_string  # noqa: E402

TENANT_ID = 9
SEED = 20261212  # deterministic

# ---------------------------------------------------------------- catalogs
CURRENCIES = [
    # (Ref, Code, Name)
    ('IRR', 'IRR', 'Iranian Rial'),
    ('USD', 'USD', 'US Dollar'),
    ('EUR', 'EUR', 'Euro'),
]

# 12 months of FX rates. Fixed, illustrative ramp.
MONTHS = [(2026, m) for m in range(1, 13)]
USD_TO_IRR = [550000, 565000, 580000, 600000, 615000, 630000,
              650000, 665000, 680000, 695000, 710000, 720000]
EUR_TO_IRR_OFFSET = [1.10, 1.10, 1.09, 1.10, 1.11, 1.10,
                     1.10, 1.09, 1.10, 1.10, 1.11, 1.10]

PARTIES = [
    # (Ref, Name, Kind, Country)
    ('SUP-CN-01', 'Sungrow China Co.',        'Supplier', 'China'),
    ('SUP-CN-02', 'Trina Solar Ltd.',         'Supplier', 'China'),
    ('SUP-TR-01', 'Kaco Turkey A.S.',         'Supplier', 'Turkey'),
    ('SUP-DE-01', 'SMA Solar AG',             'Supplier', 'Germany'),
    ('SUP-IR-01', 'Kavir Cable Co.',          'Supplier', 'Iran'),
    ('SUP-IR-02', 'Zamyad Steel',             'Supplier', 'Iran'),
    ('SUP-IR-03', 'Pars Logistics',           'Supplier', 'Iran'),
    ('SUP-IR-04', 'Arya Engineering',         'Supplier', 'Iran'),
    ('CUS-IR-01', 'Mapna Group',              'Customer', 'Iran'),
    ('CUS-IR-02', 'Iran Khodro Industrial',   'Customer', 'Iran'),
    ('CUS-IR-03', 'Pasargad Energy',          'Customer', 'Iran'),
    ('CUS-IR-04', 'Tehran Municipality',      'Customer', 'Iran'),
    ('CUS-IR-05', 'Sahand Industrial Park',   'Customer', 'Iran'),
    ('CUS-IR-06', 'Golestan Cement',          'Customer', 'Iran'),
]

PART_CATEGORIES = [
    ('CAT-PV',   'PV Modules'),
    ('CAT-INV',  'Inverters'),
    ('CAT-MNT',  'Mounting'),
    ('CAT-CBL',  'Cables & Connectors'),
    ('CAT-PROT', 'Protection'),
    ('CAT-MTR',  'Metering'),
    ('CAT-STR',  'Steel Structure'),
    ('CAT-SRV',  'Services'),
]

# (Ref, Code, Name, NameFa, Unit, CatRef, ProcType, MOQ, Safety, Batch, LeadDays, Var)
PARTS = [
    # PV modules
    ('PRT-PV-550',  'PV-550',  'Solar Panel 550W Mono',    'پنل ۵۵۰ وات',      'PCS', 'CAT-PV',   'Buy',  20, 10, 20, 75, 5),
    ('PRT-PV-450',  'PV-450',  'Solar Panel 450W Poly',    'پنل ۴۵۰ وات',      'PCS', 'CAT-PV',   'Buy',  20, 10, 20, 60, 5),
    ('PRT-PV-600',  'PV-600',  'Solar Panel 600W Bifacial','پنل ۶۰۰ وات',      'PCS', 'CAT-PV',   'Buy',  20, 10, 20, 80, 7),
    # Inverters
    ('PRT-INV-50',  'INV-50',  'String Inverter 50kW',    'اینورتر ۵۰ کیلو',   'PCS', 'CAT-INV',  'Buy',   1,  0,  1, 90, 10),
    ('PRT-INV-100', 'INV-100', 'String Inverter 100kW',   'اینورتر ۱۰۰ کیلو',  'PCS', 'CAT-INV',  'Buy',   1,  0,  1, 90, 10),
    ('PRT-INV-30H', 'INV-30H', 'Hybrid Inverter 30kW',    'اینورتر هیبرید',    'PCS', 'CAT-INV',  'Buy',   1,  0,  1, 75, 8),
    # Mounting
    ('PRT-RAIL',    'MNT-RAIL','Aluminum Mounting Rail',  'ریل آلومینیوم',     'M',   'CAT-MNT',  'Buy', 100, 50,100, 30, 3),
    ('PRT-CLAMP-M', 'MNT-CM',  'Mid Clamp',               'گیره وسط',          'PCS', 'CAT-MNT',  'Buy', 200,100,200, 25, 3),
    ('PRT-CLAMP-E', 'MNT-CE',  'End Clamp',               'گیره انتهایی',       'PCS', 'CAT-MNT',  'Buy', 200,100,200, 25, 3),
    ('PRT-SCREW',   'MNT-SCR', 'Ground Screw',            'پیچ زمینی',         'PCS', 'CAT-MNT',  'Buy', 100, 50,100, 30, 3),
    # Cables
    ('PRT-CBL-DC6', 'CBL-DC6', 'DC Cable 6mm² Red',       'کابل DC ۶',        'M',   'CAT-CBL',  'Buy', 500,200,500, 20, 2),
    ('PRT-CBL-DC6B','CBL-DC6B','DC Cable 6mm² Black',     'کابل DC ۶ مشکی',   'M',   'CAT-CBL',  'Buy', 500,200,500, 20, 2),
    ('PRT-CBL-AC25','CBL-AC25','AC Cable 4×25mm²',        'کابل AC ۴×۲۵',     'M',   'CAT-CBL',  'Buy', 200,100,200, 25, 3),
    ('PRT-MC4',     'CBL-MC4', 'MC4 Connector Pair',      'کانکتور MC4',      'PAIR','CAT-CBL',  'Buy', 100, 50,100, 15, 2),
    # Protection
    ('PRT-COMB-8',  'PROT-CB8','Combiner Box 8-in',       'باکس ترکیب ۸',      'PCS', 'CAT-PROT', 'Buy',   5,  2,  5, 40, 5),
    ('PRT-DCBRK',   'PROT-DCB','DC Breaker 32A',          'کلید DC ۳۲ آمپر',   'PCS', 'CAT-PROT', 'Buy',  20, 10, 20, 30, 3),
    ('PRT-SPD',     'PROT-SPD','Surge Arrester Type 2',   'برقگیر تایپ ۲',     'PCS', 'CAT-PROT', 'Buy',  20, 10, 20, 35, 4),
    ('PRT-FUSE',    'PROT-FU', 'DC Fuse 15A',             'فیوز DC ۱۵ آمپر',   'PCS', 'CAT-PROT', 'Buy', 100, 50,100, 20, 2),
    # Metering
    ('PRT-MTR-BID', 'MTR-BID', 'Bidirectional Meter',     'کنتور دوطرفه',      'PCS', 'CAT-MTR',  'Buy',   2,  1,  2, 45, 5),
    ('PRT-CT',      'MTR-CT',  'Current Transformer 200A','ترانس جریان',       'PCS', 'CAT-MTR',  'Buy',  10,  5, 10, 30, 3),
    ('PRT-LOGGER',  'MTR-LOG', 'Energy Logger',           'دیتالاگر انرژی',    'PCS', 'CAT-MTR',  'Buy',   2,  1,  2, 60, 6),
    # Steel structure (Make)
    ('PRT-STR-FRM', 'STR-FRM', 'Steel Frame Assembly',    'قاب فولادی',        'PCS', 'CAT-STR',  'Make', 10,  5, 10, 10, 2),
    ('PRT-STR-BAS', 'STR-BAS', 'Concrete Base',           'پایه بتنی',         'PCS', 'CAT-STR',  'Make', 10,  5, 10,  7, 1),
    ('PRT-STR-TRY', 'STR-TRY', 'Cable Tray 3m',           'سینی کابل ۳ متر',   'PCS', 'CAT-STR',  'Make', 20, 10, 20, 12, 2),
    # Services (Make)
    ('PRT-SRV-ENG', 'SRV-ENG', 'Engineering Design',      'طراحی مهندسی',      'HR',  'CAT-SRV',  'Make',  1,  0,  1,  5, 1),
    ('PRT-SRV-INS', 'SRV-INS', 'Installation Labor',      'نیروی نصب',         'HR',  'CAT-SRV',  'Make',  1,  0,  1,  3, 1),
]

STORES = [
    ('WH-MAIN', 'Main Warehouse'),
    ('WH-SITE', 'Site A Warehouse'),
    ('WH-TRNS', 'In Transit'),
]

PRICE_LISTS = [
    # Ref, Name, CurrencyRef
    ('PL-CN-USD', 'China Suppliers USD', 'USD'),
    ('PL-TR-USD', 'Turkey Suppliers USD','USD'),
    ('PL-DE-EUR', 'Germany Suppliers EUR','EUR'),
    ('PL-IR-IRR', 'Domestic Suppliers IRR','IRR'),
]

# Per-part base price in its supplier currency (illustrative, realistic-scale)
# price_irr = base; usd_price ~ base/700000; eur_price ~ base/770000
PRICE_MAP = {
    # part_ref: (currency, unit_price)
    'PRT-PV-550':  ('USD', 0.14),    # $0.14/W → 550W ≈ $77
    'PRT-PV-450':  ('USD', 0.15),
    'PRT-PV-600':  ('USD', 0.13),
    'PRT-INV-50':  ('USD', 4200),
    'PRT-INV-100': ('USD', 7800),
    'PRT-INV-30H': ('USD', 3500),
    'PRT-RAIL':    ('IRR', 380000),
    'PRT-CLAMP-M': ('IRR', 18000),
    'PRT-CLAMP-E': ('IRR', 20000),
    'PRT-SCREW':   ('IRR', 45000),
    'PRT-CBL-DC6': ('IRR', 95000),
    'PRT-CBL-DC6B':('IRR', 95000),
    'PRT-CBL-AC25':('IRR', 720000),
    'PRT-MC4':     ('IRR', 65000),
    'PRT-COMB-8':  ('EUR', 180),
    'PRT-DCBRK':   ('EUR', 35),
    'PRT-SPD':     ('EUR', 55),
    'PRT-FUSE':    ('IRR', 120000),
    'PRT-MTR-BID': ('EUR', 420),
    'PRT-CT':      ('EUR', 85),
    'PRT-LOGGER':  ('EUR', 650),
    'PRT-STR-FRM': ('IRR', 4800000),
    'PRT-STR-BAS': ('IRR', 1500000),
    'PRT-STR-TRY': ('IRR', 900000),
    'PRT-SRV-ENG': ('IRR', 2500000),
    'PRT-SRV-INS': ('IRR', 800000),
}

# Suppliers per part for PO generation
SUPPLIER_FOR_CURRENCY = {
    'USD_CN': ['SUP-CN-01', 'SUP-CN-02'],
    'USD_TR': ['SUP-TR-01'],
    'EUR_DE': ['SUP-DE-01'],
    'IRR':    ['SUP-IR-01', 'SUP-IR-02', 'SUP-IR-03', 'SUP-IR-04'],
}

# BOMs (parent → children). Keep shallow (2 levels max) for realism.
BOMS = [
    # Solar project (hypothetical assembly) uses many parts.
    ('PRT-STR-FRM', [
        ('PRT-STR-BAS', 1),
        ('PRT-STR-TRY', 2),
        ('PRT-RAIL',   10),
        ('PRT-SCREW',  20),
    ]),
]

# Sales order projects
PROJECTS = [
    'PRJ-SOLAR-01',  # 5MW utility
    'PRJ-SOLAR-02',  # 1MW rooftop
    'PRJ-SOLAR-03',  # 500kW industrial
    'PRJ-SOLAR-04',  # 2MW commercial
    'PRJ-SOLAR-05',  # 300kW demo
]

# ---------------------------------------------------------------- engine
def get_engine():
    """SQLAlchemy engine for Hamkaran_Database, wrapping db_config's ODBC string."""
    from sqlalchemy.engine import URL
    odbc_str = get_db_connection_string(database='Hamkaran_Database')
    if not odbc_str or not isinstance(odbc_str, str):
        raise RuntimeError(f"db_config returned invalid ODBC string: {odbc_str!r}")
    url = URL.create("mssql+pyodbc", query={"odbc_connect": odbc_str})
    return create_engine(url, pool_pre_ping=True, future=True)



def month_end(y, m):
    if m == 12:
        return date(y, 12, 31)
    return date(y, m + 1, 1) - timedelta(days=1)

# ---------------------------------------------------------------- seed
def seed(engine, dry_run=False):
    rnd = random.Random(SEED)
    today = date(2026, 12, 12)

    with engine.begin() as conn:
        # Wipe (order respects FKs; we have no real FKs, but logical order)
        for t in ['LGS3.ReceiptItem', 'LGS3.Receipt',
                  'LGS3.PurchaseOrderItem', 'LGS3.PurchaseOrder',
                  'SLS3.DeliveryItem', 'SLS3.Delivery',
                  'SLS3.InvoiceItem', 'SLS3.Invoice',
                  'LGS3.InventoryReservation',
                  'LGS3.InventoryVoucherItem', 'LGS3.InventoryVoucher',
                  'LGS3.PriceListItem', 'LGS3.PriceList',
                  'LGS3.Part', 'LGS3.PartCategory',
                  'LGS3.Store',
                  'GNR3.Party', 'GNR3.CurrencyRate', 'GNR3.Currency']:
            conn.execute(text(f'DELETE FROM {t};'))

        # Currencies
        for ref, code, name in CURRENCIES:
            conn.execute(text("INSERT INTO GNR3.Currency (Ref, Code, Name, CompanyRef) VALUES (:r,:c,:n,9)"),
                         {'r': ref, 'c': code, 'n': name})

        # Currency rates (month-end, 12 months)
        for i, (y, m) in enumerate(MONTHS):
            rate_usd = USD_TO_IRR[i]
            rate_eur = int(rate_usd * EUR_TO_IRR_OFFSET[i])
            d = month_end(y, m)
            conn.execute(text("INSERT INTO GNR3.CurrencyRate (Ref, RateDate, RateToIRR, CompanyRef) VALUES ('IRR', :d, 1, 9)"), {'d': d})
            conn.execute(text("INSERT INTO GNR3.CurrencyRate (Ref, RateDate, RateToIRR, CompanyRef) VALUES ('USD', :d, :r, 9)"),
                         {'d': d, 'r': Decimal(rate_usd)})
            conn.execute(text("INSERT INTO GNR3.CurrencyRate (Ref, RateDate, RateToIRR, CompanyRef) VALUES ('EUR', :d, :r, 9)"),
                         {'d': d, 'r': Decimal(rate_eur)})

        # Parties
        for ref, name, kind, country in PARTIES:
            conn.execute(text("INSERT INTO GNR3.Party (Ref, Name, Kind, Country, CompanyRef) VALUES (:r,:n,:k,:c,9)"),
                         {'r': ref, 'n': name, 'k': kind, 'c': country})

        # Part categories
        for ref, name in PART_CATEGORIES:
            conn.execute(text("INSERT INTO LGS3.PartCategory (Ref, Name, CompanyRef) VALUES (:r,:n,9)"),
                         {'r': ref, 'n': name})

        # Parts
        for (ref, code, name, fa, unit, cat, proc, moq, safety, batch, lead, var) in PARTS:
            conn.execute(text("""
                INSERT INTO LGS3.Part (Ref, Code, Name, NameFa, Unit, CategoryRef,
                                       ProcurementType, MinOrderQty, SafetyStock,
                                       BatchSize, LeadTimeDays, LeadTimeVariability, CompanyRef)
                VALUES (:r,:c,:n,:f,:u,:cat,:p,:m,:s,:b,:l,:v,9)
            """), {'r': ref, 'c': code, 'n': name, 'f': fa, 'u': unit,
                   'cat': cat, 'p': proc, 'm': Decimal(moq), 's': Decimal(safety),
                   'b': Decimal(batch), 'l': lead, 'v': var})

        # Stores
        for ref, name in STORES:
            conn.execute(text("INSERT INTO LGS3.Store (Ref, Name, CompanyRef) VALUES (:r,:n,9)"),
                         {'r': ref, 'n': name})

        # Price lists
        for ref, name, cur in PRICE_LISTS:
            eff = date(2026, 1, 1)
            conn.execute(text("INSERT INTO LGS3.PriceList (Ref, Name, CurrencyRef, EffectiveDate, CompanyRef) VALUES (:r,:n,:c,:e,9)"),
                         {'r': ref, 'n': name, 'c': cur, 'e': eff})

        # PriceListItem — one row per part per list matching its currency, plus one historical row
        pl_for_cur = {'USD': 'PL-CN-USD', 'EUR': 'PL-DE-EUR', 'IRR': 'PL-IR-IRR'}
        pli_idx = 0
        for part_ref, (cur, base) in PRICE_MAP.items():
            pl_ref = pl_for_cur[cur]
            # Two history points: -12mo (lower), now
            for offset, mult in [(-365, Decimal('0.88')), (-180, Decimal('0.94')), (0, Decimal('1.0'))]:
                eff = today + timedelta(days=offset)
                price = Decimal(str(base)) * mult
                pli_idx += 1
                # missing-price demo: skip PRT-LOGGER (deliberately no price)
                if part_ref == 'PRT-LOGGER':
                    continue
                conn.execute(text("""
                    INSERT INTO LGS3.PriceListItem
                    (Ref, PriceListRef, PartRef, SupplierRef, Fee, EffectiveDate, ExpiryDate, CompanyRef)
                    VALUES (:r,:pl,:p,:s,:f,:e,NULL,9)
                """), {'r': f'PLI-{pli_idx:04d}', 'pl': pl_ref, 'p': part_ref,
                       's': None, 'f': price, 'e': eff})

        # Inventory vouchers — seed some stock for fast movers
        stock_map = {
            'PRT-CBL-DC6': 5000, 'PRT-CBL-DC6B': 4800, 'PRT-CBL-AC25': 1200,
            'PRT-MC4': 800, 'PRT-CLAMP-M': 1500, 'PRT-CLAMP-E': 1400,
            'PRT-COMB-8': 25, 'PRT-DCBRK': 60, 'PRT-FUSE': 400,
            'PRT-RAIL': 600, 'PRT-SCREW': 700,
            'PRT-INV-50': 2, 'PRT-INV-100': 1,   # low stock → triggers shortages
            # PV modules deliberately absent → all shortage → PO-driven
        }
        vno = 0
        for part_ref, qty in stock_map.items():
            vno += 1
            store = 'WH-MAIN'
            v_ref = f'IV-{vno:04d}'
            d = today - timedelta(days=rnd.randint(30, 120))
            conn.execute(text("INSERT INTO LGS3.InventoryVoucher (Ref, VoucherNo, VoucherDate, StoreRef, Type, CompanyRef) VALUES (:r,:n,:d,:s,'In',9)"),
                         {'r': v_ref, 'n': f'IVN-{vno:04d}', 'd': d, 's': store})
            conn.execute(text("INSERT INTO LGS3.InventoryVoucherItem (Ref, VoucherRef, PartRef, Qty, Direction, CompanyRef) VALUES (:r,:v,:p,:q,'In',9)"),
                         {'r': f'IVI-{vno:04d}', 'v': v_ref, 'p': part_ref, 'q': Decimal(qty)})

        # 2 reservations (drives the frozen-stock demo)
        conn.execute(text("""
            INSERT INTO LGS3.InventoryReservation (Ref, PartRef, StoreRef, Qty, RefType, RefID, CompanyRef)
            VALUES ('RES-001','PRT-CBL-DC6','WH-MAIN',1500,'SalesOrder','SO-0003',9);
        """))
        conn.execute(text("""
            INSERT INTO LGS3.InventoryReservation (Ref, PartRef, StoreRef, Qty, RefType, RefID, CompanyRef)
            VALUES ('RES-002','PRT-MC4','WH-MAIN',300,'SalesOrder','SO-0002',9);
        """))

        # 12 Purchase Orders, mix of statuses/dates/currencies
        po_seed = [
            # (ref, number, supplier, order_date, currency, project, status)
            ('PO-0001','PO-0001','SUP-CN-01', today - timedelta(days=45), 'USD', 'PRJ-SOLAR-01', 'Open'),
            ('PO-0002','PO-0002','SUP-CN-02', today - timedelta(days=30), 'USD', 'PRJ-SOLAR-01', 'Approved'),
            ('PO-0003','PO-0003','SUP-DE-01', today - timedelta(days=20), 'EUR', 'PRJ-SOLAR-02', 'Open'),
            ('PO-0004','PO-0004','SUP-TR-01', today - timedelta(days=15), 'USD', 'PRJ-SOLAR-02', 'Open'),
            ('PO-0005','PO-0005','SUP-IR-01', today - timedelta(days=10), 'IRR', 'PRJ-SOLAR-03', 'Approved'),
            ('PO-0006','PO-0006','SUP-IR-02', today - timedelta(days=8),  'IRR', 'PRJ-SOLAR-03', 'Open'),
            ('PO-0007','PO-0007','SUP-CN-01', today - timedelta(days=5),  'USD', 'PRJ-SOLAR-04', 'Open'),
            ('PO-0008','PO-0008','SUP-DE-01', today - timedelta(days=3),  'EUR', 'PRJ-SOLAR-04', 'Open'),
            ('PO-0009','PO-0009','SUP-IR-03', today - timedelta(days=2),  'IRR', None,           'Open'),
            ('PO-0010','PO-0010','SUP-CN-02', today - timedelta(days=60), 'USD', 'PRJ-SOLAR-05', 'Closed'),
            ('PO-0011','PO-0011','SUP-IR-04', today - timedelta(days=1),  'IRR', None,           'Canceled'),
            ('PO-0012','PO-0012','SUP-TR-01', today - timedelta(days=40), 'USD', 'PRJ-SOLAR-01', 'Open'),
        ]
        for ref, number, sup, odate, cur, proj, status in po_seed:
            conn.execute(text("""
                INSERT INTO LGS3.PurchaseOrder (Ref, Number, SupplierRef, OrderDate, CurrencyRef, ProjectRef, Status, CompanyRef)
                VALUES (:r,:n,:s,:d,:c,:p,:st,9)
            """), {'r': ref, 'n': number, 's': sup, 'd': odate, 'c': cur, 'p': proj, 'st': status})

        # PO items: 2-4 lines per PO
        po_line_choices = {
            'PO-0001': [('PRT-PV-550', 500), ('PRT-PV-600', 200)],
            'PO-0002': [('PRT-PV-550', 300)],
            'PO-0003': [('PRT-INV-50', 4), ('PRT-INV-100', 2)],
            'PO-0004': [('PRT-INV-30H', 3)],
            'PO-0005': [('PRT-CBL-AC25', 600), ('PRT-MC4', 300)],
            'PO-0006': [('PRT-RAIL', 500)],
            'PO-0007': [('PRT-PV-600', 600)],
            'PO-0008': [('PRT-COMB-8', 8)],
            'PO-0009': [('PRT-SCREW', 400)],
            'PO-0010': [('PRT-PV-450', 200)],
            'PO-0011': [('PRT-MTR-BID', 5)],
            'PO-0012': [('PRT-INV-50', 2)],
        }
        pline = 0
        for ref, lines in po_line_choices.items():
            for part_ref, qty in lines:
                pline += 1
                cur = next(c for r,_,_,_,c,_,_ in po_seed if r == ref)
                _, base_price = PRICE_MAP[part_ref]
                price = Decimal(str(base_price))
                expected = today + timedelta(days=rnd.randint(5, 90))
                conn.execute(text("""
                    INSERT INTO LGS3.PurchaseOrderItem (Ref, PORef, PartRef, Qty, Price, ExpectedDate, CompanyRef)
                    VALUES (:r,:po,:p,:q,:pr,:e,9)
                """), {'r': f'POI-{pline:04d}', 'po': ref, 'p': part_ref,
                       'q': Decimal(qty), 'pr': price, 'e': expected})

        # Partial receipts: PO-0002 received 100 of 300, PO-0003 received 1 of 4
        conn.execute(text("INSERT INTO LGS3.Receipt (Ref, PONumber, ReceiptDate, CompanyRef) VALUES ('RC-001','PO-0002',:d,9)"),
                     {'d': today - timedelta(days=10)})
        conn.execute(text("INSERT INTO LGS3.ReceiptItem (Ref, ReceiptRef, PartRef, Qty, CompanyRef) VALUES ('RCI-001','RC-001','PRT-PV-550',100,9)"))
        conn.execute(text("INSERT INTO LGS3.Receipt (Ref, PONumber, ReceiptDate, CompanyRef) VALUES ('RC-002','PO-0003',:d,9)"),
                     {'d': today - timedelta(days=5)})
        conn.execute(text("INSERT INTO LGS3.ReceiptItem (Ref, ReceiptRef, PartRef, Qty, CompanyRef) VALUES ('RCI-002','RC-002','PRT-INV-50',1,9)"))

        # 10 Sales Orders
        so_seed = [
            # (ref, number, customer, order_date, status, project, priority, firmed)
            ('SO-0001','SO-0001','CUS-IR-01', today - timedelta(days=60), 'Confirmed','PRJ-SOLAR-01',1,True),
            ('SO-0002','SO-0002','CUS-IR-02', today - timedelta(days=45), 'Confirmed','PRJ-SOLAR-02',2,True),
            ('SO-0003','SO-0003','CUS-IR-03', today - timedelta(days=30), 'Open',     'PRJ-SOLAR-03',3,False),
            ('SO-0004','SO-0004','CUS-IR-04', today - timedelta(days=25), 'Confirmed','PRJ-SOLAR-04',2,True),
            ('SO-0005','SO-0005','CUS-IR-05', today - timedelta(days=20), 'Open',     'PRJ-SOLAR-05',4,False),
            ('SO-0006','SO-0006','CUS-IR-06', today - timedelta(days=15), 'Open',     None,         5,False),
            ('SO-0007','SO-0007','CUS-IR-01', today - timedelta(days=10), 'Confirmed','PRJ-SOLAR-01',2,True),
            ('SO-0008','SO-0008','CUS-IR-03', today - timedelta(days=7),  'Open',     'PRJ-SOLAR-03',3,False),
            ('SO-0009','SO-0009','CUS-IR-04', today - timedelta(days=3),  'Confirmed','PRJ-SOLAR-04',1,True),
            ('SO-0010','SO-0010','CUS-IR-05', today - timedelta(days=1),  'Open',     'PRJ-SOLAR-05',4,False),
        ]
        for ref, number, cust, odate, status, proj, prio, firmed in so_seed:
            conn.execute(text("""
                INSERT INTO SLS3.Invoice (Ref, Number, CustomerRef, InvoiceDate, Type, Status, ProjectRef, PriorityRating, IsFirmed, CompanyRef)
                VALUES (:r,:n,:c,:d,'Order',:st,:p,:pr,:f,9)
            """), {'r': ref, 'n': number, 'c': cust, 'd': odate, 'st': status,
                   'p': proj, 'pr': prio, 'f': 1 if firmed else 0})

        # SO items: 2-4 parts per SO, delivery dates in next 6 months
        so_lines = {
            'SO-0001': [('PRT-PV-550', 600), ('PRT-INV-50', 4)],
            'SO-0002': [('PRT-PV-550', 200), ('PRT-INV-30H', 2)],
            'SO-0003': [('PRT-CBL-DC6', 800), ('PRT-MC4', 400), ('PRT-CBL-AC25', 200)],
            'SO-0004': [('PRT-PV-600', 500), ('PRT-INV-100', 2)],
            'SO-0005': [('PRT-RAIL', 400), ('PRT-CLAMP-M', 1200)],
            'SO-0006': [('PRT-SRV-ENG', 200)],
            'SO-0007': [('PRT-PV-450', 150)],
            'SO-0008': [('PRT-COMB-8', 5), ('PRT-DCBRK', 20)],
            'SO-0009': [('PRT-INV-100', 2)],
            'SO-0010': [('PRT-SRV-INS', 300)],
        }
        sline = 0
        for ref, lines in so_lines.items():
            for part_ref, qty in lines:
                sline += 1
                ddate = today + timedelta(days=rnd.randint(5, 180))
                cur = 'IRR' if part_ref.startswith('PRT-SRV') else PRICE_MAP[part_ref][0]
                _, base = PRICE_MAP[part_ref]
                price = Decimal(str(base)) * Decimal('1.15')  # 15% margin
                conn.execute(text("""
                    INSERT INTO SLS3.InvoiceItem (Ref, InvoiceRef, PartRef, Qty, UnitPrice, CurrencyRef, DeliveryDate, CompanyRef)
                    VALUES (:r,:inv,:p,:q,:pr,:c,:d,9)
                """), {'r': f'SOI-{sline:04d}', 'inv': ref, 'p': part_ref,
                       'q': Decimal(qty), 'pr': price, 'c': cur, 'd': ddate})

        # A couple of deliveries (partial fulfillment)
        conn.execute(text("INSERT INTO SLS3.Delivery (Ref, InvoiceRef, DeliveryDate, CompanyRef) VALUES ('DL-001','SO-0002',:d,9)"),
                     {'d': today - timedelta(days=5)})
        conn.execute(text("INSERT INTO SLS3.DeliveryItem (Ref, DeliveryRef, PartRef, Qty, CompanyRef) VALUES ('DLI-001','DL-001','PRT-PV-550',50,9)"))

        if dry_run:
            raise SystemExit(0)

        # Verify
        counts = {}
        for t in ['GNR3.Currency','GNR3.CurrencyRate','GNR3.Party',
                  'LGS3.PartCategory','LGS3.Part','LGS3.Store','LGS3.PriceList',
                  'LGS3.PriceListItem','LGS3.InventoryVoucher','LGS3.InventoryVoucherItem',
                  'LGS3.InventoryReservation','LGS3.PurchaseOrder','LGS3.PurchaseOrderItem',
                  'LGS3.Receipt','LGS3.ReceiptItem',
                  'SLS3.Invoice','SLS3.InvoiceItem','SLS3.Delivery','SLS3.DeliveryItem']:
            counts[t] = conn.execute(text(f'SELECT COUNT(*) FROM {t}')).scalar()
        print('Seed complete. Row counts:')
        for t, n in counts.items():
            print(f'  {t:30s} {n}')

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--dry-run', action='store_true')
    a = p.parse_args()
    eng = get_engine()
    seed(eng, dry_run=a.dry_run)

if __name__ == '__main__':
    main()