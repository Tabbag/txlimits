"""Хранилище. Сервис знает только интерфейс (Protocol), а не конкретную базу.

Главная операция - locked(client_code): всё, что сервис делает внутри неё (посчитать потраченное,
принять решение, записать операцию), выполняется под блокировкой клиента. Две одновременные
операции одного клиента выстраиваются в очередь, и лимит не превышается даже при гонке.
"""
import json
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol

from .domain import APPROVED, Client, Decision, Hit, PastTx, Rule, Transaction


def to_utc_naive(ts: datetime) -> datetime:
    """В базе время хранится в UTC без пояса (DATETIME2)."""
    return ts.astimezone(timezone.utc).replace(tzinfo=None)


def from_utc_naive(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc)


class DuplicateExternalId(Exception):
    """Операция с таким external_id уже записана. Так бывает, когда два клиента одновременно присылают
    операции с одним номером: блокировки у них разные, оба запроса не находят номер, а записать его
    успевает только один - второму база отвечает нарушением уникального ключа."""


def is_duplicate_key(exc):
    """Нарушение уникальности в SQL Server: 2627 - ограничение UNIQUE, 2601 - уникальный индекс.
    pymssql кладёт номер ошибки первым аргументом исключения."""
    return bool(exc.args) and exc.args[0] in (2601, 2627)


class Repository(Protocol):
    def rules(self) -> list: ...

    def find_txn(self, external_id: str):
        """(id, решение, принятая операция) или None."""

    def locked(self, client_code: str): ...

    def spent(self, client_code: str, start: datetime, end: datetime) -> Decimal: ...

    def recent(self, client_code: str, start: datetime, end: datetime) -> list: ...

    def save_txn(self, tx, decision) -> int:
        """id новой операции; DuplicateExternalId, если её номер уже записан."""

    def save_rejected(self, source: str, raw: str, reason: str) -> None: ...

    def upsert_client(self, client: Client) -> bool: ...


class InMemoryRepository:
    """Для тестов и для проверки логики без базы."""

    def __init__(self, clients=(), rules=()):
        self.clients = {c.code: c for c in clients}
        self._rules = list(rules)
        self.txns = []            # (id, tx, decision)
        self.rejected = []        # (source, raw, reason)
        self._locks = {}
        self._guard = threading.Lock()

    def rules(self):
        return list(self._rules)

    def find_txn(self, external_id):
        for txn_id, tx, decision in self.txns:
            if tx.external_id == external_id:
                return txn_id, decision, tx
        return None

    @contextmanager
    def locked(self, client_code):
        with self._guard:
            lock = self._locks.setdefault(client_code, threading.Lock())
        with lock:
            yield self.clients.get(client_code)

    def _approved(self, client_code, start, end):
        return [(tx, d) for _, tx, d in self.txns
                if tx.client_code == client_code and start <= tx.ts < end and d.status == APPROVED]

    def spent(self, client_code, start, end):
        return sum((tx.amount for tx, _ in self._approved(client_code, start, end)), Decimal("0"))

    def recent(self, client_code, start, end):
        return [PastTx(tx.ts, tx.amount, tx.merchant, d.status) for _, tx, d in self.txns
                if tx.client_code == client_code and start <= tx.ts <= end]

    def save_txn(self, tx, decision):
        with self._guard:
            if any(t.external_id == tx.external_id for _, t, _ in self.txns):
                raise DuplicateExternalId(tx.external_id)
            txn_id = len(self.txns) + 1
            self.txns.append((txn_id, tx, decision))
        return txn_id

    def save_rejected(self, source, raw, reason):
        self.rejected.append((source, raw, reason))

    def set_rule_enabled(self, code, enabled):
        for i, r in enumerate(self._rules):
            if r.code == code:
                self._rules[i] = Rule(r.code, r.kind, r.title, r.action, r.params, r.priority, enabled)
                return True
        return False

    def upsert_client(self, client):
        is_new = client.code not in self.clients
        self.clients[client.code] = client
        return is_new


class MssqlRepository:
    """SQL Server. Соединение приходит снаружи; значения - только через параметры %s."""

    def __init__(self, conn):
        self.conn = conn

    def _cur(self):
        return self.conn.cursor()

    def rules(self):
        cur = self._cur()
        cur.execute("SELECT code, kind, title, action, params, priority, enabled FROM dbo.[rule]")
        return [Rule(code, kind, title, action, json.loads(params or "{}"), priority, bool(enabled))
                for code, kind, title, action, params, priority, enabled in cur.fetchall()]

    def find_txn(self, external_id):
        cur = self._cur()
        cur.execute(
            "SELECT t.id, t.status, c.code, t.amount, t.currency, t.merchant, t.mcc, t.country, t.ts_utc "
            "FROM dbo.txn t JOIN dbo.client c ON c.id = t.client_id WHERE t.external_id = %s", (external_id,))
        row = cur.fetchone()
        if not row:
            return None
        txn_id, status, code, amount, currency, merchant, mcc, country, ts = row
        stored = Transaction(external_id, code, Decimal(amount), currency.strip(), merchant, mcc.strip(),
                             country.strip(), from_utc_naive(ts))
        cur.execute("SELECT rule_code, action, message FROM dbo.txn_reason WHERE txn_id = %s ORDER BY rule_code",
                    (txn_id,))
        return txn_id, Decision(status, tuple(Hit(*r) for r in cur.fetchall())), stored

    @contextmanager
    def locked(self, client_code):
        """Транзакция с блокировкой строки клиента: UPDLOCK держится до COMMIT/ROLLBACK."""
        self.conn.autocommit(False)
        try:
            cur = self._cur()
            cur.execute(
                "SELECT code, name, per_tx_limit, daily_limit, monthly_limit, blocked "
                "FROM dbo.client WITH (UPDLOCK, ROWLOCK, HOLDLOCK) WHERE code = %s", (client_code,))
            row = cur.fetchone()
            client = Client(row[0], row[1], row[2], row[3], row[4], bool(row[5])) if row else None
            yield client
            self.conn.commit()
        except BaseException:
            self.conn.rollback()
            raise
        finally:
            self.conn.autocommit(True)

    def spent(self, client_code, start, end):
        cur = self._cur()
        cur.execute(
            "SELECT COALESCE(SUM(t.amount), 0) FROM dbo.txn t JOIN dbo.client c ON c.id = t.client_id "
            "WHERE c.code = %s AND t.status = 'APPROVED' AND t.ts_utc >= %s AND t.ts_utc < %s",
            (client_code, to_utc_naive(start), to_utc_naive(end)))
        return Decimal(cur.fetchone()[0]).quantize(Decimal("0.01"))

    def recent(self, client_code, start, end):
        cur = self._cur()
        cur.execute(
            "SELECT t.ts_utc, t.amount, t.merchant, t.status FROM dbo.txn t JOIN dbo.client c ON c.id = t.client_id "
            "WHERE c.code = %s AND t.ts_utc >= %s AND t.ts_utc <= %s ORDER BY t.ts_utc",
            (client_code, to_utc_naive(start), to_utc_naive(end)))
        return [PastTx(from_utc_naive(ts), Decimal(a), m, s) for ts, a, m, s in cur.fetchall()]

    def save_txn(self, tx, decision):
        cur = self._cur()
        try:
            cur.execute(
                "INSERT INTO dbo.txn (external_id, client_id, amount, currency, merchant, mcc, country, ts_utc, "
                "status) OUTPUT INSERTED.id "
                "SELECT %s, id, %s, %s, %s, %s, %s, %s, %s FROM dbo.client WHERE code = %s",
                (tx.external_id, tx.amount, tx.currency, tx.merchant, tx.mcc, tx.country, to_utc_naive(tx.ts),
                 decision.status, tx.client_code))
        except Exception as e:      # pymssql.IntegrityError; драйвер здесь не импортируется, см. connect_mssql
            if is_duplicate_key(e):
                raise DuplicateExternalId(tx.external_id) from e
            raise
        txn_id = cur.fetchone()[0]
        for h in decision.hits:
            cur.execute("INSERT INTO dbo.txn_reason (txn_id, rule_code, action, message) VALUES (%s, %s, %s, %s)",
                        (txn_id, h.rule_code, h.action, h.message))
        return txn_id

    def save_rejected(self, source, raw, reason):
        cur = self._cur()
        cur.execute("INSERT INTO dbo.rejected_input (source, raw, reason) VALUES (%s, %s, %s)",
                    (source, raw[:4000], reason[:500]))

    def upsert_client(self, client):
        cur = self._cur()
        cur.execute(
            "UPDATE dbo.client SET name = %s, per_tx_limit = %s, daily_limit = %s, monthly_limit = %s, "
            "blocked = %s, updated_at = SYSUTCDATETIME() WHERE code = %s",
            (client.name, client.per_tx_limit, client.daily_limit, client.monthly_limit, client.blocked, client.code))
        if cur.rowcount:
            return False
        cur.execute(
            "INSERT INTO dbo.client (code, name, per_tx_limit, daily_limit, monthly_limit, blocked) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (client.code, client.name, client.per_tx_limit, client.daily_limit, client.monthly_limit, client.blocked))
        return True

    # ---------- чтение для отчётов и веб-интерфейса ----------

    def query(self, sql, params=()):
        cur = self.conn.cursor(as_dict=True)
        cur.execute(sql, params)
        return cur.fetchall()

    def set_rule_enabled(self, code, enabled):
        cur = self._cur()
        cur.execute("UPDATE dbo.[rule] SET enabled = %s WHERE code = %s", (enabled, code))
        return cur.rowcount == 1


def connect_mssql(settings, database=None):
    """Импорт драйвера внутри функции: код, которому база не нужна (тесты), его и не требует."""
    import pymssql

    return pymssql.connect(
        server=settings.db_host, port=settings.db_port, user=settings.db_user,
        password=settings.db_password, database=database or settings.db_name, autocommit=True,
    )
