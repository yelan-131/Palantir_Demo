-- PostgreSQL 16，独立验证连接执行 psql -X -v ON_ERROR_STOP=1 -f version-index-probe.sql
-- 只访问临时表。比较实际行数、排序和 local 缓冲区，单次耗时受缓存影响。
BEGIN;
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL statement_timeout = '30s';
SET LOCAL plan_cache_mode = force_generic_plan;

-- 复现 0021 的主键、唯一约束和两个单列索引。8 个租户，2048 个全局表单 ID。
-- 42 有长发布历史，43 的末次为 active 且有更新的草稿，44 尚未发布。
CREATE TEMP TABLE probe_form_versions (
    id integer PRIMARY KEY, tenant_id integer, form_id integer NOT NULL,
    version integer NOT NULL, status varchar(50) NOT NULL, snapshot json NOT NULL,
    impact_report json, published_by integer, published_at timestamp,
    created_at timestamp, updated_at timestamp,
    CONSTRAINT uq_form_versions_form_version UNIQUE (form_id, version)
) ON COMMIT DROP;
INSERT INTO pg_temp.probe_form_versions
SELECT (v - 1) * 2048 + f, (f - 1) % 8 + 1, f, v,
       CASE WHEN f = 44 OR (f = 43 AND v > 29) THEN 'draft'
            WHEN f = 43 AND v = 29 THEN 'active' ELSE 'published' END,
       json_build_object('form', f, 'version', v, 'label', repeat('a', 256)),
       '{}', 1, now(), now(), now()
FROM generate_series(1, 512) AS versions(v)
CROSS JOIN generate_series(1, 2048) AS forms(f)
WHERE v <= 32 OR f = 42;
CREATE INDEX ix_form_versions_form_id ON pg_temp.probe_form_versions (form_id);
CREATE INDEX ix_form_versions_tenant_id ON pg_temp.probe_form_versions (tenant_id);
ANALYZE pg_temp.probe_form_versions;

-- 1. form_runtime._latest_form_version。保留状态和 LIMIT 绑定，检验通用计划。
PREPARE probe_latest(integer,integer,varchar,varchar,integer) AS
    SELECT * FROM pg_temp.probe_form_versions
    WHERE tenant_id = $1 AND form_id = $2 AND status IN ($3, $4)
    ORDER BY version DESC, id DESC LIMIT $5;
-- (form_id,version) 唯一且非空，另测去掉第二排序键后现有索引的表现。
PREPARE probe_latest_unique(integer,integer,varchar,varchar,integer) AS
    SELECT * FROM pg_temp.probe_form_versions
    WHERE tenant_id = $1 AND form_id = $2 AND status IN ($3, $4)
    ORDER BY version DESC LIMIT $5;

SELECT '1a 原查询，现有索引' AS scenario;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_latest(2,42,'published','active',1);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_latest(3,43,'published','active',1);
SELECT '1b 只按版本号排序，现有索引' AS scenario;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_latest_unique(2,42,'published','active',1);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_latest_unique(3,43,'published','active',1);
CREATE TEMP TABLE probe_old ON COMMIT DROP AS EXECUTE probe_latest(3,43,'published','active',1);
CREATE TEMP TABLE probe_short ON COMMIT DROP AS EXECUTE probe_latest_unique(3,43,'published','active',1);
DEALLOCATE probe_latest_unique;

-- 增加普通索引使两个排序键均可反向扫描。CREATE INDEX 后 PostgreSQL 自动重新规划。
CREATE INDEX ix_form_versions_tenant_form_version_id
    ON pg_temp.probe_form_versions (tenant_id, form_id, version, id);
SELECT '1c 原查询，增加复合索引' AS scenario,
       pg_relation_size('pg_temp.ix_form_versions_tenant_form_version_id'::regclass) AS index_bytes;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_latest(2,42,'published','active',1);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_latest(3,43,'published','active',1);
CREATE TEMP TABLE probe_new ON COMMIT DROP AS EXECUTE probe_latest(3,43,'published','active',1);
CREATE TEMP TABLE probe_unpublished ON COMMIT DROP AS EXECUTE probe_latest(4,44,'published','active',1);
CREATE TEMP TABLE probe_other ON COMMIT DROP AS EXECUTE probe_latest(2,43,'published','active',1);
DEALLOCATE probe_latest;
DO $forms$
BEGIN
    IF (SELECT version FROM pg_temp.probe_old) IS DISTINCT FROM 29
       OR (SELECT id FROM pg_temp.probe_old) IS DISTINCT FROM (SELECT id FROM pg_temp.probe_short)
       OR (SELECT id FROM pg_temp.probe_old) IS DISTINCT FROM (SELECT id FROM pg_temp.probe_new)
       OR EXISTS (SELECT FROM pg_temp.probe_unpublished)
       OR EXISTS (SELECT FROM pg_temp.probe_other) THEN
        RAISE EXCEPTION '最新发布版本或租户边界不符合预期';
    END IF;
END
$forms$;

-- 2. workflow_views._configs_for_instances。复现 0037 基线，512 个流程各 128 个版本。
CREATE TEMP TABLE probe_workflow_def_versions (
    id integer PRIMARY KEY, tenant_id integer, workflow_id integer NOT NULL,
    version integer NOT NULL, config text NOT NULL, form_config text,
    status varchar(50) NOT NULL, published_by integer, published_at timestamp,
    created_at timestamp, updated_at timestamp,
    CONSTRAINT uq_workflow_def_versions_workflow_version UNIQUE (workflow_id, version)
) ON COMMIT DROP;
INSERT INTO pg_temp.probe_workflow_def_versions
SELECT (v - 1) * 512 + w, (w - 1) % 8 + 1, w, v,
       json_build_object('version', v, 'label', repeat('b', 256))::text,
       NULL, 'published', 1, now(), now(), now()
FROM generate_series(1, 128) AS versions(v)
CROSS JOIN generate_series(1, 512) AS workflows(w);
CREATE INDEX ix_workflow_def_versions_workflow_id ON pg_temp.probe_workflow_def_versions (workflow_id);
CREATE INDEX ix_workflow_def_versions_tenant_id ON pg_temp.probe_workflow_def_versions (tenant_id);
ANALYZE pg_temp.probe_workflow_def_versions;

-- 包含同一流程的两个版本、缺失版本和错误租户。原查询还需在应用层过滤。
PREPARE probe_history(integer,integer,integer,integer,integer) AS
    SELECT * FROM pg_temp.probe_workflow_def_versions
    WHERE tenant_id IN ($1) AND workflow_id IN ($2,$3,$4,$5);
PREPARE probe_pinned(integer,integer,integer,integer,integer,integer,
                     integer,integer,integer,integer,integer,integer,integer,integer,integer) AS
    SELECT * FROM pg_temp.probe_workflow_def_versions
    WHERE (tenant_id, workflow_id, version) IN
          (($1,$2,$3), ($4,$5,$6), ($7,$8,$9), ($10,$11,$12), ($13,$14,$15));
SELECT '2a 按租户和流程取全部历史' AS scenario;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_history(2,42,50,58,43);
SELECT '2b 按实例固定的三元组取版本，沿用原唯一索引' AS scenario;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF)
    EXECUTE probe_pinned(2,42,1, 2,42,128, 2,50,64, 2,58,129, 2,43,1);
CREATE TEMP TABLE probe_matches ON COMMIT DROP AS
    EXECUTE probe_pinned(2,42,1, 2,42,128, 2,50,64, 2,58,129, 2,43,1);
DEALLOCATE probe_history;
DEALLOCATE probe_pinned;
DO $workflows$
BEGIN
    IF (SELECT array_agg(id ORDER BY id) FROM pg_temp.probe_matches)
       IS DISTINCT FROM ARRAY[42, 63 * 512 + 50, 127 * 512 + 42] THEN
        RAISE EXCEPTION '流程版本筛选结果不符合预期';
    END IF;
END
$workflows$;

-- 3. component_page_definitions 按已发布版本精确读取，复现 0039 基线。
CREATE TEMP TABLE probe_component_page_versions (
    id integer PRIMARY KEY, tenant_id integer NOT NULL, page_id integer NOT NULL,
    version integer NOT NULL, definition json NOT NULL, published_by integer,
    created_at timestamp NOT NULL, updated_at timestamp NOT NULL,
    CONSTRAINT uq_component_page_version UNIQUE (page_id, version)
) ON COMMIT DROP;
INSERT INTO pg_temp.probe_component_page_versions
SELECT id, tenant_id, form_id, version, snapshot, published_by, created_at, updated_at
FROM pg_temp.probe_form_versions;
CREATE INDEX ix_component_page_versions_page_id ON pg_temp.probe_component_page_versions (page_id);
CREATE INDEX ix_component_page_versions_tenant_id ON pg_temp.probe_component_page_versions (tenant_id);
ANALYZE pg_temp.probe_component_page_versions;
PREPARE probe_page(integer,integer,integer) AS
    SELECT * FROM pg_temp.probe_component_page_versions
    WHERE tenant_id = $1 AND page_id = $2 AND version = $3;
SELECT '3 页面精确版本，沿用原唯一索引' AS scenario;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE probe_page(2,42,16);
DEALLOCATE probe_page;
ROLLBACK;
