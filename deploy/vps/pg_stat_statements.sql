-- pg_stat_statements setup for BizzMan production.
-- Run once as postgres superuser:
--   sudo -u postgres psql -f deploy/vps/pg_stat_statements.sql
--
-- Then ensure postgresql.conf has:
--   shared_preload_libraries = 'pg_stat_statements'
--   pg_stat_statements.track = all
-- and restart PostgreSQL:
--   sudo systemctl restart postgresql

CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

-- Top 20 queries by total execution time (run periodically to baseline):
--
-- SELECT queryid,
--        calls,
--        round(total_exec_time::numeric, 2)  AS total_ms,
--        round(mean_exec_time::numeric, 2)   AS mean_ms,
--        rows,
--        left(query, 120) AS query
-- FROM pg_stat_statements
-- ORDER BY total_exec_time DESC
-- LIMIT 20;
