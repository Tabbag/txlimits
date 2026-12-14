"""Интеграционные тесты на настоящем SQL Server (база limits_test).

Запускаются, если задан DB_HOST: docker compose --profile test run --rm --build test.
Без базы пропускаются, поэтому обычный pytest проходит у любого.
"""
import os
import threading
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app import db, exchange, reports, service
from app.domain import APPROVED
from app.repository import MssqlRepository
from app.settings import Settings
from tests.conftest import NOW, TZ, raw_tx

pytestmark = pytest.mark.skipif(not os.environ.get("DB_HOST"), reason="нет базы: задайте DB_HOST")

SETTINGS = replace(Settings.from_env(), db_name="limits_test")
SAMPLE = Path(__file__).resolve().parent.parent / "exchange" / "spravochnik_klientov.csv"


@pytest.fixture(scope="module", autouse=True)
def schema():
    db.init_schema(SETTINGS)
    db.init_schema(SETTINGS)          # второй прогон: скрипт идемпотентный
    yield


@pytest.fixture
def repo():
    conn = db.connect(SETTINGS)
    cur = conn.cursor()
    for sql in ("DELETE FROM dbo.txn_reason", "DELETE FROM dbo.txn", "DELETE FROM dbo.rejected_input",
                "UPDATE dbo.[rule] SET enabled = 1"):
        cur.execute(sql)
    yield MssqlRepository(conn)
    conn.close()


def test_schema_is_idempotent(repo):
    counts = repo.query("SELECT (SELECT COUNT(*) FROM dbo.[rule]) AS rules, "
                        "(SELECT COUNT(*) FROM dbo.client WHERE code IN ('CL-001','CL-002','CL-003')) AS clients")[0]
    assert counts == {"rules": 10, "clients": 3}


def test_rules_are_read_from_database(repo):
    by_code = {r.code: r for r in repo.rules()}
    assert by_code["R08"].params == {"window_sec": 60, "max_count": 3}
    assert by_code["R09"].action == "REVIEW"


def test_decision_and_reasons_are_stored(repo):
    result = service.process(raw_tx(1, client="CL-002", amount="15000.01", mcc="7995"), repo, tz=TZ, now=NOW)
    rows = repo.query("SELECT rule_code, action FROM dbo.txn_reason WHERE txn_id = %s ORDER BY rule_code",
                      (result.txn_id,))
    assert [r["rule_code"] for r in rows] == ["R03", "R06"]
    assert repo.find_txn("T-00001")[1].status == "DECLINED"


def test_same_id_with_other_data_is_rejected_by_stored_values(repo):
    """Данные принятой операции читаются из базы (CHAR-поля, время UTC) и сравниваются с повтором."""
    first = service.process(raw_tx(1, client="CL-002", amount="100.00"), repo, tz=TZ, now=NOW)
    same = service.process(raw_tx(1, client="CL-002", amount="100.00", ts=NOW.astimezone(TZ)), repo, tz=TZ, now=NOW)
    other = service.process(raw_tx(1, client="CL-002", amount="900.00"), repo, tz=TZ, now=NOW)
    assert same.duplicate_request and same.txn_id == first.txn_id
    assert other.conflict and "сумма: принято 100.00, пришло 900.00" in other.errors[0]
    assert repo.query("SELECT COUNT(*) AS n FROM dbo.txn")[0]["n"] == 1


def test_daily_limit_across_several_operations(repo):
    statuses = [service.process(raw_tx(i, client="CL-002", amount=a, merchant=f"М{i}",
                                       ts=NOW - timedelta(minutes=30 - 5 * i)), repo, tz=TZ, now=NOW).decision.status
                for i, a in enumerate(["15000.00", "15000.00", "10000.00", "0.01"])]
    assert statuses == ["APPROVED", "APPROVED", "APPROVED", "DECLINED"]


def test_invalid_input_is_saved_with_reason(repo):
    service.process(raw_tx(1, amount="-1"), repo, tz=TZ, now=NOW)
    rows = repo.query("SELECT source, reason FROM dbo.rejected_input")
    assert rows == [{"source": "api", "reason": "сумма должна быть больше нуля"}]


def test_check_constraint_protects_amount(repo):
    import pymssql

    with pytest.raises(pymssql.IntegrityError):
        repo.conn.cursor().execute(
            "INSERT INTO dbo.txn (external_id, client_id, amount, currency, merchant, mcc, country, ts_utc, status) "
            "SELECT 'BAD', id, -1, 'RUB', 'x', '0000', 'RU', SYSUTCDATETIME(), 'APPROVED' FROM dbo.client "
            "WHERE code = 'CL-001'")


def test_parallel_requests_with_row_lock():
    """10 соединений одновременно списывают по 5 000 при дневном лимите 40 000 у CL-002.
    Блокировка строки клиента (UPDLOCK) выстраивает их в очередь: одобрено ровно 8."""
    cleanup = db.connect(SETTINGS)
    for sql in ("DELETE FROM dbo.txn_reason", "DELETE FROM dbo.txn", "UPDATE dbo.[rule] SET enabled = 0 "
                "WHERE code = 'R08'"):
        cleanup.cursor().execute(sql)
    barrier = threading.Barrier(10)
    statuses = []

    def worker(i):
        conn = db.connect(SETTINGS)
        r = MssqlRepository(conn)
        barrier.wait()
        statuses.append(service.process(raw_tx(100 + i, client="CL-002", amount="5000.00", merchant=f"М{i}",
                                               ts=NOW - timedelta(seconds=i)), r, tz=TZ, now=NOW).decision.status)
        conn.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    cleanup.cursor().execute("UPDATE dbo.[rule] SET enabled = 1")
    total = MssqlRepository(cleanup).spent("CL-002", NOW - timedelta(days=1), NOW + timedelta(days=1))
    cleanup.close()
    assert statuses.count(APPROVED) == 8
    assert total == Decimal("40000.00")


def test_same_id_from_two_clients_at_once(repo):
    """CL-001 и CL-002 одновременно присылают операцию с одним номером. Блокировки строк у клиентов разные,
    поэтому оба запроса проверяют номер до того, как кто-то его записал (барьер). Записывает операцию
    только один; второй получает нарушение уникального ключа uq_txn_external и отвечает отказом (conflict),
    а не ошибкой сервера."""
    barrier = threading.Barrier(2)
    results = {}

    class Racing(MssqlRepository):
        checked = False

        def find_txn(self, external_id):
            found = super().find_txn(external_id)
            if not self.checked:
                self.checked = True
                barrier.wait(timeout=30)
            return found

    def worker(code):
        conn = db.connect(SETTINGS)
        try:
            results[code] = service.process(raw_tx(500, client=code, amount="700.00"), Racing(conn), tz=TZ, now=NOW)
        finally:
            conn.close()

    threads = [threading.Thread(target=worker, args=(code,)) for code in ("CL-001", "CL-002")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    accepted = [r for r in results.values() if not r.errors]
    refused = [r for r in results.values() if r.errors]
    assert len(accepted) == 1 and len(refused) == 1
    assert refused[0].conflict and refused[0].txn_id == accepted[0].txn_id
    assert "операция T-00500 уже принята с другими данными (клиент: принято" in refused[0].errors[0]
    assert repo.query("SELECT COUNT(*) AS n FROM dbo.txn WHERE external_id = 'T-00500'")[0]["n"] == 1
    assert repo.query("SELECT reason FROM dbo.rejected_input")[0]["reason"] == refused[0].errors[0]


def test_unique_key_error_number_is_recognised(repo):
    """pymssql отдаёт номер ошибки SQL Server первым аргументом - на нём держится is_duplicate_key."""
    import pymssql

    from app.repository import is_duplicate_key

    service.process(raw_tx(1), repo, tz=TZ, now=NOW)
    with pytest.raises(pymssql.IntegrityError) as info:
        repo.conn.cursor().execute(
            "INSERT INTO dbo.txn (external_id, client_id, amount, currency, merchant, mcc, country, ts_utc, status) "
            "SELECT 'T-00001', id, 1, 'RUB', 'x', '0000', 'RU', SYSUTCDATETIME(), 'APPROVED' FROM dbo.client "
            "WHERE code = 'CL-002'")
    assert info.value.args[0] == 2627 and is_duplicate_key(info.value)


def test_import_from_1c_file_twice_gives_no_duplicates(repo):
    rows = exchange.read_clients(SAMPLE.read_text(encoding="utf-8-sig"))
    service.import_clients(rows, repo)
    added, updated, rejected = service.import_clients(rows, repo)
    assert added == 0 and updated == 6 and len(rejected) == 2
    names = repo.query("SELECT name FROM dbo.client WHERE code = 'CL-004'")
    assert names == [{"name": "ООО «Куршская коса»"}]
    assert len(repo.query("SELECT code FROM dbo.client")) == len({r["code"] for r in repo.query(
        "SELECT code FROM dbo.client")})


def test_summary_for_1c_includes_clients_without_operations(repo):
    service.process(raw_tx(1, client="CL-001", amount="700.00"), repo, tz=TZ, now=NOW)
    rows = {r["Код"]: r for r in reports.summary_for_1c(repo, NOW.astimezone(TZ).date())}
    assert rows["CL-001"]["Операций"] == 1 and rows["CL-001"]["СуммаОдобренных"] == Decimal("700.00")
    assert rows["CL-003"]["Операций"] == 0 and rows["CL-003"]["ОстатокДневногоЛимита"] == Decimal("300000.00")


def test_web_pages_render(repo):
    from fastapi.testclient import TestClient

    from app.api import create_app

    service.process(raw_tx(1, amount="1200.00"), repo, tz=TZ, now=NOW)
    service.process(raw_tx(2, amount="abc"), repo, tz=TZ, now=NOW)
    app = create_app(lambda: MssqlRepository(db.connect(SETTINGS)), now=lambda: NOW)
    c = TestClient(app)
    for path in ("/", "/transactions", "/transactions?status=APPROVED", "/clients", "/rules", "/check", "/rejected"):
        assert c.get(path).status_code == 200, path
    page = c.post("/check", data=raw_tx(3, amount="60000.00")).text
    assert "Отклонена" in page and "R03" in page


def test_web_rule_toggle_needs_admin_key(repo):
    from fastapi.testclient import TestClient

    from app.api import create_app

    def enabled():
        return {r.code: r.enabled for r in repo.rules()}["R06"]

    c = TestClient(create_app(lambda: MssqlRepository(db.connect(SETTINGS)), now=lambda: NOW, admin_key="k-123"))
    page = c.get("/rules")
    assert page.status_code == 200 and 'name="admin_key"' in page.text
    refused = c.post("/rules/R06/toggle", data={"admin_key": "wrong"}, follow_redirects=False)
    assert refused.status_code == 401 and "Правило не изменено: нужен ключ администратора" in refused.text
    assert enabled()
    done = c.post("/rules/R06/toggle", data={"admin_key": "k-123"}, follow_redirects=False)
    assert (done.status_code, done.headers["location"]) == (303, "/rules")
    assert not enabled()
