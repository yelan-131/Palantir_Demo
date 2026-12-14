"""Routine deployment. Switching layouts is a separate, offline operation."""
from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import create_engine

from app.config import settings

PUBLIC_REVISION = "0060_form_tenant_keys"
DOMAIN_REVISIONS = {"0061_domain_schemas", "0062_config_documents"}


def main() -> None:
    engine = create_engine(settings.DATABASE_URL_SYNC)
    try:
        with engine.connect() as connection:
            current = MigrationContext.configure(
                connection, opts={"version_table_schema": "public"}
            ).get_current_revision()
    finally:
        engine.dispose()
    if settings.DATABASE_SCHEMA_MODE == "domains":
        if current not in DOMAIN_REVISIONS:
            raise SystemExit("Complete the offline 0061 migration and role grants before deploying domains")
        print(f"Domain database at {current}")
        return
    if current in DOMAIN_REVISIONS:
        raise SystemExit("Database already uses domains. Check DATABASE_SCHEMA_MODE before deploying.")
    command.upgrade(Config("alembic.ini"), PUBLIC_REVISION)


if __name__ == "__main__":
    main()
