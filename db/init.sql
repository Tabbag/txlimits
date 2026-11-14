-- Схема и начальные данные сервиса контроля лимитов.
-- Скрипт идемпотентный: повторный запуск ничего не ломает и не создаёт дублей.
-- Пакеты разделены строкой GO (её понимают sqlcmd, SSMS и app/db.py).

IF DB_ID(N'limits') IS NULL CREATE DATABASE limits COLLATE Cyrillic_General_CI_AS;
GO
USE limits;
GO

-- Клиенты и их лимиты. Справочник ведётся в 1С и загружается командой import1c.
IF OBJECT_ID(N'dbo.client', N'U') IS NULL
CREATE TABLE dbo.client (
    id            INT IDENTITY(1,1) PRIMARY KEY,
    code          NVARCHAR(32)  NOT NULL CONSTRAINT uq_client_code UNIQUE,
    name          NVARCHAR(200) NOT NULL,
    per_tx_limit  DECIMAL(15,2) NOT NULL CONSTRAINT ck_client_per_tx CHECK (per_tx_limit > 0),
    daily_limit   DECIMAL(15,2) NOT NULL CONSTRAINT ck_client_daily CHECK (daily_limit > 0),
    monthly_limit DECIMAL(15,2) NOT NULL CONSTRAINT ck_client_monthly CHECK (monthly_limit > 0),
    blocked       BIT           NOT NULL CONSTRAINT df_client_blocked DEFAULT 0,
    updated_at    DATETIME2(0)  NOT NULL CONSTRAINT df_client_updated DEFAULT SYSUTCDATETIME(),
    CONSTRAINT ck_client_order CHECK (per_tx_limit <= daily_limit AND daily_limit <= monthly_limit)
);
GO

-- Правила движка: вид, параметры (JSON), действие, приоритет. Меняются без изменения кода.
IF OBJECT_ID(N'dbo.rule', N'U') IS NULL
CREATE TABLE dbo.[rule] (
    code     NVARCHAR(10)  NOT NULL PRIMARY KEY,
    kind     NVARCHAR(30)  NOT NULL,
    title    NVARCHAR(200) NOT NULL,
    action   NVARCHAR(10)  NOT NULL CONSTRAINT ck_rule_action CHECK (action IN (N'DECLINE', N'REVIEW')),
    params   NVARCHAR(MAX) NOT NULL CONSTRAINT df_rule_params DEFAULT N'{}' CONSTRAINT ck_rule_params CHECK (ISJSON(params) = 1),
    priority INT           NOT NULL CONSTRAINT df_rule_priority DEFAULT 100,
    enabled  BIT           NOT NULL CONSTRAINT df_rule_enabled DEFAULT 1
);
GO

-- Операции и решения по ним. Время хранится в UTC.
IF OBJECT_ID(N'dbo.txn', N'U') IS NULL
CREATE TABLE dbo.txn (
    id          BIGINT IDENTITY(1,1) PRIMARY KEY,
    external_id NVARCHAR(64)  NOT NULL CONSTRAINT uq_txn_external UNIQUE,
    client_id   INT           NOT NULL CONSTRAINT fk_txn_client REFERENCES dbo.client(id),
    amount      DECIMAL(15,2) NOT NULL CONSTRAINT ck_txn_amount CHECK (amount > 0),
    currency    CHAR(3)       NOT NULL,
    merchant    NVARCHAR(100) NOT NULL,
    mcc         CHAR(4)       NOT NULL,
    country     CHAR(2)       NOT NULL,
    ts_utc      DATETIME2(0)  NOT NULL,
    status      NVARCHAR(10)  NOT NULL CONSTRAINT ck_txn_status CHECK (status IN (N'APPROVED', N'DECLINED', N'REVIEW')),
    created_at  DATETIME2(0)  NOT NULL CONSTRAINT df_txn_created DEFAULT SYSUTCDATETIME()
);
GO
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = N'ix_txn_client_ts')
    CREATE INDEX ix_txn_client_ts ON dbo.txn (client_id, ts_utc) INCLUDE (amount, status);
GO

-- Причины решения: какие правила сработали.
IF OBJECT_ID(N'dbo.txn_reason', N'U') IS NULL
CREATE TABLE dbo.txn_reason (
    txn_id    BIGINT        NOT NULL CONSTRAINT fk_reason_txn REFERENCES dbo.txn(id) ON DELETE CASCADE,
    rule_code NVARCHAR(10)  NOT NULL CONSTRAINT fk_reason_rule REFERENCES dbo.[rule](code),
    action    NVARCHAR(10)  NOT NULL,
    message   NVARCHAR(300) NOT NULL,
    CONSTRAINT pk_txn_reason PRIMARY KEY (txn_id, rule_code)
);
GO

-- Данные, не прошедшие проверку формата (до движка правил): исходный текст и причина.
IF OBJECT_ID(N'dbo.rejected_input', N'U') IS NULL
CREATE TABLE dbo.rejected_input (
    id          INT IDENTITY(1,1) PRIMARY KEY,
    received_at DATETIME2(0)   NOT NULL CONSTRAINT df_rejected_received DEFAULT SYSUTCDATETIME(),
    source      NVARCHAR(20)   NOT NULL CONSTRAINT ck_rejected_source CHECK (source IN (N'api', N'simulate', N'import1c')),
    raw         NVARCHAR(4000) NOT NULL,
    reason      NVARCHAR(500)  NOT NULL
);
GO

-- Начальные правила. MERGE обновляет описание существующих и не трогает включённость.
MERGE dbo.[rule] AS t
USING (VALUES
    (N'R01', N'client_blocked', N'Клиент заблокирован',                N'DECLINE', N'{}', 10),
    (N'R02', N'currency',       N'Только рубли',                       N'DECLINE', N'{"allowed": ["RUB"]}', 20),
    (N'R03', N'per_tx_limit',   N'Лимит на одну операцию',             N'DECLINE', N'{}', 30),
    (N'R04', N'daily_limit',    N'Дневной лимит',                      N'DECLINE', N'{}', 40),
    (N'R05', N'monthly_limit',  N'Месячный лимит',                     N'DECLINE', N'{}', 50),
    (N'R06', N'mcc_blocklist',  N'Запрещённые категории получателей',  N'DECLINE', N'{"mcc": ["7995", "6051", "4829"]}', 60),
    (N'R07', N'duplicate',      N'Повтор операции за 2 минуты',        N'DECLINE', N'{"window_sec": 120}', 70),
    (N'R08', N'velocity',       N'Не больше 3 операций в минуту',      N'DECLINE', N'{"window_sec": 60, "max_count": 3}', 80),
    (N'R09', N'night_amount',   N'Крупная сумма ночью',                N'REVIEW',  N'{"from_hour": 0, "to_hour": 6, "min_amount": "30000.00"}', 90),
    (N'R10', N'country_list',   N'Операция в стране повышенного риска', N'REVIEW', N'{"countries": ["KP", "IR", "SY"]}', 100)
) AS s (code, kind, title, action, params, priority)
ON t.code = s.code
WHEN MATCHED THEN UPDATE SET kind = s.kind, title = s.title, action = s.action, params = s.params, priority = s.priority
WHEN NOT MATCHED THEN INSERT (code, kind, title, action, params, priority) VALUES (s.code, s.kind, s.title, s.action, s.params, s.priority);
GO

-- Демонстрационные клиенты (основной справочник приходит из 1С).
MERGE dbo.client AS t
USING (VALUES
    (N'CL-001', N'ООО «Балтийский берег»', 50000.00, 150000.00, 1500000.00, 0),
    (N'CL-002', N'ИП Смирнова А.В.',        15000.00,  40000.00,  400000.00, 0),
    (N'CL-003', N'ООО «Янтарь-Логистик»',  100000.00, 300000.00, 3000000.00, 0)
) AS s (code, name, per_tx_limit, daily_limit, monthly_limit, blocked)
ON t.code = s.code
WHEN NOT MATCHED THEN INSERT (code, name, per_tx_limit, daily_limit, monthly_limit, blocked)
    VALUES (s.code, s.name, s.per_tx_limit, s.daily_limit, s.monthly_limit, s.blocked);
GO

-- Сводка за сутки по клиентам: используется в отчёте и в выгрузке для 1С.
CREATE OR ALTER VIEW dbo.v_client_day AS
SELECT c.code, c.name, CAST(DATEADD(HOUR, 2, t.ts_utc) AS DATE) AS local_day,
       COUNT(*) AS total,
       SUM(CASE WHEN t.status = N'APPROVED' THEN 1 ELSE 0 END) AS approved,
       SUM(CASE WHEN t.status = N'DECLINED' THEN 1 ELSE 0 END) AS declined,
       SUM(CASE WHEN t.status = N'REVIEW'   THEN 1 ELSE 0 END) AS review,
       SUM(CASE WHEN t.status = N'APPROVED' THEN t.amount ELSE 0 END) AS approved_amount
FROM dbo.txn t JOIN dbo.client c ON c.id = t.client_id
GROUP BY c.code, c.name, CAST(DATEADD(HOUR, 2, t.ts_utc) AS DATE);
GO
