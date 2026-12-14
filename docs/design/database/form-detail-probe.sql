-- PostgreSQL 16，使用独立验证连接执行 psql -X -v ON_ERROR_STOP=1 -f form-detail-probe.sql
-- 全部数据为合成样本。用同一临时主表验证两个租户的同号单据。
BEGIN;
SET LOCAL search_path = pg_catalog, pg_temp;
SET LOCAL statement_timeout = '30s';

CREATE TEMP TABLE probe_purchase (
    id integer PRIMARY KEY, tenant_id integer NOT NULL, code text NOT NULL,
    original jsonb NOT NULL, total numeric(16,2) NOT NULL,
    row_version integer NOT NULL DEFAULT 1, deleted_at timestamptz,
    UNIQUE (tenant_id, id), UNIQUE (tenant_id, code)
) ON COMMIT DROP;
CREATE TEMP TABLE probe_purchase__d42 (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id integer NOT NULL, parent_id integer NOT NULL,
    line_no integer NOT NULL CHECK (line_no > 0), item text NOT NULL,
    qty integer NOT NULL CHECK (qty > 0), price numeric(12,2) NOT NULL CHECK (price >= 0),
    created_at timestamptz NOT NULL DEFAULT now(), deleted_at timestamptz,
    FOREIGN KEY (tenant_id, parent_id) REFERENCES pg_temp.probe_purchase (tenant_id, id) ON DELETE RESTRICT
) ON COMMIT DROP;
CREATE INDEX ON pg_temp.probe_purchase__d42 (tenant_id, parent_id);
CREATE UNIQUE INDEX ON pg_temp.probe_purchase__d42 (tenant_id, parent_id, line_no) WHERE deleted_at IS NULL;

INSERT INTO pg_temp.probe_purchase (id, tenant_id, code, original, total, deleted_at) VALUES
    (10, 3, 'PO-1', '[{"item":"Z","qty":2,"price":12.50},{"item":"A","qty":3,"price":0.10}]', 25.30, NULL),
    (11, 3, 'PO-2', '[]', 0, NULL),
    (12, 3, 'PO-3', '[{"item":"B","qty":1,"price":2.00}]', 2, now()),
    (20, 4, 'PO-1', '[{"item":"C","qty":1,"price":6.80}]', 6.80, NULL);

-- 迁移时保留已删主单的历史数据。读取时只组装有效主单和有效明细。
INSERT INTO pg_temp.probe_purchase__d42 (tenant_id, parent_id, line_no, item, qty, price)
SELECT p.tenant_id, p.id, x.pos, x.val->>'item', (x.val->>'qty')::integer, (x.val->>'price')::numeric
FROM pg_temp.probe_purchase p CROSS JOIN LATERAL jsonb_array_elements(p.original) WITH ORDINALITY x(val, pos);
CREATE TEMP VIEW probe_purchase_live AS
SELECT p.tenant_id, p.id, p.code, p.row_version,
       COALESCE(sum(d.qty * d.price), 0) AS amount,
       COALESCE(jsonb_agg(jsonb_build_object('item', d.item, 'qty', d.qty, 'price', d.price)
           ORDER BY d.line_no) FILTER (WHERE d.id IS NOT NULL), '[]') AS items,
       COALESCE(jsonb_agg(d.id ORDER BY d.line_no) FILTER (WHERE d.id IS NOT NULL), '[]') AS line_ids
FROM pg_temp.probe_purchase p LEFT JOIN pg_temp.probe_purchase__d42 d
  ON d.tenant_id = p.tenant_id AND d.parent_id = p.id AND d.deleted_at IS NULL
WHERE p.deleted_at IS NULL GROUP BY p.id, p.tenant_id, p.code, p.row_version;

DO $check$
BEGIN
    IF (SELECT count(*) FROM pg_temp.probe_purchase__d42) <> 4
       OR (SELECT count(*) FROM pg_temp.probe_purchase_live) <> 3
       OR EXISTS (SELECT FROM pg_temp.probe_purchase p LEFT JOIN pg_temp.probe_purchase_live v USING (tenant_id, id)
                  WHERE p.deleted_at IS NULL AND (p.original IS DISTINCT FROM v.items OR p.total IS DISTINCT FROM v.amount))
    THEN RAISE EXCEPTION '明细回组、金额或主单软删除检查失败'; END IF;
    BEGIN
        INSERT INTO pg_temp.probe_purchase__d42 (tenant_id, parent_id, line_no, item, qty, price)
        VALUES (4, 10, 3, 'X', 1, 1);
        RAISE EXCEPTION '跨租户明细未被拒绝';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;
    BEGIN
        INSERT INTO pg_temp.probe_purchase__d42 (tenant_id, parent_id, line_no, item, qty, price)
        VALUES (3, 10, 0, 'X', 1, 1);
        RAISE EXCEPTION '非正行号未被拒绝';
    EXCEPTION WHEN check_violation THEN NULL;
    END;
    BEGIN
        DELETE FROM pg_temp.probe_purchase WHERE tenant_id = 3 AND id = 10;
        RAISE EXCEPTION '仍有明细的主单被物理删除';
    EXCEPTION WHEN foreign_key_violation THEN NULL;
    END;

    -- 异常块是子事务。先修改主从数据，再制造行号冲突，验证两次更新一并回滚。
    BEGIN
        UPDATE pg_temp.probe_purchase SET total = 99, row_version = 2 WHERE tenant_id = 3 AND id = 10;
        UPDATE pg_temp.probe_purchase__d42 SET qty = 99 WHERE tenant_id = 3 AND parent_id = 10 AND line_no = 1;
        INSERT INTO pg_temp.probe_purchase__d42 (tenant_id, parent_id, line_no, item, qty, price)
        VALUES (3, 10, 2, 'X', 1, 1);
        RAISE EXCEPTION '重复有效行号未被拒绝';
    EXCEPTION WHEN unique_violation THEN NULL;
    END;
    IF NOT EXISTS (SELECT FROM pg_temp.probe_purchase p JOIN pg_temp.probe_purchase_live v USING (tenant_id, id)
                   WHERE p.tenant_id = 3 AND p.id = 10 AND p.total = 25.30 AND p.row_version = 1
                     AND v.amount = p.total AND v.items = p.original)
    THEN RAISE EXCEPTION '写入失败后残留部分更新'; END IF;
END
$check$;

-- 冻结提交时的金额、明细和稳定行 ID。审批结束后，允许软删旧行并复用行号。
SELECT id FROM pg_temp.probe_purchase WHERE tenant_id = 3 AND id = 10 AND row_version = 1 FOR UPDATE;
CREATE TEMP TABLE probe_approval ON COMMIT DROP AS
SELECT to_jsonb(v) AS form_data FROM pg_temp.probe_purchase_live v WHERE tenant_id = 3 AND id = 10;
UPDATE pg_temp.probe_purchase__d42 SET deleted_at = now() WHERE tenant_id = 3 AND parent_id = 10 AND line_no = 2;
INSERT INTO pg_temp.probe_purchase__d42 (tenant_id, parent_id, line_no, item, qty, price)
VALUES (3, 10, 2, 'M', 1, 2.50);
UPDATE pg_temp.probe_purchase p SET total = v.amount, row_version = p.row_version + 1
FROM pg_temp.probe_purchase_live v WHERE p.tenant_id = 3 AND p.id = 10 AND p.row_version = 1
  AND v.tenant_id = p.tenant_id AND v.id = p.id;

DO $check$
BEGIN
    IF NOT EXISTS (
        SELECT FROM pg_temp.probe_purchase p JOIN pg_temp.probe_purchase_live v USING (tenant_id, id)
        CROSS JOIN pg_temp.probe_approval a JOIN pg_temp.probe_purchase__d42 d
          ON d.id = (a.form_data #>> '{line_ids,1}')::bigint AND d.deleted_at IS NOT NULL
        WHERE p.tenant_id = 3 AND p.id = 10 AND p.total = 27.50 AND v.amount = p.total AND v.row_version = 2
          AND d.tenant_id = p.tenant_id AND d.parent_id = p.id AND d.line_no = 2
          AND v.items = '[{"item":"Z","qty":2,"price":12.50},{"item":"M","qty":1,"price":2.50}]'::jsonb
          AND a.form_data->'items' = p.original AND (a.form_data->>'amount')::numeric = 25.30
          AND (a.form_data->>'row_version')::integer = 1
          AND a.form_data #> '{line_ids,0}' = v.line_ids->0 AND a.form_data #> '{line_ids,1}' <> v.line_ids->1
    ) THEN RAISE EXCEPTION '软删复用、稳定行 ID、主单合计或历史审批快照检查失败'; END IF;
    IF NOT EXISTS (SELECT FROM pg_temp.probe_purchase_live WHERE tenant_id = 4 AND id = 20 AND amount = 6.80)
    THEN RAISE EXCEPTION '其他租户的同号单据受到影响'; END IF;
    RAISE NOTICE '采购主从表合成样本检查通过';
END
$check$;
ROLLBACK;
