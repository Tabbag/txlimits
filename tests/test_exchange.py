"""Формат обмена с 1С и генератор данных."""
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from app import exchange, simulate, validate
from tests.conftest import NOW

SAMPLE = Path(__file__).resolve().parent.parent / "exchange" / "spravochnik_klientov.csv"


def test_read_clients_with_bom_and_empty_lines():
    text = "﻿Код;Наименование;ЛимитОперации;ДневнойЛимит;МесячныйЛимит;Заблокирован\r\n" \
           "CL-001;ООО «Берег»;1000.00;5000.00;50000.00;Нет\r\n;;;;;\r\n"
    rows = exchange.read_clients(text)
    assert rows == [(2, {"Код": "CL-001", "Наименование": "ООО «Берег»", "ЛимитОперации": "1000.00",
                         "ДневнойЛимит": "5000.00", "МесячныйЛимит": "50000.00", "Заблокирован": "Нет"})]


def test_columns_are_read_by_name_not_position():
    text = "Заблокирован;Код;МесячныйЛимит;ДневнойЛимит;ЛимитОперации;Наименование\nДа;CL-7;9.00;8.00;7.00;Тест\n"
    _, row = exchange.read_clients(text)[0]
    client, errors = validate.check_client(row)
    assert errors == [] and client.blocked and client.per_tx_limit == Decimal("7.00")


def test_missing_column_is_reported():
    with pytest.raises(ValueError, match="МесячныйЛимит"):
        exchange.read_clients("Код;Наименование;ЛимитОперации;ДневнойЛимит;Заблокирован\n")


def test_sample_file_from_repository():
    rows = exchange.read_clients(SAMPLE.read_text(encoding="utf-8-sig"))
    results = [validate.check_client(r) for _, r in rows]
    good = [c for c, e in results if not e]
    bad = [e for c, e in results if e]
    assert len(good) == 6 and len(bad) == 2
    assert good[0].name == "ООО «Балтийский берег»"


def test_write_summary_for_1c():
    text = exchange.write_summary([{"Код": "CL-001", "Наименование": "ООО «Берег»", "Дата": "25.11.2026",
                                    "Операций": 3, "Одобрено": 2, "Отклонено": 1, "НаПроверке": 0,
                                    "СуммаОдобренных": Decimal("1500.5"), "ОстатокДневногоЛимита": Decimal("0")}])
    assert text.startswith("﻿Код;Наименование;Дата;Операций")
    assert text.splitlines()[1] == "CL-001;ООО «Берег»;25.11.2026;3;2;1;0;1500.50;0.00"


def test_generator_is_reproducible():
    a = simulate.generate(50, ["CL-001", "CL-002"], seed=7, now=NOW)
    b = simulate.generate(50, ["CL-001", "CL-002"], seed=7, now=NOW)
    assert a == b and len(a) == 50


def test_two_runs_with_one_seed_give_different_ids():
    """Повторный запуск simulate с тем же seed: номера новые, поэтому операции не конфликтуют с прошлым
    запуском, а суммы, клиенты и получатели те же - seed по-прежнему воспроизводит данные."""
    first = simulate.generate(50, ["CL-001", "CL-002"], seed=7, now=NOW)
    second = simulate.generate(50, ["CL-001", "CL-002"], seed=7, now=NOW + timedelta(minutes=5))
    assert not {x["external_id"] for x in first} & {x["external_id"] for x in second}
    assert first[0]["external_id"].startswith("SIM-7-20261125100000-")
    assert second[0]["external_id"].startswith("SIM-7-20261125100500-")

    def same_part(items):
        return sorted((x["client_code"], x["amount"], x["merchant"]) for x in items)

    assert same_part(first) == same_part(second)


def test_ids_are_unique_within_a_run():
    items = simulate.generate(300, ["CL-001", "CL-002", "CL-003"], seed=42, now=NOW)
    assert len({x["external_id"] for x in items}) == len(items)


def test_generator_mixes_good_and_bad_data():
    items = simulate.generate(300, ["CL-001", "CL-002", "CL-003"], seed=42, now=NOW)
    errors = [validate.check_transaction(x, now=NOW)[1] for x in items]
    bad = [e for e in errors if e]
    assert 0 < len(bad) < len(items) // 4
    assert any(x["mcc"] == "7995" for x in items)
    assert any(x["currency"] == "USD" for x in items)
