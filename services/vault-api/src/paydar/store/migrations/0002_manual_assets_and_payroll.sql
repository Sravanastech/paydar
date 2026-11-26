CREATE TABLE IF NOT EXISTS manual_balances (
    item_id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    item_class TEXT NOT NULL CHECK (item_class IN ('asset', 'liability')),
    item_type TEXT NOT NULL,
    balance_cents INTEGER NOT NULL CHECK (balance_cents >= 0),
    apr_bps INTEGER NOT NULL DEFAULT 0 CHECK (apr_bps >= 0),
    min_payment_cents INTEGER NOT NULL DEFAULT 0 CHECK (min_payment_cents >= 0),
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS payroll_profile (
    profile_id INTEGER PRIMARY KEY CHECK (profile_id = 1),
    gross_pay_cents INTEGER NOT NULL CHECK (gross_pay_cents > 0),
    pre_tax_401k_cents INTEGER NOT NULL DEFAULT 0 CHECK (pre_tax_401k_cents >= 0),
    pre_tax_hsa_cents INTEGER NOT NULL DEFAULT 0 CHECK (pre_tax_hsa_cents >= 0),
    pre_tax_other_cents INTEGER NOT NULL DEFAULT 0 CHECK (pre_tax_other_cents >= 0),
    taxes_withheld_cents INTEGER NOT NULL DEFAULT 0 CHECK (taxes_withheld_cents >= 0),
    cadence TEXT NOT NULL DEFAULT 'biweekly' CHECK (cadence IN ('weekly', 'biweekly', 'semimonthly', 'monthly')),
    updated_at TEXT NOT NULL
);
