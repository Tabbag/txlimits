"""MssqlRepository без базы: соединение подменено, проверяется только реакция на ошибки драйвера."""
import pymssql
import pytest

from app import service
from app.domain import APPROVED, Decision
from app.repository import DuplicateExternalId, MssqlRepository
from tests.conftest import NOW, raw_tx

TX = service.validate.check_transaction(raw_tx(1), now=NOW)[0]


class FailingConnection:
    """Курсор, у которого INSERT в dbo.txn падает с заданным исключением драйвера."""

    def __init__(self, error):
        self.error = error

    def cursor(self):
        return self

    def execute(self, sql, params=()):
        if sql.startswith("INSERT INTO dbo.txn "):
            raise self.error


def test_unique_key_violation_becomes_duplicate_external_id():
    error = pymssql.IntegrityError(2627, b"Violation of UNIQUE KEY constraint 'uq_txn_external'. "
                                         b"Cannot insert duplicate key in object 'dbo.txn'.")
    with pytest.raises(DuplicateExternalId) as info:
        MssqlRepository(FailingConnection(error)).save_txn(TX, Decision(APPROVED))
    assert info.value.args == ("T-00001",) and info.value.__cause__ is error


def test_other_integrity_errors_are_not_hidden():
    error = pymssql.IntegrityError(547, b"The INSERT statement conflicted with the CHECK constraint 'ck_txn_amount'.")
    with pytest.raises(pymssql.IntegrityError):
        MssqlRepository(FailingConnection(error)).save_txn(TX, Decision(APPROVED))
