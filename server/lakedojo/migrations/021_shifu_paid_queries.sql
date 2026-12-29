-- How many queries on Databricks one answer of Shifu may make. Null when there is no limit.
ALTER TABLE shifu_settings ADD COLUMN paid_queries integer CHECK (paid_queries BETWEEN 1 AND 100);
