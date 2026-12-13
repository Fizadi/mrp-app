"""Sync stg_Rahkaran_SalesOrder -> mrp_database."""
import os, sys, argparse
from datetime import datetime
from sqlalchemy import text
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from etl_common import (get_connections, get_watermark, write_run_log,
                        log_data_quality_exception, upsert_batch, TENANT_ID)

SCRIPT = 'etl_rahkaran_sales_orders'
SOURCE = 'Hamkaran_Database.dbo.stg_Rahkaran_SalesOrder'
TARGET = 'stg_Rahkaran_SalesOrder'
KEYS   = ['SONumber', 'SOLineRef', 'TenantID']

def main(dry_run=False, since=None):
    src_eng, tgt_eng = get_connections()
    started = datetime.now(); read = ins = upd = skip = 0
    status, error = 'Success', None; wm_before = wm_after = None
    try:
        with tgt_eng.begin() as tgt:
            wm = since or get_watermark(tgt, TARGET, SOURCE); wm_before = wm
            with src_eng.connect() as src:
                sql = f"""SELECT * FROM {SOURCE} WHERE TenantID = :tid
                          {('AND SourceTimestamp > :wm' if wm else '')}"""
                params = {'tid': TENANT_ID}
                if wm: params['wm'] = datetime.strptime(str(wm)[:8], '%Y%m%d')
                result = src.execute(text(sql), params).mappings().all()
            read = len(result); valid = []
            for r in result:
                if r['QtyOpen'] is None or r['QtyOpen'] < 0 or r['QtyDelivered'] > r['QtyOrdered']:
                    log_data_quality_exception(tgt, SCRIPT, r['PartRef'],
                        f"SO {r['SONumber']} line {r['SOLineRef']} bad QtyOpen")
                    skip += 1; continue
                prio = r['PriorityRating']
                if prio is None or not (1 <= prio <= 5): prio = 3
                valid.append({
                    'SONumber': r['SONumber'], 'SOLineRef': r['SOLineRef'],
                    'PartRef': r['PartRef'], 'CustomerRef': r['CustomerRef'],
                    'QtyOrdered': float(r['QtyOrdered']),
                    'QtyDelivered': float(r['QtyDelivered']),
                    'QtyOpen': float(r['QtyOpen']),
                    'DeliveryDateKey': r['DeliveryDateKey'],
                    'OrderDateKey': r['OrderDateKey'],
                    'PriorityRating': prio,
                    'IsFirmed': bool(r['IsFirmed']),
                    'ProjectRef': r['ProjectRef'],
                    'UnitPrice': float(r['UnitPrice']),
                    'CurrencyRef': r['CurrencyRef'],
                    'Status': r['Status'],
                    'TenantID': r['TenantID'], 'LastSyncAt': datetime.now(),
                })
            if not dry_run and valid:
                ins, upd, s2 = upsert_batch(tgt, TARGET, valid, KEYS); skip += s2
            wm_after = int(datetime.now().strftime('%Y%m%d'))
            if not dry_run:
                write_run_log(tgt, script=SCRIPT, source=SOURCE, target=TARGET,
                              tenant_id=TENANT_ID, started=started, finished=datetime.now(),
                              read=read, inserted=ins, updated=upd, skipped=skip,
                              status=status, error=error, wm_before=wm_before, wm_after=wm_after)
    except Exception as e:
        status, error = 'Failed', str(e)
        try:
            with tgt_eng.begin() as tgt:
                write_run_log(tgt, script=SCRIPT, source=SOURCE, target=TARGET,
                              tenant_id=TENANT_ID, started=started, finished=datetime.now(),
                              read=read, inserted=ins, updated=upd, skipped=skip,
                              status=status, error=error, wm_before=wm_before, wm_after=wm_after)
        except Exception: pass
        print(f"[{SCRIPT}] FAILED: {e}"); return 1
    print(f"[{SCRIPT}] read={read} inserted={ins} updated={upd} skipped={skip} dry_run={dry_run}")
    return 0

if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--dry-run', action='store_true')
    p.add_argument('--since', type=int, default=None)
    a = p.parse_args()
    sys.exit(main(a.dry_run, a.since))