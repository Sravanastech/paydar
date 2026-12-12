-- people & holders
CREATE TABLE IF NOT EXISTS people (
    person_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    relationship TEXT NOT NULL CHECK (relationship IN
        ('self', 'spouse', 'partner', 'child', 'parent', 'sibling', 'dependent', 'business', 'other')),
    include_in_totals INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_self ON people(relationship) WHERE relationship = 'self';

CREATE TABLE IF NOT EXISTS person_aliases (
    alias_norm TEXT PRIMARY KEY,
    person_id TEXT NOT NULL REFERENCES people(person_id)
);

CREATE TABLE IF NOT EXISTS account_holders (
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    person_id TEXT NOT NULL REFERENCES people(person_id),
    role TEXT NOT NULL DEFAULT 'primary' CHECK (role IN ('primary', 'joint', 'authorized_user')),
    PRIMARY KEY (account_id, person_id)
);

-- JSON list of holder names as printed on the statement; PII, vault-only.
ALTER TABLE statements ADD COLUMN holder_names_raw TEXT;

-- tags & splits (transactions.note already exists)
CREATE TABLE IF NOT EXISTS tags (
    tag_id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS transaction_tags (
    tx_id TEXT NOT NULL REFERENCES transactions(tx_id),
    tag_id TEXT NOT NULL REFERENCES tags(tag_id),
    PRIMARY KEY (tx_id, tag_id)
);

CREATE TABLE IF NOT EXISTS transaction_splits (
    split_id TEXT PRIMARY KEY,
    tx_id TEXT NOT NULL REFERENCES transactions(tx_id),
    category_id TEXT NOT NULL REFERENCES categories(category_id),
    amount_cents INTEGER NOT NULL,
    note TEXT
);
CREATE INDEX IF NOT EXISTS idx_transaction_splits_tx ON transaction_splits(tx_id);

-- budgets
ALTER TABLE category_budgets ADD COLUMN rollover INTEGER NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS budget_months (
    category_id TEXT NOT NULL REFERENCES categories(category_id),
    month TEXT NOT NULL,
    assigned_cents INTEGER NOT NULL CHECK (assigned_cents >= 0),
    PRIMARY KEY (category_id, month)
);

-- settings.budget_mode IN ('category', 'zero_based'), default 'category' when absent
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- goals
CREATE TABLE IF NOT EXISTS goals (
    goal_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('savings', 'sinking_fund', 'debt_payoff')),
    target_cents INTEGER NOT NULL CHECK (target_cents > 0),
    target_date TEXT,
    linked_account_id TEXT REFERENCES accounts(account_id),
    linked_manual_item_id TEXT REFERENCES manual_balances(item_id),
    monthly_contribution_cents INTEGER NOT NULL DEFAULT 0,
    archived INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS goal_contributions (
    goal_id TEXT NOT NULL REFERENCES goals(goal_id),
    month TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    PRIMARY KEY (goal_id, month)
);

-- alerts
-- kind: budget_exceeded, statement_due, low_balance, large_tx, price_hike, goal_off_track, holder_unknown
CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warn', 'critical')),
    ref_id TEXT,
    dedupe_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    read_at TEXT,
    dismissed_at TEXT
);

CREATE TABLE IF NOT EXISTS alert_rules (
    kind TEXT PRIMARY KEY,
    enabled INTEGER NOT NULL DEFAULT 1,
    threshold_cents INTEGER
);
