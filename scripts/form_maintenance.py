"""Shared selection and preview for tenant-scoped form maintenance."""

import argparse

from sqlalchemy import inspect, select, text

from app.core.database_domains import TABLE_DOMAINS, domains_enabled, fixed_table_sql, require_form_ddl
from app.models.relational import Form, Tenant
from app.services.form_engine.naming import _uses_physical_form_table


async def physical_registries(db):
    """Return the fixed registries present in the design schema, including migration-only tables."""
    connection = await db.connection()
    schema = None
    if connection.dialect.name == "postgresql":
        schema = TABLE_DOMAINS["forms"] if domains_enabled() else "public"
    tables = await connection.run_sync(lambda conn: set(inspect(conn).get_table_names(schema=schema)))
    return [
        (fixed_table_sql(name), column) for name, column in (
            ("meta_models", "table_name"),
            ("form_physical_tables", "base_table_name"),
            ("form_physical_fields", "part_table_name"),
        ) if name in tables
    ]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--tenant-id", type=int, action="append", required=True, metavar="N")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="write changes for the selected tenant")
    mode.add_argument("--dry-run", dest="apply", action="store_false", help="list targets only (default)")
    parser.set_defaults(apply=False)
    args = parser.parse_args(argv)
    if len(args.tenant_id) != 1 or not 1 <= args.tenant_id[0] <= 2_147_483_647:
        parser.error("specify exactly one positive --tenant-id")
    args.tenant_id = args.tenant_id[0]
    return args


async def matching_forms(db, tenant_id, codes=None, *, apply, physical=False, materialize=False):
    """Resolve a single tenant's targets, locking in a stable order only on apply."""
    if type(tenant_id) is not int or not 1 <= tenant_id <= 2_147_483_647:
        raise ValueError("Invalid tenant ID")
    if physical and materialize:
        raise ValueError("Physical and dynamic form selection are mutually exclusive")
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        if not apply:
            await db.execute(text("SET TRANSACTION READ ONLY"))
        if (physical or materialize) and not domains_enabled():
            if await db.scalar(text("SELECT current_schema()")) != "public":
                raise ValueError("Public mode requires public as the default schema")
        if apply and (physical or materialize):
            require_form_ddl()
            # DDL affects the entire table. Keep registry ownership stable
            # until commit, including against concurrent new registrations.
            forms = fixed_table_sql("forms")
            await db.execute(text(f"LOCK TABLE {forms} IN SHARE ROW EXCLUSIVE MODE NOWAIT"))
    elif dialect == "sqlite" and apply and (physical or materialize):
        # SQLite's legacy transaction mode otherwise commits DDL independently.
        connection = await db.connection()
        started = await connection.run_sync(lambda conn: conn.connection.driver_connection.in_transaction)
        if not started:
            await db.execute(text("BEGIN IMMEDIATE"))
    if await db.scalar(select(Tenant.id).where(Tenant.id == tenant_id)) is None:
        raise ValueError(f"Unknown tenant {tenant_id}")
    print(f"tenant_id={tenant_id} mode={'apply' if apply else 'dry-run'}")
    query = select(Form).where(Form.tenant_id == tenant_id).order_by(Form.id)
    if codes is not None:
        query = query.where(Form.code.in_(list(codes)))
    rows = (await db.scalars(query.with_for_update() if apply else query)).all()
    if len({form.code for form in rows}) != len(rows):
        raise ValueError(f"Ambiguous form codes for tenant {tenant_id}")
    targets = []
    for form in rows:
        if physical:
            matches = _uses_physical_form_table(form)
        else:
            matches = form.storage_mode == "dynamic" and not form.table_name
        if not matches:
            print(f"{form.code} id={form.id}: skipped incompatible storage")
            continue
        if not apply:
            print(f"{form.code} id={form.id}: candidate")
        targets.append(form)
    if not targets:
        print("No matching forms")
    return targets
