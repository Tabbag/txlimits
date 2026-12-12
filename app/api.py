"""HTTP API и веб-панель оператора на FastAPI.

Хранилище создаётся фабрикой repo_factory на каждый запрос (своё соединение с базой) - в тестах
подставляется фабрика, которая возвращает InMemoryRepository.

Изменение правил (PATCH /api/rules/{код} и кнопки на странице «Правила») - только с ключом
администратора: заголовок X-Admin-Key в API, поле «Ключ администратора» в веб-панели. Ключ задаётся
переменной окружения ADMIN_KEY и в репозиторий не попадает; если он не задан, изменение закрыто (503).
"""
import secrets
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import __version__, reports, rules, service

HERE = Path(__file__).resolve().parent
STATUS_RU = {"APPROVED": "Одобрена", "DECLINED": "Отклонена", "REVIEW": "На проверке"}


class TransactionIn(BaseModel):
    external_id: str | None = None
    client_code: str | None = None
    amount: str | float | None = None
    currency: str | None = "RUB"
    merchant: str | None = None
    mcc: str | None = None
    country: str | None = "RU"
    ts: str | None = None


class RuleSwitch(BaseModel):
    enabled: bool


def decision_json(result):
    d = result.decision
    return {"transaction_id": result.txn_id, "status": d.status,
            "reasons": [{"rule": h.rule_code, "action": h.action, "message": h.message} for h in d.hits],
            "repeated_request": result.duplicate_request}


def money(x):
    return f"{Decimal(x):,.2f}".replace(",", " ").replace(".", ",")


def key_error(configured, given):
    """Причина отказа в изменении правил или None, если ключ верный: (код HTTP, сообщение)."""
    if not configured:
        return 503, "изменение правил закрыто: на сервере не задан ключ администратора (ADMIN_KEY)"
    if not secrets.compare_digest((given or "").encode(), configured.encode()):
        return 401, "нужен ключ администратора"
    return None


def create_app(repo_factory, tz_name="Europe/Kaliningrad", now=None, admin_key=""):
    tz = ZoneInfo(tz_name)
    clock = now or (lambda: datetime.now(timezone.utc))
    app = FastAPI(title="Контроль лимитов по операциям", version=__version__)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["money"] = money
    templates.env.filters["status_ru"] = lambda s: STATUS_RU.get(s, s)
    templates.env.filters["local"] = lambda ts: (
        ts.replace(tzinfo=timezone.utc).astimezone(tz).strftime("%d.%m %H:%M:%S"))

    @contextmanager
    def repo():
        r = repo_factory()
        try:
            yield r
        finally:
            close = getattr(getattr(r, "conn", None), "close", None)
            if close:
                close()

    # ---------- API ----------

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return RedirectResponse("/static/favicon.svg")

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": __version__}

    @app.post("/api/transactions", status_code=201)
    def create_transaction(body: TransactionIn):
        with repo() as r:
            result = service.process(body.model_dump(), r, tz=tz, now=clock())
        if result.errors:
            raise HTTPException(status_code=409 if result.conflict else 422, detail=list(result.errors))
        return JSONResponse(decision_json(result), status_code=200 if result.duplicate_request else 201)

    @app.get("/api/clients/{code}/limits")
    def client_limits(code: str):
        now = clock()
        with repo() as r, r.locked(code.upper()) as client:
            if client is None:
                raise HTTPException(status_code=404, detail="клиент не найден")
            day_start, day_end, _ = rules.day_bounds(now, tz)
            spent_day = r.spent(client.code, day_start, day_end)
            spent_month = r.spent(client.code, *rules.month_bounds(now, tz))
        return {"client": client.code, "name": client.name, "blocked": client.blocked,
                "per_tx_limit": str(client.per_tx_limit),
                "daily_limit": str(client.daily_limit), "spent_today": str(spent_day),
                "available_today": str(max(client.daily_limit - spent_day, Decimal("0"))),
                "monthly_limit": str(client.monthly_limit), "spent_month": str(spent_month)}

    @app.get("/api/rules")
    def list_rules():
        with repo() as r:
            return [{"code": x.code, "kind": x.kind, "title": x.title, "action": x.action, "params": x.params,
                     "priority": x.priority, "enabled": x.enabled}
                    for x in sorted(r.rules(), key=lambda x: (x.priority, x.code))]

    @app.patch("/api/rules/{code}")
    def switch_rule(code: str, body: RuleSwitch, x_admin_key: str | None = Header(None)):
        error = key_error(admin_key, x_admin_key)
        if error:
            raise HTTPException(status_code=error[0], detail=error[1])
        with repo() as r:
            if not r.set_rule_enabled(code, body.enabled):
                raise HTTPException(status_code=404, detail="правило не найдено")
        return {"code": code, "enabled": body.enabled}

    # ---------- веб-панель оператора ----------

    def page(request, name, **ctx):
        return templates.TemplateResponse(request, name, {"active": name.split(".")[0], **ctx})

    @app.get("/")
    def dashboard(request: Request):
        now = clock()
        with repo() as r:
            totals = {row["status"]: row for row in reports.totals(r)}
            reasons = reports.decline_reasons(r, now - timedelta(days=7))
            hours = reports.hourly(r, 24, now)
            clients = reports.clients_day(r, now.astimezone(tz).date())
        return page(request, "index.html", totals=totals, reasons=reasons, hours=hours, clients=clients,
                    max_hour=max([h["approved"] + h["declined"] + h["review"] for h in hours] or [1]))

    @app.get("/transactions")
    def transactions(request: Request, status: str | None = None, client: str | None = None):
        with repo() as r:
            rows = reports.transactions(r, status or None, (client or "").upper() or None)
            codes = [c["code"] for c in reports.clients_day(r, clock().astimezone(tz).date())]
        return page(request, "transactions.html", rows=rows, status=status or "", client=client or "", codes=codes)

    @app.get("/clients")
    def clients(request: Request):
        with repo() as r:
            rows = reports.clients_day(r, clock().astimezone(tz).date())
        return page(request, "clients.html", rows=rows)

    def rules_view(request, error=None, status_code=200):
        with repo() as r:
            items = sorted(r.rules(), key=lambda x: (x.priority, x.code))
            reasons = {x["code"]: x["hits"] for x in reports.decline_reasons(r, clock() - timedelta(days=7))}
        response = page(request, "rules.html", items=items, hits=reasons, error=error)
        response.status_code = status_code
        return response

    @app.get("/rules")
    def rules_page(request: Request):
        return rules_view(request)

    @app.post("/rules/{code}/toggle")
    def toggle_rule(request: Request, code: str, admin_key_field: str = Form("", alias="admin_key")):
        error = key_error(admin_key, admin_key_field)
        if error:
            return rules_view(request, error=error[1], status_code=error[0])
        with repo() as r:
            current = {x.code: x.enabled for x in r.rules()}
            if code not in current:
                raise HTTPException(status_code=404, detail="правило не найдено")
            r.set_rule_enabled(code, not current[code])
        return RedirectResponse("/rules", status_code=303)

    @app.get("/check")
    def check_form(request: Request):
        with repo() as r:
            codes = [c["code"] for c in reports.clients_day(r, clock().astimezone(tz).date())]
        local_now = clock().astimezone(tz).replace(microsecond=0)
        return page(request, "check.html", codes=codes, result=None,
                    form={"external_id": f"WEB-{local_now:%Y%m%d%H%M%S}", "client_code": codes[0] if codes else "",
                          "amount": "1500.00", "currency": "RUB", "merchant": "Пятёрочка", "mcc": "5411",
                          "country": "RU", "ts": local_now.isoformat()})

    @app.post("/check")
    def check_submit(request: Request, external_id: str = Form(""), client_code: str = Form(""),
                     amount: str = Form(""), currency: str = Form(""), merchant: str = Form(""),
                     mcc: str = Form(""), country: str = Form(""), ts: str = Form("")):
        form = {"external_id": external_id, "client_code": client_code, "amount": amount, "currency": currency,
                "merchant": merchant, "mcc": mcc, "country": country, "ts": ts}
        with repo() as r:
            result = service.process(form, r, tz=tz, now=clock())
            codes = [c["code"] for c in reports.clients_day(r, clock().astimezone(tz).date())]
        return page(request, "check.html", codes=codes, result=result, form=form)

    @app.get("/rejected")
    def rejected_page(request: Request):
        with repo() as r:
            rows = reports.rejected(r)
        return page(request, "rejected.html", rows=rows)

    return app
