"""Генератор операций для проверки сервиса. С одним и тем же seed и тем же моментом запуска (now) выдаёт
одни и те же операции.

Номер операции: SIM-<seed>-<метка запуска>-<порядковый номер>. Метка - момент запуска с точностью до
секунды. Время операций отсчитывается от момента запуска, поэтому без метки повторный запуск с тем же seed
давал бы те же номера с другим временем, и сервис отклонял бы каждую операцию как «номер уже занят другими
данными». С меткой каждый запуск даёт свои номера, а суммы, клиенты и получатели при том же seed те же.

Примерно каждая восьмая запись специально испорчена (пустая сумма, отрицательная сумма, три знака
после запятой, время из будущего, неизвестный клиент), а среди корректных есть повторы, серии
частых операций, крупные ночные суммы, запрещённые MCC и иностранная валюта - чтобы сработало
каждое правило и каждая ветка проверки.
"""
import random
from datetime import datetime, timedelta, timezone

MERCHANTS = [("Пятёрочка", "5411"), ("Яндекс Такси", "4121"), ("ВкусВилл", "5411"), ("Ozon", "5399"),
             ("АЗС Лукойл", "5541"), ("Аптека Ригла", "5912"), ("М.Видео", "5732"), ("Кафе Хинкальная", "5812")]
RISKY = [("Лига Ставок", "7995"), ("Обменник Крипто", "6051")]
BROKEN = ["empty_amount", "negative", "three_decimals", "future", "unknown_client", "bad_currency_code"]


def run_tag(now):
    return now.astimezone(timezone.utc).strftime("%Y%m%d%H%M%S")


def generate(count, clients, seed=42, now=None):
    rng = random.Random(seed)
    now = now or datetime.now(timezone.utc).replace(microsecond=0)
    prefix = f"SIM-{seed}-{run_tag(now)}"
    start = now - timedelta(hours=20)
    items = []
    i = 0
    while len(items) < count:
        i += 1
        client = rng.choice(clients)
        merchant, mcc = rng.choice(MERCHANTS)
        ts = start + timedelta(seconds=int(rng.random() * 19 * 3600))
        amount = f"{rng.randint(100, 4000)}.{rng.randint(0, 99):02d}"
        tx = {"external_id": f"{prefix}-{i:05d}", "client_code": client, "amount": amount, "currency": "RUB",
              "merchant": merchant, "mcc": mcc, "country": "RU", "ts": ts.isoformat()}
        roll = rng.random()
        if roll < 0.12:
            kind = rng.choice(BROKEN)
            if kind == "empty_amount":
                tx["amount"] = ""
            elif kind == "negative":
                tx["amount"] = "-500.00"
            elif kind == "three_decimals":
                tx["amount"] = "100.005"
            elif kind == "future":
                tx["ts"] = (now + timedelta(hours=2)).isoformat()
            elif kind == "unknown_client":
                tx["client_code"] = "CL-999"
            else:
                tx["currency"] = "RUBL"
        elif roll < 0.20:
            tx["merchant"], tx["mcc"] = rng.choice(RISKY)
        elif roll < 0.26:
            tx["currency"] = rng.choice(["USD", "EUR"])
        elif roll < 0.32:
            tx["amount"] = f"{rng.randint(30000, 60000)}.00"
            night = (now - timedelta(days=1)).replace(hour=rng.randint(22, 23), minute=rng.randint(0, 59))
            tx["ts"] = night.isoformat()                # 00:00-01:59 по Калининграду (UTC+2)
        elif roll < 0.35:
            tx["country"] = rng.choice(["IR", "KP"])
        elif roll < 0.40:                               # серия: 4 операции подряд с интервалом 10 с
            for k in range(3):
                items.append(dict(tx, external_id=f"{tx['external_id']}-{k}", merchant=f"{merchant} #{k + 1}",
                                  ts=(ts + timedelta(seconds=10 * k)).isoformat()))
            tx["ts"] = (ts + timedelta(seconds=30)).isoformat()
        elif roll < 0.46 and items:
            prev = dict(rng.choice([x for x in items if x.get("ts")]))
            prev["external_id"] = tx["external_id"]
            prev["ts"] = (datetime.fromisoformat(prev["ts"]) + timedelta(seconds=rng.randint(5, 50))).isoformat()
            tx = prev                                   # повтор или частая операция
        items.append(tx)
    return sorted(items[:count], key=lambda x: x["ts"] or "")
