-- Database initialization script for Agent Risk Gateway
-- This runs automatically when the postgres container starts

-- Create the application role with minimal permissions
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'gateway_app') THEN
        CREATE ROLE gateway_app WITH LOGIN PASSWORD 'gateway_app_pass';
    END IF;
END $$;

-- Grant connect on the database
GRANT CONNECT ON DATABASE gateway TO gateway_app;

-- After tables are created by migrations, run:
-- GRANT SELECT, INSERT ON ALL TABLES IN SCHEMA public TO gateway_app;
-- GRANT UPDATE ON agents, agent_tokens, orders, positions, paper_balances, kill_switch, approvals TO gateway_app;
-- REVOKE UPDATE, DELETE ON audit_log FROM gateway_app;
-- GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO gateway_app;
