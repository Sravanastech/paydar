-- Rollover carry accrues only from the month rollover was turned on (YYYY-MM).
-- NULL (vaults from before this migration) means no history carry.
ALTER TABLE category_budgets ADD COLUMN rollover_start_month TEXT;

-- Inbox mode of the scan that parked a statement, so an absorb-mode file is archived and
-- removed from the Inbox once its holder review is resolved. NULL = unknown (leave the file).
ALTER TABLE holder_review ADD COLUMN inbox_mode TEXT;
