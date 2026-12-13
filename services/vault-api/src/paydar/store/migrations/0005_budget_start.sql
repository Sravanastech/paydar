-- Rollover carry accrues only from the month rollover was turned on (YYYY-MM).
-- NULL (vaults from before this migration) means no history carry.
ALTER TABLE category_budgets ADD COLUMN rollover_start_month TEXT;
