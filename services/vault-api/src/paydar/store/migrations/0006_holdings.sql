-- Investment positions (and one cash line) per statement, as of the statement's period end.
-- Quantities and prices are exact decimal strings; money is integer cents.
CREATE TABLE IF NOT EXISTS holdings (
    holding_id TEXT PRIMARY KEY,
    statement_id TEXT NOT NULL REFERENCES statements(statement_id) ON DELETE CASCADE,
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    as_of TEXT NOT NULL,
    symbol TEXT,
    description TEXT NOT NULL,
    security_type TEXT NOT NULL,
    quantity TEXT NOT NULL,
    unit_price TEXT,
    market_value_cents INTEGER NOT NULL,
    cost_basis_cents INTEGER
);

CREATE INDEX IF NOT EXISTS idx_holdings_account_asof ON holdings(account_id, as_of);
CREATE INDEX IF NOT EXISTS idx_holdings_statement ON holdings(statement_id);
