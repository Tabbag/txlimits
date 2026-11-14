"""Подключение к SQL Server и применение скрипта схемы."""
import logging
import re
import time
from pathlib import Path

from .repository import connect_mssql

log = logging.getLogger("app.db")
INIT_SQL = Path(__file__).resolve().parent.parent / "db" / "init.sql"


def connect(settings, database=None, retries=30, delay=2):
    """SQL Server стартует дольше приложения, поэтому подключаемся с повторами."""
    import pymssql

    for attempt in range(1, retries + 1):
        try:
            return connect_mssql(settings, database)
        except pymssql.Error as exc:
            log.warning("БД недоступна (попытка %s/%s): %s", attempt, retries, str(exc)[:120])
            time.sleep(delay)
    raise RuntimeError("не удалось подключиться к SQL Server")


def batches(script):
    """Делит скрипт на пакеты по строкам GO."""
    return [b for b in re.split(r"^\s*GO\s*$", script, flags=re.M | re.I) if b.strip()]


def init_schema(settings, path=INIT_SQL):
    """Выполняет db/init.sql. Скрипт идемпотентный: повторный запуск ничего не ломает."""
    conn = connect(settings, database="master")
    cur = conn.cursor()
    script = Path(path).read_text(encoding="utf-8")
    if settings.db_name != "limits":   # тестовая база: то же содержимое под другим именем
        name = settings.db_name
        script = script.replace("N'limits'", f"N'{name}'").replace("DATABASE limits", f"DATABASE {name}")
        script = script.replace("USE limits;", f"USE {settings.db_name};")
    for batch in batches(script):
        cur.execute(batch)
    conn.close()
    log.info("схема %s применена", settings.db_name)
