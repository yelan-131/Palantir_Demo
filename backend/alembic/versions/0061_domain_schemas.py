"""Move registered tables into module schemas, preserving PostgreSQL object identities."""
import re

from alembic import op
import sqlalchemy as sa

revision = "0061_domain_schemas"
down_revision = "0060_form_tenant_keys"
branch_labels = None
depends_on = None

# Freeze the accepted physical names and metadata at this revision. Forms
# retain their bare table_name, including pre-tenant shared table names.
_PHYSICAL_NAME = re.compile(r"(?:t([1-9][0-9]*)_)?(?:business|analysis)_[a-z][a-z0-9_]*")
_SYSTEM_COLUMNS = {
    "id", "tenant_id", "record_status", "created_by", "updated_by",
    "source_dynamic_record_id", "deleted_at", "created_at", "updated_at",
}


def _physical_owners(conn, registry):
    owners = {}
    rows = conn.exec_driver_sql(
        f"SELECT id, tenant_id, storage_mode, table_name FROM {registry}.forms ORDER BY id"
    )
    for row in rows:
        if row.storage_mode == "dynamic" and not row.table_name:
            continue
        match = _PHYSICAL_NAME.fullmatch(row.table_name or "")
        if (row.storage_mode not in {"physical_table", "business_table"} or not match
                or not row.tenant_id or row.tenant_id < 1 or len(row.table_name) > 63
                or (match[1] and int(match[1]) != row.tenant_id)):
            raise RuntimeError(f"Invalid physical table registration for form {row.id}")
        tenants = owners.setdefault(row.table_name, set())
        if row.tenant_id in tenants:
            raise RuntimeError(f"Duplicate physical table registration for form {row.id}")
        tenants.add(row.tenant_id)
    return owners


def _check_physical(conn, schema, owners):
    if not owners:
        return
    layouts = conn.execute(sa.text("""
        SELECT c.relname,
               ARRAY(SELECT a.attname::text FROM pg_catalog.pg_attribute a
                     WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped) AS columns,
               EXISTS (SELECT FROM pg_catalog.pg_index i JOIN pg_catalog.pg_attribute a
                       ON a.attrelid=i.indrelid AND a.attnum=i.indkey[0]
                       WHERE i.indrelid=c.oid AND i.indisprimary AND i.indnkeyatts=1
                         AND a.attname='id') AS id_key
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=:schema AND c.relname::text = ANY(:names)
    """), {"schema": schema, "names": list(owners)})
    for table, columns, id_key in layouts:
        if not id_key or not _SYSTEM_COLUMNS.issubset(columns):
            raise RuntimeError(f"Unexpected physical table layout: {schema}.{table}")
        # A legacy table may be shared, but every row must have a registered
        # tenant. Do not log business data or silently adopt orphan rows.
        invalid = conn.scalar(sa.text(
            f'SELECT EXISTS (SELECT FROM "{schema}"."{table}" '
            'WHERE tenant_id IS NULL OR NOT (tenant_id = ANY(:owners)))'
        ), {"owners": sorted(owners[table])})
        if invalid:
            raise RuntimeError(f"Unregistered tenant in physical table {schema}.{table}")


def _move(*, reverse):
    if op.get_context().dialect.name != "postgresql":
        return
    if not reverse and op.get_context().opts.get("database_schema_mode") != "domains":
        raise RuntimeError(
            "0061 moves the entire deployment. For public use upgrade 0060_form_tenant_keys. "
            "For a planned offline migration set DATABASE_SCHEMA_MODE=domains."
        )
    if op.get_context().as_sql:
        raise RuntimeError("0061 requires an online connection to inspect the form registry")

    from app.core.database_domains import DOMAIN_TABLES_V1

    conn = op.get_bind()
    sql = conn.exec_driver_sql
    domains = sorted(DOMAIN_TABLES_V1)
    existing = set(conn.scalars(sa.text(
        "SELECT nspname FROM pg_catalog.pg_namespace WHERE nspname::text = ANY(:schemas)"
    ), {"schemas": domains}))
    conflicts = set(domains) - existing if reverse else existing
    if conflicts:
        issue = "Missing" if reverse else "Already existing"
        raise RuntimeError(f"{issue} module schemas: {', '.join(sorted(conflicts))}")

    # Alembic owns the transaction. A bounded lock wait also applies to the
    # form registry, which must remain stable until the final table has moved.
    no_timeout = sql("SHOW lock_timeout").scalar() == "0"
    if no_timeout:
        sql("SET LOCAL lock_timeout = '5s'")
    registry = "studio" if reverse else "public"
    sql(f"LOCK TABLE {registry}.forms IN ACCESS EXCLUSIVE MODE")
    owners = _physical_owners(conn, registry)
    targets = {name: domain for domain in domains for name in DOMAIN_TABLES_V1[domain]}
    if len(targets) != sum(map(len, DOMAIN_TABLES_V1.values())) or targets.keys() & owners.keys():
        raise RuntimeError("Duplicate table in the 0061 domain inventory")
    targets.update(dict.fromkeys(owners, "business"))

    # Leave unregistered public objects (including backups) untouched. On
    # downgrade, reject any new module table not declared by the registry.
    relations = conn.execute(sa.text("""
        SELECT n.nspname, c.relname, c.relkind, c.relispartition
        FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname::text = ANY(:schemas)
    """), {"schemas": ["public", *domains]})
    catalog = {(ns, name): (kind, partition) for ns, name, kind, partition in relations}
    if reverse:
        for (schema, name), (kind, _) in catalog.items():
            if schema != "public" and kind not in {"i", "S"} and targets.get(name) != schema:
                raise RuntimeError(f"Unregistered module object: {schema}.{name}")

    moves = []
    for name, domain in sorted(targets.items(), reverse=reverse):
        source, destination = (domain, "public") if reverse else ("public", domain)
        if catalog.get((source, name)) != ("r", False):
            raise RuntimeError(f"Missing or unsupported source table: {source}.{name}")
        if (destination, name) in catalog:
            raise RuntimeError(f"Destination already exists: {destination}.{name}")
        # Identifiers are either frozen in DOMAIN_TABLES_V1 or strict matches
        # of _PHYSICAL_NAME. Quote each component, never the entire path.
        moves.append((f'"{source}"."{name}"', f'"{destination}"'))

    sql("LOCK TABLE " + ", ".join(table for table, _ in moves) + " IN ACCESS EXCLUSIVE MODE")
    _check_physical(conn, "business" if reverse else "public", owners)
    if not reverse:
        for domain in domains:
            sql(f'CREATE SCHEMA "{domain}"')
    for table, destination in moves:
        # PostgreSQL moves attached indexes, constraints and owned sequences
        # with the table. Do not copy rows or recreate any foreign keys.
        sql(f"ALTER TABLE {table} SET SCHEMA {destination}")
    if reverse:
        for domain in reversed(domains):
            # A standalone sequence, function, type or other unexpected
            # dependency aborts the entire migration instead of being removed.
            sql(f'DROP SCHEMA "{domain}" RESTRICT')
    if no_timeout:
        sql("SET LOCAL lock_timeout = '0'")


def upgrade() -> None:
    _move(reverse=False)


def downgrade() -> None:
    _move(reverse=True)
