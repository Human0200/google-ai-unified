"""Non-interactive JSON bridge for the G1 catalog engine (used by gui.py)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

APP_DIR = Path(__file__).resolve().parent
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

from devices import prepare  # noqa: E402
from g1plus import (  # noqa: E402
    catalog_labels,
    check_ultra,
    describe,
    label_rows,
    launch_checkout,
    load_products,
    price_cell,
    renew_cell,
    scan,
    time_cell,
)
from session import BillingSession, prepare_server  # noqa: E402
from support import Adb, SetupError  # noqa: E402


def _enrich(rows: list[dict]) -> list[dict]:
    enriched = []
    for row in rows:
        item = dict(row)
        item["ui_price"] = price_cell(row)
        item["ui_time"] = time_cell(row)
        item["ui_renew"] = renew_cell(row)
        item["ui_describe"] = describe(row)
        enriched.append(item)
    return enriched


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Non-interactive catalog bridge for GUI")
    parser.add_argument("--action", required=True, choices=("scan", "ultra-check", "open-offer"))
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--offer-json", type=Path)
    parser.add_argument("--serial")
    parser.add_argument("--adb", type=Path)
    args = parser.parse_args()

    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)

    print("[1/4] Подготовка эмулятора и проверка Android root…", flush=True)
    if args.serial and args.adb:
        adb = Adb(args.adb, args.serial)
        adb.connect()
    else:
        adb = prepare(work, None, None, None)

    if not adb.root():
        raise SetupError("Android root не подтверждён (uid=0).")
    print("Android root подтверждён.", flush=True)

    print("[2/4] Проверка Google Play и Google One…", flush=True)
    adb.prepare_google()

    print("[3/4] Подключение Frida к Google One…", flush=True)
    import frida  # noqa: E402

    prepare_server(adb, work, frida.__version__, auto_restart=True)
    pid = adb.app_pid() or adb.open_google()
    catalog = load_products()
    labels = catalog_labels(catalog)
    session = BillingSession(adb, APP_DIR)

    try:
        session.attach(pid)
        if args.action == "scan":
            print("[4/4] Сканирование каталога Google Play (124+ SKU)…", flush=True)
            rows = label_rows(scan(session, catalog, None), labels)
            payload = {"status": "ok", "action": "scan", "offers": _enrich(rows)}
            args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Готово: найдено вариантов — {len(rows)}.", flush=True)
        elif args.action == "ultra-check":
            print("[4/4] Проверка Ultra-SKU в Google Play…", flush=True)
            rows = label_rows(check_ultra(session, catalog, labels), labels)
            payload = {"status": "ok", "action": "ultra-check", "offers": _enrich(rows)}
            args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Готово: Ultra-вариантов — {len(rows)}.", flush=True)
        elif args.action == "open-offer":
            if not args.offer_json or not args.offer_json.exists():
                raise SetupError("Не передан файл выбранного оффера (--offer-json).")
            row = json.loads(args.offer_json.read_text(encoding="utf-8"))
            print(f"[4/4] Открываю окно оплаты Google Play для {row.get('plan')} ({row.get('product')})…", flush=True)
            result = launch_checkout(session, row)
            if result.get("code") != 0:
                url = session.open_store_page(row["product"])
                result["store_url"] = url
            payload = {"status": "ok", "action": "open-offer", "result": result}
            args.out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"Результат вызова оплаты: code={result.get('code')} {result.get('message', '')}", flush=True)
    finally:
        session.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ОШИБКА: {exc}", file=sys.stderr, flush=True)
        raise SystemExit(1)
