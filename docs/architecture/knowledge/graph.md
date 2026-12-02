# 图谱集成（Neo4j）

更新日期：2026-12-01（Neo4j 部分以 0.3.22 草稿为基线，关系探索入口和读取范围按 0.3.27 草稿核对）

本文描述 Neo4j 在当前代码中的用法：连接配置、两套图模型、数据写入途径、查询接口、Neo4j 不可用时的行为，以及知识抽取结果如何进入图谱。
关系表中的本体对象与映射见[数据模型](../data-model.md)。在 Neo4j Browser 中查询的方法见 [Neo4j 入门](../../guides/knowledge/neo4j-beginner.md)。

## 1. 职责划分

- PostgreSQL（本地可用 SQLite）存储业务记录。Neo4j 是可选组件，用于主数据关联、知识证据和影响分析等查询。主数据图可由种子数据和同步接口重建。
- 前端经后端的 `/api/v1/graph`、`/api/v1/quality` 和 `/api/v1/ontology/timeline/{entity_id}` 等接口查询 Neo4j。数据中心的空间关系探索通过 `/api/v1/semantic-assets` 读取关系库中的对象记录。
- 知识库保存文档和证据，抽取结果审核后可以写入 Neo4j，见第 5 节。

## 2. 连接与配置

| 配置 | 默认值或位置 |
| --- | --- |
| `NEO4J_URI` | `bolt://localhost:7687`；Compose 中的后端使用 `bolt://neo4j:7687` |
| `NEO4J_USER` | `neo4j` |
| `NEO4J_PASSWORD` | 后端默认值写在 `backend/app/config.py` 与 `.env.example`；开发 Compose 的 Neo4j 初始密码由 `docker/docker-compose.yml` 的 `NEO4J_AUTH` 设定；`docker-compose.release.yml` 要求必须通过环境变量提供 |

`backend/app/database.py` 在导入时创建异步驱动 `neo4j_driver`，创建时不验证连接，第一次查询时才会发现服务不可用。没有安装 `neo4j` 包或驱动创建失败时，`neo4j_driver` 为 `None`，图谱功能整体禁用。`/api/v1/system/readiness` 不检查 Neo4j。

Compose 中的镜像为 `neo4j:5-community`，配置了 APOC 插件，但后端代码没有使用 APOC。端口分配：

| 场景 | 浏览器端口 7474 / Bolt 端口 7687 |
| --- | --- |
| `docker/docker-compose.yml`（开发） | 对所有地址开放 |
| 叠加 `docker/docker-compose.prod.yml` | 只绑定 `127.0.0.1` |
| `docker/docker-compose.release.yml` | 只绑定 `127.0.0.1`，端口可用 `NEO4J_HTTP_PORT`、`NEO4J_BOLT_PORT` 修改 |

## 3. 图模型

Neo4j 中同时存在两套互不连通的节点，它们的主键不同。

### 3.1 制造业主数据图

定义在 `backend/app/models/graph_models.py`，节点以关系表的行 ID 作为 `pg_id`：

- 节点标签（`NodeLabel`，15 个）：`Factory`、`Workshop`、`ProductionLine`、`Equipment`、`Sensor`、`Product`、`Material`、`SalesOrder`、`WorkOrder`、`Supplier`、`Customer`、`Warehouse`、`Inspection`、`Defect`、`Worker`。每个标签都有 `pg_id` 唯一约束。
- 关系类型（`RelType`，12 个）：`CONTAINS`、`PRODUCES`、`REQUIRES`、`SUPPLIES`、`INSPECTS`、`MAINTAINS`、`FEEDS`、`ASSIGNED_TO`、`STORED_IN`、`SHIPS_TO`、`FULFILLS`、`FOUND_IN`。
- `ENTITY_SCHEMAS` 为每个标签定义中文名、属性和允许的出边（原供已移除的 `/ontology/entities` 返回）。

`GraphService.build_from_seed` 从 `data/seed/*.json` 构建这张图。节点属性是种子记录去掉 `id` 后的全部字段，所以工单、销售订单节点只有 `order_no` 没有 `name`。实际创建的关系如下：

| 关系 | 方向 | 依据 |
| --- | --- | --- |
| `CONTAINS` | 工厂 → 车间 → 产线 → 设备 | 外键 `factory_id`、`workshop_id`、`line_id` |
| `FEEDS` | 设备 → 传感器 | `sensors.equipment_id` |
| `PRODUCES` | 销售订单 → 产品 | `sales_orders.product_id` |
| `ASSIGNED_TO` | 销售订单 → 客户；工单 → 产线；工人 → 工单 | 外键；工人按工单 ID 轮询分配 |
| `FULFILLS` | 工单 → 销售订单 | `work_orders.sales_order_id` |
| `FOUND_IN` | 缺陷 → 检验 | `defects.inspection_id` |
| `INSPECTS` | 检验 → 产品、物料或设备；工人 → 检验 | `inspections.target_type`、`inspector_id` |
| `SUPPLIES` | 供应商 → 物料 | 按顺序每个供应商分配 2 到 3 种物料，不是真实供货关系 |
| `MAINTAINS` | 工人 → 设备 | 角色含“维修”“维护”的工人各分配 3 台设备 |

`REQUIRES`、`STORED_IN`、`SHIPS_TO` 以及“产线 → 产品”的 `PRODUCES` 虽然有定义，但种子构建不会创建。`data/seed/` 中没有仓库数据，所以也不会有 `Warehouse` 节点。

节点和关系都用 `MERGE` 写入（`create_entity`、`create_relation` 模板）。节点按标签加 `pg_id` 匹配，关系按两端节点加关系类型匹配，重复构建或重复写入只更新属性，不会产生重复的节点和边。同一对节点之间同类型的关系只保留一条。

### 3.2 业务对象图

定义在 `backend/app/services/graph_service.py`，节点以稳定的字符串 `id` 为主键，用 `MERGE` 写入（`upsert_business_node`、`upsert_business_edge`）：

- 允许的标签（`BUSINESS_GRAPH_LABELS`，18 个）：`QualityEvent`、`Defect`、`InspectionBatch`、`MaterialBatch`、`Supplier`、`WorkOrder`、`Equipment`、`CustomerOrder`、`CAPA`、`KnowledgeCard`、`Operation`、`ProductBatch`、`InventoryLot`、`Sensor`、`TimeSeriesWindow`、`Material`、`Product`、`Customer`。
- 允许的关系（`BUSINESS_GRAPH_RELS`，18 个）：`HAS_DEFECT`、`FOUND_IN`、`INSPECTS`、`SUPPLIED_BY`、`USES_BATCH`、`USES_EQUIPMENT`、`AFFECTS_ORDER`、`TRIGGERS`、`EVIDENCE_FOR`、`RUNS_OPERATION`、`PRODUCES_BATCH`、`STORED_AS`、`REINSPECTS`、`MAY_CAUSE`、`MEASURED_BY`、`HAS_TS_ANOMALY`、`CORRELATES_WITH`、`RELATED_TO`。

不在白名单中的标签或关系会被拒绝。对象 ID 约定为“类型前缀加业务编号”的小写形式，例如 `quality-event-qe-20260521-001`、`material-batch-mb-7781`、`supplier-s-023`、`workorder-260521-017`、`equipment-smt-03`、`customer-order-so-8821`、`capa-072`。节点还会带上 `object_id`、`type`、`source_id`（原始编号）和 `source_system`。

这套图目前只由两个途径写入：质量演示同步（第 4 节）和知识抽取发布（第 5 节）。

## 4. 数据写入途径

| 途径 | 写入内容 | 触发方式 |
| --- | --- | --- |
| `scripts/seed_data.py` | 制造业主数据图（不含 `sensor_readings`、`spc_points`） | 手动运行，同时初始化 PostgreSQL；Neo4j 连接失败时跳过 |
| SQLite 演示启动 | 制造业主数据图 | `DATABASE_BACKEND=sqlite` 且 `ENABLE_MANUFACTURING_DEMO_SEED=1` 时每次启动都会构建，测试环境跳过 |
| `POST /api/v1/graph/sync/quality-demo` | 质量演示事件 `QE-20260521-001` 的 15 个对象、20 条关系，以及 2 张静态知识卡片和它们的 `EVIDENCE_FOR` 边 | 手动调用接口，前端没有调用入口；整体超时 8 秒 |
| `POST /api/v1/knowledge/extraction-jobs/{id}/commit-to-graph` | 抽取出的实体节点与 `RELATED_TO` 边 | 知识库页面“发布到图谱” |
| 旧版模型驱动数据接口（`api/model_driven_data.py`） | 记录增删改时同步创建、更新、删除对应节点 | 尽力同步，超时 3 秒 |

质量演示同步写入的关系包括：质量事件 `HAS_DEFECT` 缺陷、缺陷 `FOUND_IN` 检验批、检验批 `INSPECTS` 物料批次、物料批次 `SUPPLIED_BY` 供应商、工单 `USES_BATCH`/`USES_EQUIPMENT`/`AFFECTS_ORDER`/`RUNS_OPERATION`/`PRODUCES_BATCH`、产品批次 `AFFECTS_ORDER` 客户订单、质量事件 `TRIGGERS` CAPA、工序 `MAY_CAUSE` 缺陷、物料批次 `STORED_AS` 库存批、CAPA `REINSPECTS` 复检批、设备 `MEASURED_BY` 传感器、传感器 `HAS_TS_ANOMALY` 时序窗口、时序窗口 `CORRELATES_WITH` 工序与缺陷。映射表见 `backend/app/api/graph.py` 的 `QUALITY_EDGE_REL_MAP`。

## 5. 知识抽取发布与图谱资产

知识库的“发布到图谱”把抽取任务中的每个实体以其类型为标签写入业务对象图，节点 `id` 是抽取时生成的候选 ID（形如 `ent-xxxxxxxxxxxx`），并带上来源文档、证据位置、置信度和 `review_status`、`publish_status`。每条关系写为 `RELATED_TO` 边。每次写入超时 3 秒，任何一次失败都会让本次发布的图谱状态标记为 `degraded`，但对象关联和本体候选仍会写入关系库。完整流程见[知识库架构](knowledge-base.md#64-审核与发布)。

由于节点以候选 ID 为主键，发布结果不会与主数据图或质量演示图中的同名对象合并。

“图谱资产”接口（`/graph/assets/nodes`、`/assets/relationships`、`/assets/evidence`、`/assets/quality` 及详情）不查询 Neo4j，而是从进程内和 `knowledge_extraction_results` 中所有状态为 `committed` 的抽取任务重新组装节点、关系和证据，并给出低置信度、缺少证据、未绑定主数据的统计。因此即使 Neo4j 不可用，知识库页面的“图谱”视图仍能显示已发布的抽取结果。

## 6. 查询接口与 Neo4j 不可用时的行为

自 0.3.x 起，图谱接口不再在 Neo4j 不可用时返回模拟数据，而是返回明确的错误（`backend/app/core/production_errors.py`）：

- Neo4j 未配置、超时或查询失败：HTTP 503，`code` 为 `GRAPH_UNAVAILABLE`。
- 查询成功但没有数据：HTTP 409，`code` 为 `SEED_DATA_REQUIRED`。

| 接口 | 行为 |
| --- | --- |
| `GET /graph/stats` | 按节点标签和关系类型汇总 Neo4j 图。演示模式超时 0.8 秒，生产模式 5 秒 |
| `GET /graph/entity/{label}/{id}`、`/graph/entity/{label}/{id}/relationships`、`/graph/impact-analysis/{id}`、`/graph/trace/{id}`、`/graph/analytics/centrality` | 按 `pg_id` 查询，超时固定 5 秒 |
| `GET /graph/impact-analysis-by-object` | 按业务对象查询 1 到 3 跳子图（最多 120 个节点），超时演示模式 0.8 秒、生产模式 3 秒；见下文 |
| `GET /quality/events/{id}/impact` | 质量影响页面使用；见下文 |

`impact-analysis-by-object` 接受业务对象图或主数据图中的标签，并会同时尝试别名标签（例如 `MaterialBatch` 也查 `Material`，`CustomerOrder` 也查 `SalesOrder`，`QualityEvent` 也查 `Defect` 和 `Inspection`）。根节点按 `id`、`object_id`、`source_id`、`name`、`pg_id`、`sku` 任一字段匹配，遍历时排除 `VERSION_OF` 关系。返回体包含 `root`、`nodes`、`edges`、`summary` 和 `source: "neo4j"`。

`/quality/events/{id}/impact` 先以 `quality-event-<小写事件编号>` 为根查询 Neo4j（最多 5 跳、200 个节点，超时 5 秒）：

- 查到时返回图数据，`source` 为 `graph`。
- 查不到且事件来自数据库（编号形如 `QD-<缺陷ID>`）时返回 404。
- 查不到且是代码内置的演示事件（如 `QE-20260521-001`）时，返回内置的静态图，`source` 为 `backend-demo`。

`GET /quality/events` 只返回由当前租户的缺陷和检验记录生成的 `QD-` 事件，所以在没有执行质量演示同步的情况下，这些事件都查不到影响图。

其他使用 Neo4j 的位置：

- 设备健康详情（`api/maintenance.py`）尝试用邻居和影响分析补充位置路径、传感器数量和级联风险，失败时静默忽略。
- 实体时间旅行 `/ontology/timeline/{id}` 仅限管理员，按 `pg_id` 查询 `VERSION_OF` 版本节点；Neo4j 未配置或查询失败时返回 `GRAPH_UNAVAILABLE`，不再返回模拟记录。旧版 `/ontology/entities/*` 与 `/ontology/relations` 接口已移除，对象与关系建模统一使用 `/semantic-assets/ontology-*`。
- 质量追溯 `/quality/traceability/{id}` 为了保证租户隔离，在代码中直接跳过 Neo4j，只查关系库。
- `services/graph_fallback.py` 提供 `try_graph_then_db`（先图后库）和 `try_graph_or_mock`（图失败即报 503，名称中的 mock 参数已不再使用）。

## 7. 权限与租户

- 除实体时间旅行外，图谱接口只要求登录，没有管理员或角色校验。
- Neo4j 节点没有 `tenant_id`，影响分析、追溯和统计等接口读取的图数据未按租户过滤。
- 图谱资产接口汇总所有租户的已发布抽取任务，不按租户过滤。

## 8. 前端入口

| 入口 | 组件 | 使用的接口 |
| --- | --- | --- |
| 数据中心「对象与关系 → 关系探索」（`/data-center/objects?view=graph`） | `RelationshipTypeExplorer`、`RelationshipExplorer` | 读取已发布对象与关系，调用 `/semantic-assets/ontology-objects/{id}/records/search` 查起点，并用 `/semantic-assets/ontology-records/batch` 展开记录与关系 |
| 后台“质量影响与时间线”（`/admin/quality-impact`，标注为实验功能） | `pages/QualityImpact` | 先调 `impact-analysis-by-object`，失败时对质量事件再调 `/quality/events/{id}/impact`；选中节点时读取关联知识卡片 |
| 后台“图谱分析与追溯”（`/admin/graph-tools`） | `pages/BackendSettings` | 影响分析、追溯链、中心度 |
| 后台“实体时间旅行”（`/admin/entity-timeline`） | `pages/BackendSettings` | `/ontology/timeline/{id}`，图谱不可用时显示错误 |
| 知识库页面的“图谱”视图 | `KnowledgeGraphCenterV2` | `/graph/assets/*` |

### 8.1 关系探索的读取范围

空间图使用已发布并绑定业务表单的对象类型。后端按当前租户、表单查看权限、记录范围和字段权限读取数据。连线的匹配值和对象卡片附件也受这些权限约束。这个入口可在 Neo4j 不可用时使用。

条件查询以最多 30 条匹配记录为起点，最多读取 150 条记录、320 条记录关系，并按对象类型汇总。记录图也默认按类型汇总，可从侧栏选择实际记录或切换到逐条记录视图。「全部」有相同的记录和连线上限，单条记录起点模式最多展示 60 条记录和 120 条连线。达到上限或部分读取失败时，界面会提示结果不完整。管理员可在记录图建立或删除显式关联，系统按双方记录身份存储关联，同一对记录的手工关联和字段匹配会合并展示。查看和编辑步骤见[演示走查](../../guides/demo-walkthrough.md#51-查看和核对对象关系)。

## 9. 边界与未实现

- 从业务表批量或增量同步业务对象图（未实现）：业务对象图只有质量演示数据和知识发布数据，没有从 MES、ERP、QMS、WMS 读取并规范化对象 ID 的同步任务。
- 主数据别名与对象合并（未实现）：知识发布节点、主数据节点、业务对象节点之间没有按编码或别名合并的机制。
- 图谱租户隔离与按角色过滤（未实现）。
- 时序版本：`entity_timeline` 模板依赖 `VERSION_OF` 关系和 `EntityVersion` 节点，但当前没有任何代码写入这类数据（未实现）。
- 种子重建去重（未实现）：重复运行种子构建会产生重复关系，需要先清空图再重建。
