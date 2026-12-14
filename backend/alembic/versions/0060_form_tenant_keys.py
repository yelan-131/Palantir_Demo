"""Scope form codes and table bindings to a tenant."""
from alembic import op

revision = "0060_form_tenant_keys"
down_revision = "0059_restore_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    # Do not attribute any existing form to a guessed tenant. Hold the lock
    # across validation, creation of the replacement key, and removal of the
    # historical unique object. PostgreSQL rolls all of this back on failure.
    op.execute("LOCK TABLE public.forms IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $ownership$
        BEGIN
            IF EXISTS (SELECT FROM public.forms f LEFT JOIN public.tenants t ON t.id=f.tenant_id
                       WHERE t.id IS NULL OR f.code IS NULL OR btrim(f.code)='') THEN
                RAISE EXCEPTION 'Resolve missing form tenants or codes before migration';
            END IF;
            IF NOT EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.forms'::regclass
                           AND conname='ck_forms_table_owner' AND contype='c' AND convalidated) THEN
                ALTER TABLE public.forms ADD CONSTRAINT ck_forms_table_owner CHECK (
                    octet_length(table_name) <= 63 AND (table_name !~ '^t[0-9]+_'
                    OR split_part(table_name, '_', 1) = 't' || tenant_id::text)
                );
            END IF;
            IF NOT EXISTS (
                SELECT FROM pg_constraint fk
                JOIN pg_attribute src ON src.attrelid=fk.conrelid AND src.attname='tenant_id'
                JOIN pg_attribute dst ON dst.attrelid=fk.confrelid AND dst.attname='id'
                WHERE fk.conrelid='public.forms'::regclass AND fk.contype='f'
                  AND fk.confrelid='public.tenants'::regclass AND fk.convalidated
                  AND fk.conkey=ARRAY[src.attnum] AND fk.confkey=ARRAY[dst.attnum]
            ) THEN
                ALTER TABLE public.forms ADD CONSTRAINT forms_tenant_id_fkey
                    FOREIGN KEY (tenant_id) REFERENCES public.tenants(id);
            END IF;
        END
        $ownership$
    """)
    op.execute("ALTER TABLE public.forms ALTER COLUMN tenant_id SET NOT NULL, ALTER COLUMN code SET NOT NULL")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_forms_tenant_code ON public.forms (tenant_id, code)")
    op.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_forms_tenant_table_name ON public.forms (tenant_id, table_name)")

    # 0006 can leave a constraint, a standalone index or both. Check the
    # actual indexed attributes before acting, including on repeated runs.
    op.execute("""
        DO $keys$
        DECLARE
            idx record;
            tenant_key boolean := false;
            storage_key boolean := false;
        BEGIN
            FOR idx IN
                SELECT i.indisvalid AND i.indisready AND i.indimmediate AND i.indpred IS NULL
                        AND i.indexprs IS NULL AND i.indnatts=i.indnkeyatts AS usable,
                       c.relname AS name, k.conname,
                       ARRAY(SELECT a.attname::text FROM unnest(i.indkey) WITH ORDINALITY AS x(n,pos)
                             JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=x.n
                             WHERE pos <= i.indnkeyatts ORDER BY pos) AS cols
                  FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
                  LEFT JOIN pg_constraint k ON k.conindid=i.indexrelid AND k.conrelid=i.indrelid
                                          AND k.contype='u'
                 WHERE i.indrelid='public.forms'::regclass AND i.indisunique
            LOOP
                IF idx.name='uq_forms_tenant_code' THEN
                    tenant_key := idx.usable AND idx.cols=ARRAY['tenant_id','code'];
                ELSIF idx.name='uq_forms_tenant_table_name' THEN
                    storage_key := idx.usable AND idx.cols=ARRAY['tenant_id','table_name'];
                ELSIF idx.cols=ARRAY['code'] AND
                      NOT (idx.usable AND ((idx.name='forms_code_key' AND idx.conname IS NOT NULL)
                                         OR (idx.name='ix_forms_code' AND idx.conname IS NULL))) THEN
                    RAISE EXCEPTION 'Unexpected unique index on forms.code, inspect before migration';
                ELSIF idx.name IN ('forms_code_key','ix_forms_code') AND idx.cols<>ARRAY['code'] THEN
                    RAISE EXCEPTION 'Unexpected historical form index definition';
                END IF;
            END LOOP;
            IF NOT tenant_key OR NOT storage_key THEN
                RAISE EXCEPTION 'Invalid tenant or physical table uniqueness index';
            END IF;
            IF EXISTS (SELECT FROM pg_constraint fk JOIN pg_attribute a
                       ON a.attrelid=fk.confrelid AND a.attnum=ANY(fk.confkey)
                       WHERE fk.contype='f' AND fk.confrelid='public.forms'::regclass
                         AND a.attname='code' AND cardinality(fk.confkey)=1) THEN
                RAISE EXCEPTION 'A foreign key still references forms.code globally';
            END IF;
            IF EXISTS (SELECT FROM pg_constraint WHERE conrelid='public.forms'::regclass
                       AND conname='forms_code_key' AND contype='u') THEN
                ALTER TABLE public.forms DROP CONSTRAINT forms_code_key;
            END IF;
            IF EXISTS (SELECT FROM pg_index WHERE indrelid='public.forms'::regclass AND indisunique
                       AND indexrelid=to_regclass('public.ix_forms_code')) THEN
                DROP INDEX public.ix_forms_code;
            END IF;
        END
        $keys$
    """)


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("LOCK TABLE public.forms IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $rollback$
        BEGIN
            IF EXISTS (SELECT FROM public.forms GROUP BY code HAVING count(*)>1) THEN
                RAISE EXCEPTION 'Resolve cross-tenant duplicate form codes before downgrade';
            END IF;
        END
        $rollback$
    """)
    # Restore equivalent global uniqueness in the 0006 standalone-index
    # form. Never delete or rename a user's form to force a downgrade.
    op.execute("CREATE UNIQUE INDEX ix_forms_code ON public.forms (code)")
    op.execute("DROP INDEX public.uq_forms_tenant_table_name")
    op.execute("ALTER TABLE public.forms DROP CONSTRAINT ck_forms_table_owner, "
               "ALTER COLUMN tenant_id DROP NOT NULL")
