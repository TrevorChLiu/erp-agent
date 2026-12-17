-- 模拟 ERP 库。字段含义见 spec.md 3.2。
-- 金额以分存为整数；日期为 YYYY-MM-DD，时间为 YYYY-MM-DDTHH:MM:SS（Asia/Shanghai，省略偏移）。

CREATE TABLE city (
    name TEXT PRIMARY KEY,
    tier TEXT NOT NULL
);

CREATE TABLE holiday (
    date TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('holiday', 'makeup_workday'))
);

CREATE TABLE employee (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL,
    grade      TEXT NOT NULL,
    department TEXT NOT NULL,
    city       TEXT NOT NULL REFERENCES city (name),
    manager_id TEXT REFERENCES employee (id),
    hired_on   TEXT NOT NULL
);

CREATE TABLE attendee (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    organization TEXT NOT NULL,
    is_official  INTEGER CHECK (is_official IN (0, 1)) -- 为空表示未知
);

CREATE TABLE trip_request (
    id            TEXT PRIMARY KEY,
    employee_id   TEXT NOT NULL REFERENCES employee (id),
    start_date    TEXT NOT NULL,
    end_date      TEXT NOT NULL,
    city          TEXT NOT NULL REFERENCES city (name),
    purpose       TEXT NOT NULL,
    approval_note TEXT,
    approved_at   TEXT
);

CREATE TABLE calendar_event (
    id          TEXT PRIMARY KEY,
    employee_id TEXT NOT NULL REFERENCES employee (id),
    date        TEXT NOT NULL,
    city        TEXT NOT NULL REFERENCES city (name),
    customer    TEXT, -- 为空表示内部会议
    title       TEXT NOT NULL
);

CREATE TABLE receipt (
    id             TEXT PRIMARY KEY,
    image_path     TEXT NOT NULL,
    extracted_json TEXT NOT NULL
);

CREATE TABLE card_transaction (
    id           TEXT PRIMARY KEY,
    employee_id  TEXT NOT NULL REFERENCES employee (id),
    date         TEXT NOT NULL,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    merchant     TEXT NOT NULL
);

CREATE TABLE expense_report (
    id           TEXT PRIMARY KEY,
    employee_id  TEXT NOT NULL REFERENCES employee (id),
    submitted_at TEXT NOT NULL,
    purpose      TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN
        ('submitted', 'manager_approved', 'auditing', 'passed', 'returned', 'escalated')),
    approver_id  TEXT NOT NULL REFERENCES employee (id)
);

CREATE TABLE expense_item (
    id                  TEXT PRIMARY KEY,
    report_id           TEXT NOT NULL REFERENCES expense_report (id),
    date                TEXT NOT NULL,
    category            TEXT NOT NULL CHECK (category IN
        ('meal', 'lodging', 'airfare', 'car_rental', 'ground_transport', 'entertainment', 'misc')),
    amount_cents        INTEGER NOT NULL CHECK (amount_cents > 0),
    currency            TEXT NOT NULL,
    quantity            INTEGER NOT NULL CHECK (quantity >= 1), -- 住宿为晚数，其他为 1
    payment_method      TEXT NOT NULL CHECK (payment_method IN ('corporate_card', 'personal', 'cash')),
    merchant            TEXT NOT NULL,
    city                TEXT NOT NULL REFERENCES city (name),
    description         TEXT NOT NULL,
    receipt_id          TEXT REFERENCES receipt (id),
    card_transaction_id TEXT REFERENCES card_transaction (id)
);

CREATE TABLE expense_item_attendee (
    item_id     TEXT NOT NULL REFERENCES expense_item (id),
    attendee_id TEXT NOT NULL REFERENCES attendee (id),
    PRIMARY KEY (item_id, attendee_id)
);

CREATE TABLE approval_record (
    id          TEXT PRIMARY KEY,
    report_id   TEXT NOT NULL REFERENCES expense_report (id),
    approver_id TEXT NOT NULL REFERENCES employee (id),
    action      TEXT NOT NULL CHECK (action IN ('approve', 'reject')),
    acted_at    TEXT NOT NULL
);

-- grade_band、city_tier、attendee_type 为空表示不限；同一条费用在同一口径下最多匹配一行
CREATE TABLE policy_rate (
    id            TEXT PRIMARY KEY,
    category      TEXT NOT NULL,
    grade_band    TEXT,
    city_tier     TEXT,
    attendee_type TEXT CHECK (attendee_type IN ('private', 'official')),
    basis         TEXT NOT NULL CHECK (basis IN ('single', 'daily', 'monthly')),
    limit_cents   INTEGER NOT NULL CHECK (limit_cents > 0),
    warn_pct      INTEGER NOT NULL,
    error_pct     INTEGER NOT NULL,
    policy_ref    TEXT NOT NULL
);

CREATE TABLE policy_param (
    key        TEXT PRIMARY KEY,
    value      INTEGER NOT NULL, -- 金额类参数单位为分
    policy_ref TEXT NOT NULL
);

CREATE TABLE audit_decision (
    id           TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL,
    report_id    TEXT NOT NULL REFERENCES expense_report (id),
    source       TEXT NOT NULL CHECK (source IN ('agent', 'human')),
    verdict      TEXT NOT NULL CHECK (verdict IN ('pass', 'return', 'escalate')),
    reason_code  TEXT,
    reason       TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    effective_at TEXT NOT NULL, -- 业务时间
    created_at   TEXT NOT NULL  -- 程序实际运行时间
);

CREATE INDEX idx_report_employee ON expense_report (employee_id, submitted_at);
CREATE INDEX idx_item_report ON expense_item (report_id);
CREATE INDEX idx_item_attendee ON expense_item_attendee (attendee_id);
CREATE INDEX idx_approval_approver ON approval_record (approver_id, acted_at);
CREATE INDEX idx_trip_employee ON trip_request (employee_id);
CREATE INDEX idx_event_employee ON calendar_event (employee_id, date);
