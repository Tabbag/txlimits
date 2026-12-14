"""HTTP API на хранилище в памяти - без базы и без сети."""
from html.parser import HTMLParser

from fastapi.testclient import TestClient

from app import reports
from app.api import create_app
from tests.conftest import NOW, raw_tx
from tests.test_service import LateRepository


ADMIN_KEY = "test-admin-key"
ADMIN = {"X-Admin-Key": ADMIN_KEY}


def client_for(repo, admin_key=ADMIN_KEY):
    return TestClient(create_app(lambda: repo, now=lambda: NOW, admin_key=admin_key))


def test_health(repo):
    assert client_for(repo).get("/api/health").json() == {"status": "ok", "version": "1.1.0"}


def test_approved(repo):
    r = client_for(repo).post("/api/transactions", json=raw_tx(1, amount="1500.00"))
    assert r.status_code == 201
    assert r.json() == {"transaction_id": 1, "status": "APPROVED", "reasons": [], "repeated_request": False}


def test_declined_with_reasons(repo):
    r = client_for(repo).post("/api/transactions", json=raw_tx(1, amount="50000.01", mcc="7995"))
    assert r.status_code == 201
    body = r.json()
    assert body["status"] == "DECLINED"
    assert [x["rule"] for x in body["reasons"]] == ["R03", "R06"]


def test_invalid_data_is_422(repo):
    r = client_for(repo).post("/api/transactions", json=raw_tx(1, amount="abc", currency="рубли"))
    assert r.status_code == 422
    assert r.json()["detail"] == ["сумма «abc» не является числом", "валюта: три латинские буквы (RUB)"]


def test_repeated_request_is_200_with_same_id(repo):
    c = client_for(repo)
    first = c.post("/api/transactions", json=raw_tx(5))
    again = c.post("/api/transactions", json=raw_tx(5))
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["transaction_id"] == first.json()["transaction_id"] and again.json()["repeated_request"]


def test_same_id_with_other_data_is_409(repo):
    c = client_for(repo)
    c.post("/api/transactions", json=raw_tx(6, amount="100.00"))
    r = c.post("/api/transactions", json=raw_tx(6, amount="900.00"))
    assert r.status_code == 409
    assert r.json()["detail"] == ["операция T-00006 уже принята с другими данными (сумма: принято 100.00, "
                                  "пришло 900.00)"]


def test_same_id_from_two_clients_at_once_is_409_not_500():
    """Второй клиент проверил номер раньше, чем первый записал операцию; при записи номер уже занят.
    Ответ - понятный отказ 409, а не ошибка сервера 500."""
    repo = LateRepository(raw_tx(7))
    r = TestClient(create_app(lambda: repo, now=lambda: NOW), raise_server_exceptions=False).post(
        "/api/transactions", json=raw_tx(7, client="CL-002"))
    assert r.status_code == 409
    assert "операция T-00007 уже принята с другими данными (клиент: принято CL-001, пришло CL-002)" in \
        r.json()["detail"][0]


def test_limits_endpoint(repo):
    c = client_for(repo)
    c.post("/api/transactions", json=raw_tx(1, client="CL-002", amount="15000.00"))
    body = c.get("/api/clients/cl-002/limits").json()
    assert body["daily_limit"] == "40000.00" and body["spent_today"] == "15000.00"
    assert body["available_today"] == "25000.00"
    assert c.get("/api/clients/CL-404/limits").status_code == 404


def test_switch_rule_off_changes_decision(repo):
    c = client_for(repo)
    r = c.patch("/api/rules/R06", json={"enabled": False}, headers=ADMIN)
    assert r.json() == {"code": "R06", "enabled": False}
    r = c.post("/api/transactions", json=raw_tx(1, mcc="7995"))
    assert r.json()["status"] == "APPROVED"
    assert c.patch("/api/rules/R99", json={"enabled": False}, headers=ADMIN).status_code == 404


def enabled(repo, code):
    return {r.code: r.enabled for r in repo.rules()}[code]


def test_switch_rule_without_key_is_refused(repo):
    c = client_for(repo)
    assert c.patch("/api/rules/R06", json={"enabled": False}).status_code == 401
    r = c.patch("/api/rules/R06", json={"enabled": False}, headers={"X-Admin-Key": "wrong"})
    assert (r.status_code, r.json()["detail"]) == (401, "нужен ключ администратора")
    assert enabled(repo, "R06")


def test_switch_rule_is_closed_when_key_is_not_configured(repo):
    r = client_for(repo, admin_key="").patch("/api/rules/R06", json={"enabled": False}, headers={"X-Admin-Key": ""})
    assert r.status_code == 503 and enabled(repo, "R06")


def test_rules_are_listed_by_priority(repo):
    codes = [x["code"] for x in client_for(repo).get("/api/rules").json()]
    assert codes == [f"R{i:02d}" for i in range(1, 11)]


class Buttons(HTMLParser):
    """Кнопки внутри формы страницы в порядке следования."""

    def __init__(self):
        super().__init__()
        self.in_form = False
        self.buttons = []

    def handle_starttag(self, tag, attrs):
        if tag == "form":
            self.in_form = True
        elif tag == "button" and self.in_form:
            self.buttons.append(dict(attrs))

    def handle_endtag(self, tag):
        if tag == "form":
            self.in_form = False


def test_enter_in_key_field_does_not_toggle_a_rule(repo, monkeypatch):
    """Enter в поле формы отправляет её первой кнопкой отправки (implicit submission). Первая кнопка формы
    на странице «Правила» - скрытая и отключённая, поэтому Enter не выключает R01 и вообще ничего не меняет."""
    monkeypatch.setattr(reports, "decline_reasons", lambda r, since: [])   # отчёт читает SQL, здесь базы нет
    parser = Buttons()
    parser.feed(client_for(repo).get("/rules").text)
    first, *toggles = parser.buttons
    assert first.get("type", "submit") == "submit"
    assert "disabled" in first and "hidden" in first and "formaction" not in first
    assert len(toggles) == 10 and all(b["formaction"].endswith("/toggle") for b in toggles)
