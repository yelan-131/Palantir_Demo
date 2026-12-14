"""Reconcile older PostgreSQL installs with the fixed tables expected by 0058.

This is a forward-only baseline repair. No business rows are synthesized.
SQLite bootstraps the current metadata directly.
"""
from alembic import op

revision = "0059_restore_baseline"
down_revision = "0058_workflow_source_keys"
branch_labels = None
depends_on = None

# Frozen definitions, independent of future changes to Base.metadata.
# The tenant default matches 0001 and 0022. Application writes supply it explicitly.
BUSINESS_TABLES = {
    "warehouses": ("""
        name varchar(200) NOT NULL,
        location varchar(500) NOT NULL,
        capacity double precision NOT NULL,
        utilization double precision DEFAULT 0 NOT NULL""", "location", "location"),
    "bom": ("""
        product_id integer NOT NULL REFERENCES public.products(id),
        material_id integer NOT NULL REFERENCES public.materials(id),
        quantity double precision NOT NULL,
        level integer DEFAULT 1 NOT NULL""", "product", "product_id"),
    "process_routes": ("""
        product_id integer NOT NULL REFERENCES public.products(id),
        step_order integer NOT NULL,
        operation varchar(200) NOT NULL,
        equipment_type varchar(200) NOT NULL,
        cycle_time double precision NOT NULL""", "product", "product_id"),
    "operations": ("""
        work_order_id integer NOT NULL REFERENCES public.work_orders(id),
        step integer NOT NULL,
        equipment_id integer NOT NULL REFERENCES public.equipment(id),
        start_time timestamp,
        end_time timestamp,
        operator_id integer REFERENCES public.workers(id),
        result varchar(50) DEFAULT 'pending' NOT NULL""", "work_order", "work_order_id"),
    "inventory": ("""
        material_id integer NOT NULL REFERENCES public.materials(id),
        warehouse_id integer NOT NULL REFERENCES public.warehouses(id),
        quantity double precision DEFAULT 0 NOT NULL,
        reserved double precision DEFAULT 0 NOT NULL""", "material_warehouse", "material_id, warehouse_id"),
    "shipments": ("""
        origin_id integer NOT NULL REFERENCES public.warehouses(id),
        destination_id integer NOT NULL REFERENCES public.warehouses(id),
        status varchar(50) DEFAULT 'pending' NOT NULL,
        eta timestamp,
        tracking_no varchar(200)""", "status", "status"),
}

TIMESTAMP_TABLES = (
    "ai_agent_skill_definitions", "ai_agent_tool_definitions", "data_source_metadata",
    "data_source_sync_status", "form_code_sequences", "form_versions", "ontology_candidates",
    "ontology_fields", "ontology_mappings", "ontology_objects", "ontology_publish_logs",
    "ontology_relations", "ontology_versions", "password_reset_tokens", "system_settings",
    "tenant_domains", "tenant_exports", "tenant_invites", "workflow_def_versions",
)


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    for table, (columns, suffix, keys) in BUSINESS_TABLES.items():
        op.execute(f"""
            CREATE TABLE IF NOT EXISTS public.{table} (
                id serial PRIMARY KEY,
                tenant_id integer DEFAULT 1 NOT NULL REFERENCES public.tenants(id),
                {columns},
                created_at timestamp DEFAULT now() NOT NULL,
                updated_at timestamp DEFAULT now() NOT NULL
            )
        """)
        op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_id ON public.{table} (tenant_id)")
        op.execute(f"CREATE INDEX IF NOT EXISTS ix_{table}_tenant_{suffix} ON public.{table} (tenant_id, {keys})")

    op.execute("""
        CREATE TABLE IF NOT EXISTS public.ai_confirmation_tokens (
            id serial PRIMARY KEY,
            token varchar(64) NOT NULL,
            status varchar(20) DEFAULT 'pending' NOT NULL,
            user_key varchar(100) DEFAULT '' NOT NULL,
            risk_level varchar(20) DEFAULT 'low' NOT NULL,
            actions_json text DEFAULT '[]' NOT NULL,
            created_at timestamptz DEFAULT now() NOT NULL,
            expires_at timestamptz,
            confirmed_at timestamptz
        )
    """)
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_ai_confirmation_tokens_token "
               "ON public.ai_confirmation_tokens (token)")

    # PostgreSQL rejects SET NOT NULL if a timestamp is unknown. Never invent
    # historical dates. Both columns are checked in a single pass per table.
    for table in TIMESTAMP_TABLES:
        op.execute(f"ALTER TABLE public.{table} ALTER COLUMN created_at SET NOT NULL, "
                   "ALTER COLUMN updated_at SET NOT NULL")

    # The platform already interprets missing config/limits as {}. Leave
    # existing objects, JSON null and the update timestamp untouched.
    op.execute("""
        UPDATE public.tenants SET config = coalesce(config, '{}'), limits = coalesce(limits, '{}')
        WHERE config IS NULL OR limits IS NULL
    """)
    op.execute("""
        ALTER TABLE public.tenants
            ALTER COLUMN config SET DEFAULT '{}', ALTER COLUMN config SET NOT NULL,
            ALTER COLUMN limits SET DEFAULT '{}', ALTER COLUMN limits SET NOT NULL
    """)

    # JSONB would discard duplicate keys. Validate under the same lock as the
    # conversion and fail the transaction without logging any settings values.
    op.execute("""
        DO $settings$
        BEGIN
            IF EXISTS (SELECT FROM pg_attribute WHERE attrelid='public.system_settings'::regclass
                       AND attname='value' AND atttypid='json'::regtype AND NOT attisdropped) THEN
                LOCK TABLE public.system_settings IN ACCESS EXCLUSIVE MODE;
                IF EXISTS (SELECT FROM public.system_settings
                           WHERE value::text IS NOT JSON WITH UNIQUE KEYS
                              OR NOT pg_input_is_valid(value::text, 'jsonb')) THEN
                    RAISE EXCEPTION 'Review system_settings.value before converting to JSONB';
                END IF;
                ALTER TABLE public.system_settings ALTER COLUMN value TYPE jsonb USING value::jsonb;
            ELSIF NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid='public.system_settings'::regclass
                              AND attname='value' AND atttypid='jsonb'::regtype AND NOT attisdropped) THEN
                RAISE EXCEPTION 'Unexpected system_settings.value type';
            END IF;
        END
        $settings$
    """)


def downgrade() -> None:
    # These objects already belong to the older baseline. An empty installation
    # had them before this migration too. Never drop potentially populated tables
    # or undo a repair by clearing tenant settings.
    pass
