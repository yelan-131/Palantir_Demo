-- PostgreSQL 16，针对 0057 至 0060 及 public 单 Schema 基线。仅查结构与表单注册信息。
-- 独立连接执行 psql -X -v ON_ERROR_STOP=1 -f preflight.sql
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '15s';
SET LOCAL search_path = pg_catalog;

SELECT current_setting('server_version') AS pg_version, version_num AS revision
FROM public.alembic_version ORDER BY version_num;

-- 每个固定表只能分配一次。数据库运维对象单列，未知表不自动移动。
WITH domains(target, names) AS (VALUES
        ('iam', 'tenants tenant_domains tenant_invites tenant_exports users user_sessions org_units user_org_memberships roles user_roles role_permissions password_history password_reset_tokens oidc_states'),
        ('system', 'system_settings scheduled_jobs rules notifications'),
        ('studio', 'applications application_roles application_menus application_menu_nodes application_forms component_pages component_page_versions forms form_fields form_layouts form_actions form_permissions form_versions meta_models meta_fields meta_relations menu_items model_versions page_configs form_physical_tables form_physical_fields form_physical_migrations'),
        ('business', 'dynamic_records form_code_sequences factories workshops production_lines equipment sensors sensor_readings products materials bom process_routes sales_orders work_orders operations suppliers customers warehouses inventory shipments inspections defects spc_points capa workers'),
        ('workflow', 'workflow_bindings workflow_defs workflow_def_versions workflow_instances workflow_approvals'),
        ('ontology', 'ontology_objects ontology_fields ontology_relations ontology_object_sources ontology_source_properties ontology_record_metadata ontology_relation_rules ontology_links ontology_mappings ontology_mapping_layouts ontology_candidates ontology_versions ontology_publish_logs'),
        ('integration', 'data_sources data_source_metadata data_source_sync_status mapped_form_sync_bindings mapped_form_sync_runs pipelines pipeline_runs data_quality_rules'),
        ('analytics', 'analytics_shared_metrics analytics_shared_metric_versions reports report_snapshots'),
        ('knowledge', 'knowledge_documents knowledge_chunks knowledge_ingestion_jobs knowledge_extraction_results knowledge_object_links'),
        ('ai', 'ai_agent_skill_definitions ai_agent_tool_definitions ai_conversations ai_messages ai_agent_runs ai_drafts ai_tool_calls ai_memory_entries ai_confirmation_tokens'),
        ('audit', 'audit_logs')
), assigned AS (
    SELECT target, unnest(string_to_array(names,' ')) AS name FROM domains
), expected AS (
    SELECT name, min(target) AS target, count(*) AS slots FROM assigned GROUP BY name
), actual AS (
    SELECT tablename::text AS name FROM pg_tables WHERE schemaname='public'
), mapped AS (
    SELECT table_name AS name, count(*) AS registrations,
           bool_and(tenant_id IS NOT NULL AND
               (table_name ~ '^(business|analysis)_[a-z][a-z0-9_]*$'
                OR table_name ~ ('^t' || tenant_id || '_(business|analysis)_[a-z][a-z0-9_]*$'))
               AND octet_length(table_name) <= current_setting('max_identifier_length')::int) AS valid
    FROM public.forms
    WHERE storage_mode IN ('physical_table','business_table') AND nullif(table_name,'') IS NOT NULL
    GROUP BY table_name
), inventory AS (
    SELECT name, coalesce(e.target, CASE WHEN m.name IS NOT NULL THEN 'business' ELSE 'public' END) AS target,
           CASE
              WHEN e.slots > 1 OR (e.name IS NOT NULL AND m.name IS NOT NULL) THEN 'conflict'
              WHEN m.name IS NOT NULL AND (m.valid IS NOT TRUE OR m.registrations > 1) THEN 'review_mapping'
              WHEN a.name IS NULL THEN 'missing'
              WHEN e.name IS NOT NULL THEN 'fixed'
              WHEN m.name IS NOT NULL THEN 'form_table'
              WHEN name='alembic_version' THEN 'version'
              ELSE 'review_unassigned'
           END AS category
    FROM actual a FULL JOIN expected e USING(name) FULL JOIN mapped m USING(name)
)
SELECT target,category,count(*) AS tables,
       string_agg(name,', ' ORDER BY name) FILTER (WHERE category NOT IN ('fixed','form_table','version')) AS review
FROM inventory GROUP BY target,category ORDER BY target,category;

-- 统计注册状态。没有物理表名的物理模式、未知模式和空租户单独处理。
SELECT storage_mode,status,count(*) AS forms,
       count(*) FILTER (WHERE tenant_id IS NULL OR storage_mode IS NULL
             OR storage_mode NOT IN ('physical_table','business_table','dynamic')
             OR (storage_mode IN ('physical_table','business_table')) <> (nullif(table_name,'') IS NOT NULL)
       ) AS check_routing
FROM public.forms GROUP BY storage_mode,status ORDER BY storage_mode,status;

-- 检查每个已登记物理表的系统列和基础索引键序，缺表由上段报告。只输出结构问题。
WITH physical AS (
    SELECT DISTINCT c.oid, c.relname FROM pg_class c
    JOIN public.forms f ON f.table_name::text=c.relname::text
    WHERE c.relnamespace='public'::regnamespace AND c.relkind IN ('r','p')
      AND f.storage_mode IN ('physical_table','business_table')
), checks AS (
    SELECT p.relname,
        ARRAY(SELECT required FROM unnest(ARRAY['id','tenant_id','record_status','created_by',
                'updated_by','created_at','updated_at','deleted_at','source_dynamic_record_id']) required
              WHERE NOT EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid=p.oid
                  AND NOT a.attisdropped AND a.attnum>0 AND a.attname=required)) AS missing_columns,
        EXISTS(SELECT 1 FROM pg_index i
               WHERE i.indrelid=p.oid AND i.indisvalid AND i.indisready
                 AND i.indpred IS NULL AND i.indnkeyatts>=3
                 AND pg_get_indexdef(i.indexrelid,1,true)='tenant_id'
                 AND pg_get_indexdef(i.indexrelid,2,true)='deleted_at'
                 AND pg_get_indexdef(i.indexrelid,3,true)='id') AS has_base_keys
    FROM physical p
)
SELECT * FROM checks WHERE cardinality(missing_columns)>0 OR NOT has_base_keys ORDER BY relname;

-- 单列全局唯一键与租户复合唯一键需逐项确认，包含主键以外的唯一索引。
SELECT t.relname AS table_name, i.indexrelid::regclass AS index_name, co.conname AS constraint_name,
       pg_get_indexdef(i.indexrelid) AS definition
FROM pg_index i JOIN pg_class t ON t.oid=i.indrelid
LEFT JOIN pg_constraint co ON co.conindid=i.indexrelid AND co.conrelid=t.oid AND co.contype='u'
WHERE t.relnamespace='public'::regnamespace AND i.indisunique AND NOT i.indisprimary
      AND t.relname IN ('forms','applications','users','roles','system_settings','tenants',
      'knowledge_documents','knowledge_chunks','knowledge_ingestion_jobs','knowledge_extraction_results',
      'ai_messages','ai_tool_calls') ORDER BY 1,2;

-- 核对几组容易因安装历史产生差异的列和审批查询索引。
SELECT table_name,column_name,udt_name,is_nullable FROM information_schema.columns
WHERE table_schema='public' AND (table_name,column_name) IN (
    ('workflow_defs','config'),('workflow_def_versions','config'),
    ('workflow_instances','form_data'),('workflow_instances','workflow_state'),
    ('workflow_instances','form_id'),('workflow_instances','record_id'),
    ('forms','config'),('system_settings','value'),('tenants','config'),('tenants','limits'),
    ('form_versions','snapshot'),('component_pages','draft'),('dynamic_records','data')
) ORDER BY 1,2;
SELECT tablename,indexname,indexdef FROM pg_indexes
WHERE schemaname='public' AND tablename IN ('workflow_instances','workflow_approvals') ORDER BY 1,2;
ROLLBACK;
