"""Run all 5 Rahkaran ETL scripts sequentially. Stops on first failure."""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import importlib

SCRIPTS = [
    'etl_rahkaran_currency_rates',
    'etl_rahkaran_inventory',
    'etl_rahkaran_purchase_orders',
    'etl_rahkaran_sales_orders',
    'etl_rahkaran_price_list',
]

def main():
    for name in SCRIPTS:
        print(f"\n=== Running {name} ===")
        t0 = time.time()
        mod = importlib.import_module(name)
        rc = mod.main(dry_run=False, since=None)
        print(f"=== {name} finished rc={rc} in {time.time()-t0:.1f}s ===\n")
        if rc != 0:
            print(f"Stopping: {name} failed with rc={rc}")
            return rc
    print("All ETL scripts completed successfully.")
    return 0

if __name__ == '__main__':
    sys.exit(main())