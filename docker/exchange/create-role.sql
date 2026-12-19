-- Called once by the official image, on an empty data volume. The generated
-- password is never passed to Compose, logged by the app, or built into a layer.
SELECT replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', '') AS password \gset
CREATE ROLE venue LOGIN PASSWORD :'password';
ALTER DATABASE paper_trading_local OWNER TO venue;
COPY (SELECT :'password') TO '/venue-login/password';
\! chmod 0600 /venue-login/password
ALTER ROLE postgres PASSWORD NULL;
