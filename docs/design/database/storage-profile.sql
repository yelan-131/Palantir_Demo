-- psql -X -v tenant_id=3 -f docs/design/database/storage-profile.sql
-- Display counts and logical byte lengths only. No file name, content or account data.
\set ON_ERROR_STOP on
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL search_path = pg_catalog;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '60s';
SET LOCAL row_security = off;

-- Exactly one supported revision and a tenant that exists are required.
WITH installed AS (
    SELECT version_num IN ('0061_domain_schemas', '0062_config_documents') AS domains
    FROM public.alembic_version
    WHERE version_num IN ('0060_form_tenant_keys', '0061_domain_schemas', '0062_config_documents')
)
SELECT CASE WHEN domains THEN 'knowledge' ELSE 'public' END AS knowledge_schema,
       CASE WHEN domains THEN 'audit' ELSE 'public' END AS audit_schema,
       CASE WHEN domains THEN 'iam' ELSE 'public' END AS auth_schema
FROM installed
\gset
SELECT id AS checked_tenant FROM :"auth_schema".tenants
WHERE id = :'tenant_id'::int AND id > 0
\gset

SELECT :checked_tenant AS tenant_id, count(*) AS documents,
       count(*) FILTER (WHERE NULLIF(btrim(source_path),'') IS NOT NULL) AS original_references,
       coalesce(sum(octet_length(markdown_content)),0) AS markdown_bytes,
       coalesce(sum(octet_length(ocr_result::text)),0) AS ocr_json_bytes
FROM :"knowledge_schema".knowledge_documents WHERE tenant_id=:checked_tenant;

SELECT count(*) AS chunks, count(*) FILTER (WHERE embedding IS NOT NULL) AS embedding_references,
       coalesce(sum(octet_length(chunk_text)),0) AS text_bytes,
       coalesce(sum(octet_length(embedding::text)),0) AS embedding_json_bytes
FROM :"knowledge_schema".knowledge_chunks WHERE tenant_id=:checked_tenant;

-- A parent can have children outside its month. Check both sides before any archival.
SELECT date_trunc('month', e."timestamp") AS event_month, count(*) AS events,
       sum(coalesce(octet_length(e.old_values),0)::bigint + coalesce(octet_length(e.new_values),0)) AS change_bytes,
       count(*) FILTER (WHERE e.parent_event_id IS NOT NULL AND p.id IS NULL) AS unresolved_parent,
       count(*) FILTER (WHERE date_trunc('month', p."timestamp") <> date_trunc('month', e."timestamp")) AS cross_month
FROM :"audit_schema".audit_logs e
LEFT JOIN :"audit_schema".audit_logs p ON p.id=e.parent_event_id AND p.tenant_id=e.tenant_id
WHERE e.tenant_id=:checked_tenant
GROUP BY 1 ORDER BY 1;
ROLLBACK;
