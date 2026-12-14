"""Командная строка сервиса: python -m app.main <команда>.

  init                          применить db/init.sql (повторный запуск безопасен)
  simulate --count N --seed S   сгенерировать операции и провести их через движок правил
  import1c [--file F]           загрузить справочник клиентов из 1С (CSV)
  export1c [--file F] [--date]  выгрузить сводку за сутки для 1С (CSV)
  report                        отчёт в консоль
  serve                         запустить HTTP API и веб-панель
"""
import argparse
import logging
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import db, exchange, reports, service, simulate
from .repository import MssqlRepository
from .settings import Settings

log = logging.getLogger("app")


def money(x):
    return f"{x:,.2f}".replace(",", " ")


def cmd_init(settings, args):
    db.init_schema(settings)


def cmd_simulate(settings, args):
    repo = MssqlRepository(db.connect(settings))
    codes = [r["code"] for r in repo.query("SELECT code FROM dbo.client WHERE blocked = 0 ORDER BY code")]
    if not codes:
        sys.exit("в справочнике нет клиентов: сначала init или import1c")
    tz = ZoneInfo(settings.timezone)
    stats = Counter()
    now = datetime.now(timezone.utc).replace(microsecond=0)
    for raw in simulate.generate(args.count, codes, seed=args.seed, now=now):
        result = service.process(raw, repo, tz=tz, source="simulate")
        if result.errors:
            stats["ошибка данных"] += 1
        elif result.duplicate_request:
            stats["повторный запрос"] += 1
        else:
            stats[result.decision.status] += 1
    log.info("сгенерировано %s операций (seed=%s, номера SIM-%s-%s-...)", args.count, args.seed, args.seed,
             simulate.run_tag(now))
    for key in ("APPROVED", "DECLINED", "REVIEW", "ошибка данных", "повторный запрос"):
        if stats[key]:
            log.info("  %-16s %s", key, stats[key])


def cmd_import1c(settings, args):
    path = Path(args.file or Path(settings.exchange_dir) / "spravochnik_klientov.csv")
    rows = exchange.read_clients(path.read_text(encoding="utf-8-sig"))
    repo = MssqlRepository(db.connect(settings))
    added, updated, rejected = service.import_clients(rows, repo)
    log.info("справочник %s: добавлено %s, обновлено %s, отклонено %s", path.name, added, updated, len(rejected))
    for line_no, reason in rejected:
        log.info("  строка %s: %s", line_no, reason)


def cmd_export1c(settings, args):
    tz = ZoneInfo(settings.timezone)
    day = date.fromisoformat(args.date) if args.date else datetime.now(timezone.utc).astimezone(tz).date()
    path = Path(args.file or Path(settings.exchange_dir) / "svodka_dlya_1c.csv")
    repo = MssqlRepository(db.connect(settings))
    rows = reports.summary_for_1c(repo, day)
    path.write_text(exchange.write_summary(rows), encoding="utf-8")
    log.info("сводка за %s: %s клиентов -> %s", day.strftime("%d.%m.%Y"), len(rows), path)


def cmd_report(settings, args):
    tz = ZoneInfo(settings.timezone)
    repo = MssqlRepository(db.connect(settings))
    now = datetime.now(timezone.utc)
    print("Решения по операциям:")
    for r in reports.totals(repo):
        print(f"  {r['status']:<9} {r['n']:>5} опер. на {money(r['amount']):>15} ₽")
    print("\nСработавшие правила за 7 дней:")
    for r in reports.decline_reasons(repo, now - timedelta(days=7)):
        print(f"  {r['code']}  {r['title']:<38} {r['hits']:>4}")
    print(f"\nКлиенты на {now.astimezone(tz):%d.%m.%Y}:")
    print(f"  {'Код':<7} {'Дневной лимит':>14} {'Одобрено':>14} {'Доступно':>14} {'Опер.':>6}")
    for r in reports.clients_day(repo, now.astimezone(tz).date()):
        print(f"  {r['code']:<7} {money(r['daily_limit']):>14} {money(r['approved_amount']):>14} "
              f"{money(r['rest_day']):>14} {r['total']:>6}")


def cmd_serve(settings, args):
    import uvicorn

    uvicorn.run("app.server:app", host="0.0.0.0", port=args.port, log_level="info")


def main(argv=None):
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    parser = argparse.ArgumentParser(prog="python -m app.main", description="Сервис контроля лимитов")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    p = sub.add_parser("simulate")
    p.add_argument("--count", type=int, default=200)
    p.add_argument("--seed", type=int, default=42)
    p = sub.add_parser("import1c")
    p.add_argument("--file")
    p = sub.add_parser("export1c")
    p.add_argument("--file")
    p.add_argument("--date", help="ГГГГ-ММ-ДД, по умолчанию сегодня")
    sub.add_parser("report")
    p = sub.add_parser("serve")
    p.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)
    settings = Settings.from_env()
    {"init": cmd_init, "simulate": cmd_simulate, "import1c": cmd_import1c, "export1c": cmd_export1c,
     "report": cmd_report, "serve": cmd_serve}[args.cmd](settings, args)


if __name__ == "__main__":
    main()
