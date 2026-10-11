
Shad Rubika Traffic Anomaly Detection
Main Entry Point - Professional Menu


import sys
from pathlib import Path

# Add project root to path
ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from src.prepare_historical import HistoricalDataPreparer
from src.utils import setup_logger, DATA_RAW

logger = setup_logger(main)


def print_header()
    print(n + =  65)
    print(  SHAD + RUBIKA    Traffic Anomaly Detection System)
    print(=  65)


def menu()
    print_header()
    print(  1. آماده‌سازی داده تاریخی (Historical Preparation))
    print(  2. ساخت Baseline)
    print(  3. اجرای تشخیص روی داده جدید)
    print(  4. خروج)
    print(=  65)
    return input(گزینه مورد نظر را انتخاب کنید ).strip()


def run_prepare_historical()
    print(n--- مرحله آماده‌سازی داده تاریخی ---)
    print(fفایل‌های خام از مسیر زیر خوانده می‌شوندn{DATA_RAW}n)

    preparer = HistoricalDataPreparer()
    try
        output = preparer.run_full_pipeline()
        print(fnعملیات با موفقیت انجام شد.)
        print(fخروجی {output})
    except Exception as e
        logger.exception(خطا در آماده‌سازی داده تاریخی)
        print(fnخطا {e})


def main()
    while True
        choice = menu()

        if choice == 1
            run_prepare_historical()
        elif choice == 2
            print(n[این بخش در فاز بعدی پیاده‌سازی می‌شود])
        elif choice == 3
            print(n[این بخش در فاز بعدی پیاده‌سازی می‌شود])
        elif choice == 4
            print(nخروج از برنامه.)
            break
        else
            print(گزینه نامعتبر است.)


if __name__ == __main__
    main()