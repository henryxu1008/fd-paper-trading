"""Only accept the already-guarded connection from the venue migration runner."""
from alembic import context

connection = context.config.attributes["connection"]
context.configure(connection=connection, version_table="exchange_schema_version", transactional_ddl=True)
with context.begin_transaction():
    context.run_migrations()
