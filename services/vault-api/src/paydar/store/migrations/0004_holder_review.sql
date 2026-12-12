-- Statements parked until the owner names an unknown holder ("Who is this?").
-- A parked statement is NOT in `statements` and has no transactions, so no total counts it.
-- statement_id is reserved here and reused when the import resumes.
CREATE TABLE IF NOT EXISTS holder_review (
    statement_id TEXT PRIMARY KEY,
    file_sha256 TEXT NOT NULL REFERENCES ingestion_log(file_sha256),
    account_id TEXT NOT NULL REFERENCES accounts(account_id),
    -- JSON list of holder names as printed on the statement; PII, vault-only.
    holder_names_raw TEXT NOT NULL,
    -- ParsedStatement JSON, replayed by the resume step.
    parsed_statement_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_holder_review_file ON holder_review(file_sha256);
