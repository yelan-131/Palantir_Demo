from logging.config import fileConfig
from sqlalchemy import engine_from_config, pool
from alembic import context
import sys
from pathlib import Path

# Add parent directory to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.config import settings
from app.core.config_documents import DOCUMENTS_V1

config = context.config
config.set_main_option("sqlalchemy.url", settings.DATABASE_URL_SYNC.replace("%", "%%"))

# 0001 creates the current ORM metadata and later seeds import its models.
# Replay these revisions with their original flat names, even on a fresh
# domains install. Autogenerate/check must see the configured runtime model.
requested_mode = settings.DATABASE_SCHEMA_MODE
cmd = getattr(config.cmd_opts, "cmd", None)
if not (getattr(config.cmd_opts, "autogenerate", False) or (cmd and cmd[0].__name__ == "check")):
    settings.DATABASE_SCHEMA_MODE = "public"
try:
    from app.models.relational import Base
finally:
    settings.DATABASE_SCHEMA_MODE = requested_mode

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def include_name(name, type_, parent_names):
    # Unmanaged backups and dynamically registered physical tables are never
    # candidates for autogenerate DROP operations.
    if type_ == "schema":
        return name in {table.schema for table in target_metadata.tables.values()}
    if type_ == "column" and parent_names["table_name"] in DOCUMENTS_V1:
        # 0062 trigger projections are not part of flat ORM metadata.
        return name != DOCUMENTS_V1[parent_names["table_name"]][1] + "_jsonb"
    if type_ == "table":
        return parent_names["schema_qualified_table_name"] in target_metadata.tables
    return True


options = dict(
    target_metadata=target_metadata,
    version_table_schema="public",
    include_schemas=requested_mode == "domains",
    include_name=include_name,
    database_schema_mode=requested_mode,
)


def run_migrations_offline():
    url = config.get_main_option("sqlalchemy.url")
    context.configure(url=url, literal_binds=True, **options)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online():
    connectable = engine_from_config(
        config.get_section(config.config_ini_section),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args={"options": "-csearch_path=public"},
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, **options)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
