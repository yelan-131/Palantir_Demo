-- 0059 / 0060 迁移前后对照。PostgreSQL 16，只读，仅输出计数或表名。
BEGIN READ ONLY;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '60s';
SET LOCAL search_path = pg_catalog, public;
SELECT version_num FROM public.alembic_version;

SELECT name AS missing_table FROM unnest(ARRAY['warehouses','inventory','shipments','operations',
    'process_routes','bom','ai_confirmation_tokens']) AS name
WHERE to_regclass('public.' || name) IS NULL ORDER BY name;

-- 必须逐表说明缺失时间的来历。迁移不会填入今天的时间。
DO $timestamps$
DECLARE tbl text; missing bigint; checked int := 0;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'ai_agent_skill_definitions','ai_agent_tool_definitions','data_source_metadata',
        'data_source_sync_status','form_code_sequences','form_versions','ontology_candidates',
        'ontology_fields','ontology_mappings','ontology_objects','ontology_publish_logs',
        'ontology_relations','ontology_versions','password_reset_tokens','system_settings',
        'tenant_domains','tenant_exports','tenant_invites','workflow_def_versions'
    ] LOOP
        EXECUTE format('SELECT count(*) FROM public.%I WHERE created_at IS NULL OR updated_at IS NULL',tbl)
            INTO missing;
        IF missing > 0 THEN RAISE WARNING 'timestamps: % missing %', tbl, missing; END IF;
        checked := checked + 1;
    END LOOP;
    RAISE NOTICE 'timestamp tables checked: %', checked;
END
$timestamps$;

SELECT count(*) FILTER (WHERE config IS NULL) AS empty_config,
       count(*) FILTER (WHERE limits IS NULL) AS empty_limits FROM public.tenants;
SELECT count(*) FILTER (WHERE value::text IS NOT JSON WITH UNIQUE KEYS
                       OR NOT pg_input_is_valid(value::text,'jsonb')) AS unsafe_config
FROM public.system_settings;
SELECT count(*) AS forms, count(*) FILTER (WHERE t.id IS NULL) AS missing_tenant,
       count(*) FILTER (WHERE f.code IS NULL OR btrim(f.code)='') AS empty_code,
       count(*) FILTER (WHERE octet_length(f.table_name)>63 OR
           (f.table_name ~ '^t[0-9]+_' AND split_part(f.table_name,'_',1)<>'t'||f.tenant_id::text)) AS invalid_table
FROM public.forms f LEFT JOIN public.tenants t ON t.id=f.tenant_id;
SELECT
    (SELECT count(*) FROM (SELECT FROM public.forms GROUP BY tenant_id,code HAVING count(*)>1) a)
        AS duplicate_tenant_code,
    (SELECT count(*) FROM (SELECT FROM public.forms WHERE table_name IS NOT NULL
        GROUP BY table_name HAVING count(*)>1) b) AS duplicate_binding,
    (SELECT count(*) FROM (SELECT FROM public.forms GROUP BY code HAVING count(*)>1) c)
        AS global_rollback_conflicts,
    (SELECT count(*) FROM (SELECT FROM public.forms GROUP BY tenant_id,
        trim(both '_' from regexp_replace(lower(code),'[^a-z0-9_]+','_','g')) HAVING count(*)>1) d)
        AS review_normalized_names;

SELECT count(*) AS dependent_global_foreign_keys
FROM pg_constraint fk JOIN pg_attribute a ON a.attrelid=fk.confrelid AND a.attnum=ANY(fk.confkey)
WHERE fk.confrelid='public.forms'::regclass AND fk.contype='f' AND a.attname='code'
  AND cardinality(fk.confkey)=1;
SELECT conname, pg_get_constraintdef(oid) AS definition FROM pg_constraint
WHERE conrelid='public.forms'::regclass ORDER BY conname;
SELECT indexname, indexdef FROM pg_indexes WHERE schemaname='public' AND tablename='forms' ORDER BY indexname;

-- 审批来源允许为空。仅对存在明确 form_id 的行检查来源，已删除的历史表单需单独核实。
DO $refs$
DECLARE tbl text; missing bigint; mismatch bigint; checked int := 0;
BEGIN
    FOREACH tbl IN ARRAY ARRAY[
        'application_forms','application_menu_nodes','dynamic_records','form_actions','form_code_sequences',
        'form_fields','form_layouts','form_permissions','form_physical_fields','form_physical_migrations',
        'form_physical_tables','form_versions','mapped_form_sync_bindings','ontology_object_sources',
        'ontology_record_metadata','workflow_bindings','workflow_instances'
    ] LOOP
        IF tbl='workflow_instances' AND NOT EXISTS (
            SELECT FROM pg_attribute WHERE attrelid='public.workflow_instances'::regclass
             AND attname='form_id' AND NOT attisdropped
        ) THEN CONTINUE; END IF;
        EXECUTE format('SELECT count(*) FILTER (WHERE f.id IS NULL),
            count(*) FILTER (WHERE f.id IS NOT NULL AND f.tenant_id IS DISTINCT FROM c.tenant_id)
            FROM public.%I c LEFT JOIN public.forms f ON f.id=c.form_id WHERE c.form_id IS NOT NULL',tbl)
            INTO missing,mismatch;
        IF missing+mismatch>0 THEN
            RAISE WARNING 'form references: % missing % tenant mismatch %', tbl, missing, mismatch;
        END IF;
        checked := checked+1;
    END LOOP;
    RAISE NOTICE 'form reference tables checked: %', checked;
END
$refs$;
ROLLBACK;
