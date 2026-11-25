PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS categories (
    category_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    parent_id TEXT REFERENCES categories(category_id),
    is_container INTEGER NOT NULL DEFAULT 0,
    group_key TEXT,
    sort_order INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS accounts (
    account_id TEXT PRIMARY KEY,
    display_label TEXT NOT NULL,
    institution_key TEXT NOT NULL,
    account_class TEXT NOT NULL CHECK(account_class IN ('asset', 'liability')),
    account_type TEXT NOT NULL,
    last4 TEXT,
    owner_label TEXT,
    include_in_sts INTEGER NOT NULL DEFAULT 1,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ingestion_log (
    file_sha256 TEXT PRIMARY KEY,
    source_name_hint TEXT NOT NULL,
    file_format TEXT,
    parser_id TEXT,
    status TEXT NOT NULL,
    lifecycle TEXT NOT NULL DEFAULT 'detected',
    attention_reason TEXT,
    error_code TEXT,
    rows_parsed INTEGER NOT NULL DEFAULT 0,
    rows_inserted INTEGER NOT NULL DEFAULT 0,
    rows_duplicate INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    processed_at TEXT
);

CREATE TABLE IF NOT EXISTS statement_files (
    file_sha256 TEXT PRIMARY KEY REFERENCES ingestion_log(file_sha256),
    media_type TEXT NOT NULL,
    content BLOB NOT NULL,
    stored_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS statements (
    statement_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    file_sha256 TEXT NOT NULL REFERENCES ingestion_log(file_sha256),
    period_start TEXT NOT NULL,
    period_end TEXT NOT NULL,
    opening_balance_cents INTEGER,
    closing_balance_cents INTEGER,
    balance_source TEXT NOT NULL,
    recon_status TEXT NOT NULL DEFAULT 'pending',
    recon_expected_cents INTEGER,
    recon_computed_cents INTEGER,
    recon_delta_cents INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS transactions (
    tx_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    statement_id TEXT NOT NULL REFERENCES statements(statement_id),
    status TEXT NOT NULL DEFAULT 'posted',
    tx_date TEXT NOT NULL,
    post_date TEXT NOT NULL,
    raw_description TEXT NOT NULL,
    normalized_merchant TEXT NOT NULL,
    amount_cents INTEGER NOT NULL,
    fitid TEXT,
    dedupe_key TEXT NOT NULL,
    occurrence_index INTEGER NOT NULL DEFAULT 0,
    category_id TEXT NOT NULL DEFAULT 'uncategorized' REFERENCES categories(category_id),
    direction TEXT NOT NULL,
    transfer_status TEXT NOT NULL DEFAULT 'n_a',
    matched_tx_id TEXT,
    categorization_source TEXT NOT NULL DEFAULT 'uncategorized',
    needs_review INTEGER NOT NULL DEFAULT 1,
    review_reason TEXT,
    is_reimbursable INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    UNIQUE(account_id, dedupe_key)
);

CREATE TABLE IF NOT EXISTS categorization_rules (
    rule_id TEXT PRIMARY KEY,
    pattern TEXT NOT NULL,
    match_type TEXT NOT NULL CHECK(match_type IN ('contains', 'prefix', 'equals')),
    category_id TEXT NOT NULL REFERENCES categories(category_id),
    source TEXT NOT NULL DEFAULT 'user',
    priority INTEGER NOT NULL DEFAULT 100,
    hit_count INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS category_budgets (
    budget_id INTEGER PRIMARY KEY AUTOINCREMENT,
    category_id TEXT NOT NULL REFERENCES categories(category_id),
    period_kind TEXT NOT NULL DEFAULT 'month',
    limit_cents INTEGER NOT NULL CHECK(limit_cents > 0),
    UNIQUE(category_id, period_kind)
);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    event_type TEXT NOT NULL,
    subject_id TEXT,
    payload_json TEXT NOT NULL,
    prev_hash TEXT NOT NULL,
    entry_hash TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_statements_account_period
    ON statements(account_id, period_end DESC);

CREATE INDEX IF NOT EXISTS idx_transactions_account_post_date
    ON transactions(account_id, post_date DESC);

CREATE INDEX IF NOT EXISTS idx_transactions_statement_id
    ON transactions(statement_id);

CREATE INDEX IF NOT EXISTS idx_transactions_category_id
    ON transactions(category_id);

CREATE INDEX IF NOT EXISTS idx_categorization_rules_active_priority
    ON categorization_rules(is_active, priority ASC);
