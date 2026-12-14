"""Add nullable JSONB projections with transactional synchronization, without rewriting history."""
from alembic import op

from app.core.database_domains import DOMAIN_TABLES_V1
from app.core.config_documents import DOCUMENTS_V1

revision = "0062_config_documents"
down_revision = "0061_domain_schemas"
branch_labels = None
depends_on = None

_SCHEMAS = {name: schema for schema, names in DOMAIN_TABLES_V1.items() for name in names}


def _migrate(reverse):
    context = op.get_context()
    if context.dialect.name != "postgresql":
        return
    if context.as_sql or context.opts.get("database_schema_mode") != "domains":
        raise RuntimeError("0062 requires an online PostgreSQL connection with DATABASE_SCHEMA_MODE=domains")
    conn = op.get_bind()
    if conn.dialect.server_version_info < (16,):
        raise RuntimeError("0062 requires PostgreSQL 16 or later")
    sql = conn.exec_driver_sql
    if not reverse and sql("SHOW session_replication_role").scalar() != "origin":
        raise RuntimeError("Configuration triggers require an origin session")
    use_timeout = sql("SHOW lock_timeout").scalar() == "0"
    if use_timeout:
        sql("SET LOCAL lock_timeout = '5s'")
    for table, (_, source) in sorted(DOCUMENTS_V1.items()):
        schema = _SCHEMAS[table]
        target = f'"{schema}"."{table}"'
        fn = f'"{schema}"."sync_{table}_document_v1"'
        shadow = f"{source}_jsonb"
        if reverse:
            sql(f"DROP TRIGGER sync_config_document_v1 ON {target}")
            sql(f"DROP FUNCTION {fn}() RESTRICT")
            sql(f"ALTER TABLE {target} DROP COLUMN {shadow} RESTRICT")
            continue
        # No DEFAULT or mass UPDATE. Backfill is tenant-scoped and independently resumable.
        sql(f"ALTER TABLE {target} ADD COLUMN {shadow} jsonb")
        sql(f"""
            CREATE FUNCTION {fn}() RETURNS trigger
            LANGUAGE plpgsql SET search_path = pg_catalog AS $sync$
            DECLARE raw text := NEW.{source}::text;
            BEGIN
                NEW.{shadow} := NULL;
                IF raw IS JSON OBJECT WITH UNIQUE KEYS THEN
                    BEGIN
                        NEW.{shadow} := raw::jsonb;
                    EXCEPTION WHEN data_exception OR program_limit_exceeded THEN
                        -- JSONB can reject a valid JSON number outside numeric's range.
                        NEW.{shadow} := NULL;
                    END;
                END IF;
                RETURN NEW;
            END
            $sync$
        """)
        sql(f"""
            CREATE TRIGGER sync_config_document_v1
            BEFORE INSERT OR UPDATE OF {source}, {shadow} ON {target}
            FOR EACH ROW EXECUTE FUNCTION {fn}()
        """)
    if use_timeout:
        sql("SET LOCAL lock_timeout = '0'")


def upgrade():
    _migrate(False)


def downgrade():
    _migrate(True)
