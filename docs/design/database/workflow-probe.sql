-- PostgreSQL 16 · 仅在独立的验证连接运行。全部对象为临时表，所有记录均为合成样本。
-- psql -X -v ON_ERROR_STOP=1 -f workflow-probe.sql
-- 检查候选集与索引，未模拟业务权限、真实并发或端到端延迟。
BEGIN;
SET LOCAL search_path = pg_temp, pg_catalog;
SET LOCAL statement_timeout = '30s';

CREATE TEMP TABLE probe_instances (
    id integer PRIMARY KEY,
    tenant_id integer NOT NULL,
    workflow_id integer NOT NULL,
    workflow_version integer,
    status varchar(50) NOT NULL,
    workflow_state text,
    form_id integer,
    record_id integer,
    CHECK (record_id IS NULL OR form_id IS NOT NULL)
) ON COMMIT DROP;
CREATE TEMP TABLE probe_approvals (
    id integer PRIMARY KEY,
    instance_id integer NOT NULL REFERENCES probe_instances(id)
) ON COMMIT DROP;
CREATE TEMP TABLE probe_definitions (
    id integer PRIMARY KEY, tenant_id integer, config text
) ON COMMIT DROP;
CREATE TEMP TABLE probe_versions (
    workflow_id integer, tenant_id integer, version integer, config text,
    PRIMARY KEY (workflow_id, version)
) ON COMMIT DROP;

-- 定义 1 已更新，在途审批必须仍使用原版本。定义 2 为普通流程，无版本行。
INSERT INTO probe_definitions VALUES
    (1,1,'{"domainCode":"form-approval:999"}'), (2,1,'{}'),
    (3,2,'{"domainCode":"form-approval:42"}'), (4,1,'{"domainCode":"form-approval:43"}');
INSERT INTO probe_versions VALUES (1,1,1,'{"domainCode":"form-approval:42"}');

-- 10 万行背景数据，目标单据另加边界样本。
INSERT INTO probe_instances
SELECT n, 1, 1, 1, CASE WHEN n % 5 = 0 THEN 'pending' ELSE 'approved' END,
       json_build_object('variables',json_build_object('form_id',42,'record_id',n+100))::text,
       42, n+100
FROM generate_series(1,100000) AS g(n);

INSERT INTO probe_instances (id,tenant_id,workflow_id,workflow_version,status,form_id,record_id,workflow_state)
SELECT b.*, json_build_object('variables',json_strip_nulls(
    json_build_object('form_id',b.form_id,'record_id',b.record_id)))::text
FROM (VALUES
    (100001,1,1,1,'pending',42,7),
    (100002,1,1,1,'in_progress',42,7),
    (100003,1,1,1,'approved',42,7),
    (100004,2,3,1,'pending',42,7),
    (100005,1,4,1,'pending',43,7),
    (100006,1,2,1,'pending',42,7),
    (100007,1,2,1,'pending',42,NULL),
    (100008,1,2,1,'pending',NULL,NULL),
    (100009,1,1,1,'rejected',42,7),
    (100010,1,1,1,'processing',42,7)
) AS b(id,tenant_id,workflow_id,workflow_version,status,form_id,record_id);
INSERT INTO probe_approvals SELECT id,id FROM probe_instances;
INSERT INTO probe_approvals VALUES (100011,100001);

CREATE INDEX probe_tenant_status_id ON probe_instances (tenant_id,status,id);
CREATE INDEX ix_workflow_instances_open_source ON probe_instances (tenant_id,form_id,record_id)
    WHERE status IN ('pending','in_progress');
CREATE INDEX ix_workflow_approvals_instance_id_id ON probe_approvals (instance_id,id);
ANALYZE probe_instances;
ANALYZE probe_approvals;
ANALYZE probe_definitions;
ANALYZE probe_versions;

-- 用 SQL 模拟旧服务循环的判定，作为测试样本的对照。这里只生成了合法 JSON。
CREATE TEMP VIEW probe_open AS
SELECT i.*, coalesce(v.config,d.config)::jsonb->>'domainCode' AS domain_code
FROM probe_instances i
JOIN probe_definitions d ON d.id=i.workflow_id AND d.tenant_id=i.tenant_id
LEFT JOIN probe_versions v ON v.tenant_id=i.tenant_id
    AND v.workflow_id=i.workflow_id AND v.version=i.workflow_version
WHERE i.status IN ('pending','in_progress');

DO $check$
DECLARE old_ids integer[];
DECLARE new_ids integer[];
BEGIN
    SELECT array_agg(id ORDER BY id) INTO old_ids FROM probe_open
    WHERE tenant_id=1 AND workflow_state::jsonb #>> '{variables,form_id}'='42'
      AND workflow_state::jsonb #>> '{variables,record_id}'='7' AND domain_code='form-approval:42';
    SELECT array_agg(id ORDER BY id) INTO new_ids FROM probe_open
    WHERE tenant_id=1 AND form_id=42 AND record_id=7 AND domain_code='form-approval:42';
    IF old_ids IS DISTINCT FROM ARRAY[100001,100002] OR new_ids IS DISTINCT FROM old_ids
       OR EXISTS (SELECT 1 FROM probe_open WHERE tenant_id=1 AND form_id=42 AND record_id=8)
       OR (SELECT count(*) FROM probe_open WHERE tenant_id=1 AND form_id=42 AND record_id=7) <> 3
       OR (SELECT array_agg(id ORDER BY id) FROM probe_approvals WHERE instance_id=100001)
          IS DISTINCT FROM ARRAY[100001,100011] THEN
        RAISE EXCEPTION '来源、流程版本、状态或待办顺序不符合预期';
    END IF;
    BEGIN
        INSERT INTO probe_instances VALUES (100012,1,1,1,'pending','{}',NULL,7);
        RAISE EXCEPTION '缺少表单 ID 的记录未被约束拒绝';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    RAISE NOTICE '通过，旧判定和新判定命中的实例均为 %', new_ids;
END
$check$;

SELECT count(*) AS tenant_open,
       count(*) FILTER (WHERE form_id=42 AND record_id=7) AS candidates,
       count(*) FILTER (WHERE form_id=42 AND record_id=7 AND domain_code='form-approval:42') AS protected
FROM probe_open WHERE tenant_id=1;

-- 绑定租户和来源值，保持两个受保护状态为常量，使通用计划能识别部分索引谓词。
SET LOCAL plan_cache_mode = force_generic_plan;
PREPARE mf_design_open(integer, integer, integer) AS
    SELECT id,domain_code FROM probe_open WHERE tenant_id=$1 AND form_id=$2 AND record_id=$3;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE mf_design_open(1,42,7);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE mf_design_open(1,42,8);
DEALLOCATE mf_design_open;
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF)
    SELECT id FROM probe_approvals WHERE instance_id=100001 ORDER BY id;

-- 状态也绑定参数时，对比同一通用计划在引入普通复合索引前后的访问路径。
-- 两种索引仅为对照，正式设计二选一。
PREPARE mf_design_bound(integer,integer,integer,varchar,varchar) AS
    SELECT id FROM probe_instances
    WHERE tenant_id=$1 AND form_id=$2 AND record_id=$3 AND status IN ($4,$5);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE mf_design_bound(1,42,7,'pending','in_progress');
CREATE INDEX ix_workflow_instances_source_status
    ON probe_instances (tenant_id,record_id,form_id,status);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE mf_design_bound(1,42,7,'pending','in_progress');
DEALLOCATE mf_design_bound;

-- 同一单据的第二个实例尚未回填。兼容查询也要保留无来源和仅表单的候选。
DROP INDEX ix_workflow_instances_open_source;
UPDATE probe_instances SET form_id=NULL, record_id=NULL WHERE id=100002;
ANALYZE probe_instances;
PREPARE mf_mixed(integer,integer,integer,varchar,varchar) AS
    SELECT id FROM probe_instances
    WHERE tenant_id=$1 AND form_id=$2 AND record_id=$3 AND status IN ($4,$5)
    UNION ALL
    SELECT id FROM probe_instances
    WHERE tenant_id=$1 AND record_id IS NULL AND workflow_state IS NOT NULL AND status IN ($4,$5);
EXPLAIN (ANALYZE, BUFFERS, TIMING OFF) EXECUTE mf_mixed(1,42,7,'pending','in_progress');
CREATE TEMP TABLE mixed_ids ON COMMIT DROP AS EXECUTE mf_mixed(1,42,7,'pending','in_progress');
DO $mixed$
DECLARE ids integer[];
BEGIN
    SELECT array_agg(m.id ORDER BY m.id) INTO ids
    FROM mixed_ids m JOIN probe_open o ON o.id=m.id
    WHERE o.domain_code='form-approval:42'
      AND o.workflow_state::jsonb #>> '{variables,form_id}'='42'
      AND o.workflow_state::jsonb #>> '{variables,record_id}'='7';
    IF (SELECT count(*) FROM mixed_ids) <> 5 OR ids IS DISTINCT FROM ARRAY[100001,100002] THEN
        RAISE EXCEPTION '历史来源兼容查询遗漏实例或改变了原有判定';
    END IF;
END
$mixed$;
DEALLOCATE mf_mixed;
ROLLBACK;
