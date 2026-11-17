"""Формат обмена с 1С: CSV, разделитель «;», UTF-8 (BOM допустим), первая строка - заголовки, ключ - Код.

Разбор и формирование файлов - чистые функции над текстом; чтение и запись файлов делает main.py.
"""
import csv
import io

CLIENT_COLUMNS = ("Код", "Наименование", "ЛимитОперации", "ДневнойЛимит", "МесячныйЛимит", "Заблокирован")
SUMMARY_COLUMNS = ("Код", "Наименование", "Дата", "Операций", "Одобрено", "Отклонено", "НаПроверке",
                   "СуммаОдобренных", "ОстатокДневногоЛимита")


def read_clients(text):
    """Возвращает список (номер строки, словарь). Пустые строки пропускаются."""
    text = text.lstrip("﻿")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    missing = [c for c in CLIENT_COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError("в файле нет колонок: " + ", ".join(missing))
    rows = []
    for line_no, row in enumerate(reader, start=2):
        if not any((v or "").strip() for k, v in row.items() if k):
            continue
        rows.append((line_no, {k: (row.get(k) or "") for k in CLIENT_COLUMNS}))
    return rows


def amount_text(x):
    """Сумма для 1С: точка как разделитель, два знака (1С читает Число("1500.50"))."""
    return f"{x:.2f}"


def write_summary(rows):
    """rows - словари с ключами SUMMARY_COLUMNS. Возвращает текст CSV с BOM для 1С и Excel."""
    out = io.StringIO()
    w = csv.writer(out, delimiter=";", lineterminator="\r\n")
    w.writerow(SUMMARY_COLUMNS)
    for r in rows:
        w.writerow([r["Код"], r["Наименование"], r["Дата"], r["Операций"], r["Одобрено"], r["Отклонено"],
                    r["НаПроверке"], amount_text(r["СуммаОдобренных"]), amount_text(r["ОстатокДневногоЛимита"])])
    return "﻿" + out.getvalue()
