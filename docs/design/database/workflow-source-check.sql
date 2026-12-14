-- PostgreSQL 16 / 0058–0062。按租户检查仍在编辑保护范围内的实例，只输出汇总数量。
-- 不核对真实单据或绑定历史，不能替代回填预检与业务复核。
BEGIN READ ONLY;
SELECT set_config('search_path',
    CASE WHEN EXISTS (SELECT 1 FROM public.alembic_version WHERE version_num IN ('0061_domain_schemas','0062_config_documents'))
         THEN 'pg_catalog,workflow,pg_temp' ELSE 'pg_catalog,public,pg_temp' END, true);
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '90s';

WITH active AS (
    SELECT w.tenant_id, w.form_id, w.record_id, w.workflow_state,
           d.id IS NULL AS missing_definition,
           coalesce(v.config, d.config) AS config
    FROM workflow_instances w
    LEFT JOIN workflow_defs d
      ON d.tenant_id = w.tenant_id AND d.id = w.workflow_id
    LEFT JOIN workflow_def_versions v
      ON v.tenant_id = d.tenant_id AND v.workflow_id = d.id
     AND v.version = w.workflow_version AND w.workflow_version <> 0
    WHERE w.status IN ('pending', 'in_progress')
), parsed AS MATERIALIZED (
    SELECT tenant_id, form_id, record_id, missing_definition,
           CASE WHEN config IS JSON OBJECT WITH UNIQUE KEYS AND pg_input_is_valid(config, 'jsonb')
                THEN config::jsonb END AS cfg,
           CASE WHEN workflow_state IS JSON OBJECT WITH UNIQUE KEYS
                     AND pg_input_is_valid(workflow_state, 'jsonb')
                THEN workflow_state::jsonb END AS state
    FROM active
), sources AS (
    SELECT tenant_id, form_id, record_id, missing_definition, cfg IS NULL AS invalid_config,
           cfg->>'domainCode' AS domain_code, state IS NULL AS invalid_state,
           state #>> '{variables,form_id}' AS old_form,
           state #>> '{variables,record_id}' AS old_record
    FROM parsed
)
SELECT tenant_id, count(*) AS open_instances,
       count(*) FILTER (WHERE missing_definition OR invalid_config) AS check_definition,
       count(*) FILTER (WHERE invalid_state) AS check_state,
       count(*) FILTER (WHERE record_id IS NULL) AS fallback_rows,
       count(*) FILTER (WHERE domain_code LIKE 'form-approval:%'
                         AND (record_id IS NULL OR old_form IS NULL OR old_record IS NULL
                              OR domain_code <> 'form-approval:' || old_form)) AS check_managed_source,
       count(*) FILTER (WHERE record_id IS NOT NULL AND domain_code LIKE 'form-approval:%'
                         AND (form_id::text IS DISTINCT FROM old_form
                              OR record_id::text IS DISTINCT FROM old_record)) AS managed_key_conflicts
FROM sources
GROUP BY tenant_id
ORDER BY tenant_id;

ROLLBACK;
