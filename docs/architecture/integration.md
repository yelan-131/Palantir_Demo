# 数据接入与连接器

更新日期：2026-12-01（数据资产入口、连接测试、扫描与同步核对至 0.3.27 草稿）

本文面向需要了解或扩展数据接入能力的开发者和实施人员，说明数据中心「数据资产」中的连接、扫描与同步行为，以及外部数据进入表单和流程的路径。接口的完整清单见 [API 参考](../development/api-reference.md)。

## 1. 现状概览

当前仓库没有独立的连接器执行层。原先位于 `backend/app/services/data_integration/` 的 MES、ERP、IoT、PLC 演示数据生成器已在 0.3.22 中删除，它们从未被任何路由、管线或脚本调用。真实可用的外部数据访问集中在以下几处：

| 能力 | 实现位置 | 状态 |
| --- | --- | --- |
| PostgreSQL 连接测试与表清单 | `backend/app/api/data_sources.py` 的 `test-config` | 真实连接 |
| 元数据扫描（表、字段、主外键、行数、样例） | `backend/app/services/metadata_scan_service.py` | PostgreSQL 真实扫描，其余类型见第 3 节 |
| HTTP JSON 接口读取 | `backend/app/services/form_option_sources.py` | 真实请求，只读 GET |
| 表单选项来自外部接口 | 同上 | 真实请求 |
| 流程自动任务向 API 或 Webhook 推送数据 | `backend/app/services/workflow_dispatch.py` | 真实请求 |
| 表单 CSV/XLSX 导入 | `backend/app/services/form_imports.py` | 真实导入 |
| PostgreSQL 已审核映射同步到表单 | `backend/app/services/mapped_form_sync.py` | 按绑定手动入表，记录实际执行回执 |
| 已登记数据库连接的列表测试、预览及通用同步 | `backend/app/api/data_sources.py` | 模拟，具体行为见第 3.2 节 |
| 「同步任务」中的管线运行 | `backend/app/api/pipeline.py` | 模拟，记录管线状态和演示处理条数 |
| 定时任务执行 | `backend/app/api/scheduler.py` | 只有任务登记，没有执行器（未实现） |

以下连接器类别目前都没有实现：ERP、MES、IoT、PLC 的生产级连接器，OPC UA、Modbus，MQTT、Kafka 等流式接入，SCADA、LIMS，以及 MySQL、SQL Server、Oracle 的真实连接。旧文档或界面中出现这些名称时，以本节为准。

## 2. 数据源登记

数据源保存在 `data_sources` 表中，按租户隔离，接口前缀为 `/api/v1/data-sources`。

后端识别的类型（`SUPPORTED_SOURCE_TYPES`）为 `postgresql`、`mysql`、`sqlserver`、`oracle`、`database`、`api`、`rest_api`、`mes`、`erp`、`qms`、`wms`、`crm`、`iot`、`plc`。保存时会规范化类型。类型无法识别且配置带有 `host` 或 `database` 时，按 `postgresql` 保存。保存 PostgreSQL 配置要求填写 `host`、`database` 和 `username`。

`api` 和 `rest_api` 类型只能由管理员创建、修改和查看，配置必须是不含用户名密码的 HTTP(S) 地址，请求方法只能是 `GET`，认证信息放在 `headers` 中。

校验后的配置以 JSON 文本写入 `connection_config`。列表返回用于展示的连接地址，详情接口返回完整连接配置，数据库密码以明文存储。因此登记数据源时应使用只读账号。

数据库不可用时，数据源列表和详情接口会返回内置的模拟数据，并在响应中带 `source: fallback` 标记。

## 3. 连接测试与元数据扫描

### 3.1 新建连接时的测试

`POST /api/v1/data-sources/test-config` 仅限管理员，按类型处理：

- `api`、`rest_api`：通过 `form_option_sources` 真实请求接口并解析 JSON。
- `postgresql`、`mysql`、`sqlserver`、`oracle`：共用 psycopg2 接入，实际支持 PostgreSQL。连通后返回指定 schema 下按名称排序的前 12 张表及各表行数。
- 其他类型：直接返回模拟的成功结果。

### 3.2 已登记数据源的操作

针对已登记数据源的操作中，只有部分是真实实现：

- 测试连接（`/{id}/test`）：已登记的 `api`、`rest_api` 会真实请求并解析响应。其余类型的成功结果使用固定演示值（延迟 45 ms、1250 条记录）。
- 同步（`/{id}/sync`）：只把状态改为 `syncing` 并更新最后同步时间，不读取任何数据。
- 映射同步（`/{id}/mapped-form-sync`）：按已审核字段映射读取 PostgreSQL，并在同一事务中新增或更新业务表单记录。响应包含实际读入、新增、更新和无变化条数。
- 同步绑定（`/{id}/mapped-form-sync-bindings`）：保存来源表、对象和目标表单。通过 `POST /{id}/mapped-form-sync-bindings/{binding_id}/runs` 执行读写，通过同路径的 `GET` 查询回执。运行失败时回滚本次表单写入，并尝试保存失败回执。连接管理的「最近入表」显示最近一次成功回执的完成时间。
- 通用同步状态（`/{id}/status`）：返回数据源状态和 `last_sync`，处理条数及进度使用固定演示值（1250、100%）。
- 预览（`/{id}/preview`）：`api`、`rest_api` 向管理员返回真实数据。其他类型返回模拟行。
- 元数据扫描（`/{id}/metadata-scan`）及扫描状态（`/{id}/sync-status`）：启动扫描、读取扫描进度与结果，支持按来源读取已采集的元数据和样例，见下文。

### 3.3 元数据扫描

数据源接口 `/{id}/metadata-scan` 和持久化外部数据源的语义资产扫描接口共用 `scan_data_source_metadata`。管理员在「数据中心 → 数据资产 → 资产目录」选中连接，点击「扫描元数据」。连接向导的「保存连接」只登记连接。扫描结果写入 `data_source_metadata`，扫描状态写入 `data_source_sync_status`，供资产目录与字段映射读取。

| 类型 | 扫描方式 |
| --- | --- |
| `postgresql`、`database` | 使用 PostgreSQL 驱动读取表、字段、主外键、行数和样例行。可指定 `selected_tables`，未写 schema 时默认 `public` |
| 其余外部来源配置中有 `metadata_tables` 或 `declared_tables` | 使用声明的表结构 |
| `mysql`、`sqlserver`、`oracle` | 只能使用手工提供的表清单，否则报错 |
| `api`、`rest_api` | 根据配置中的 OpenAPI 文档或 `endpoints` 生成 |
| `mes`、`erp`、`qms`、`wms`、`crm`、`iot`、`plc` | 按模板生成占位表，不连接真实系统 |
| `internal_form`、`internal_workflow` | 读取 `internal_data_assets` 中登记的站内资产 |

数据分级为 `restricted` 时不采集样例行。`internal_data_assets.register_internal_asset` 目前没有调用方，站内表单和流程不会自动登记为内部资产。

## 4. 数据中心界面

「数据中心 → 数据资产」（`/data-center/assets`）包含三个页签，定义在 `frontend/src/config/dataCenter.ts`。

| 页签 | 查询参数 | 用途 |
| --- | --- | --- |
| 资产目录 | `view=data` | 管理员扫描外部数据源，查看表、字段及已采集样例，进入字段映射或为选中的 PostgreSQL 表配置同步绑定 |
| 连接管理 | `view=connections` | 管理已登记连接，管理员可为 PostgreSQL 连接配置同步绑定并执行入表 |
| 同步任务 | `view=pipelines` | 管理管线配置、触发模拟运行并查看模拟结果 |

在“连接管理”中，管理员使用“新建 PostgreSQL 连接”打开“接入数据源”向导（`frontend/src/pages/DataSource/ConnectionWizard.tsx`），步骤为“连接 / 采集范围 / 治理使用”：

1. 连接：只有 PostgreSQL 可选，MySQL、SQL Server、Oracle、REST API、Excel/CSV、OPC UA 标为“待开发”。填写连接信息后必须先“测试连接”并读出表清单，才能进入下一步。
2. 采集范围：选择采集内容（表结构、字段画像、样例数据、全量数据、增量数据）、采集方式（仅元数据扫描、定时批量同步、增量同步、CDC）、频率和纳入资产目录的表。其中只有元数据扫描是真实执行的；批量、增量同步和 CDC 只作为配置保存。
3. 治理使用：填写业务域、负责人、数据分级，以及是否允许 AI、对象建模和图谱使用，最后点击「保存连接」。然后到「资产目录」执行「扫描元数据」。

「新建 PostgreSQL 连接」的下拉菜单另有「其他数据源」，非管理员看到的是「新建数据源」。其他类型的可选项与后端实际支持情况见第 1、2 节。列表的「同步任务」按钮打开管线页签，PostgreSQL 行的「同步绑定」打开实际入表面板。

「同步任务」页签顶部标明「当前为模拟运行，运行记录不代表源数据已同步。」运行管线会更新管线状态并保存模拟运行记录。正常连接数据库时，记录中的处理条数由随机数生成。

“日常任务”（`/scheduler`）页面可以增删改查定时任务，数据保存在 `scheduled_jobs` 表中。手动触发只写入日志，系统中没有按 cron 表达式执行任务的调度器（未实现）。

## 5. 外部数据进入业务的现有路径

外部数据可通过以下路径进入资产目录、表单和流程。

- **表单选项来源。** 状态为 `active` 或 `connected` 的 `api`、`rest_api` 数据源可以作为表单选择控件的「外部接口」选项来源。请求默认拒绝内网地址，管理员可以在数据源配置中用 `allow_private_network` 放开。
- **表单批量导入。** 业务列表的“批量导入”支持 CSV 和 XLSX，单个文件不超过 5 MB、500 行、100 列，导入前需要预览并确认列映射，写入时与手工录入使用相同的校验和权限规则。
- **流程数据下发。** 流程中的“自动任务”节点可以把表单字段映射后推送到站内另一张表单（创建草稿）、外部 API 或 Webhook。推送在流程经过节点后异步执行，使用 `POST` 并携带幂等键，不跟随重定向，失败后可在流程实例的下发记录中重试。
- **元数据进入资产目录。** 扫描完成后，表结构、字段和采集到的样例显示在「资产目录」。点击「前往字段映射」进入「对象与关系 → 模型设计 → 字段映射」，可配置来源字段和对象属性，在「候选审核」中确认外部字段映射。
- **已审核映射同步到业务表单。** 管理员打开「同步绑定」，选择已扫描的 PostgreSQL 来源表、已发布对象和已发布且无需提交审批的目标表单。来源表必须有唯一一个主键列，目标字段须启用无条件单字段唯一规则并发布。对象已配置记录绑定时，目标必须是其来源表单，来源主键须映射到该对象的记录主键。点击「保存绑定」可复用配置，也可直接点击「同步入表」保存后执行。同步按主键新增或更新记录，相同值跳过。默认读取整表，超过 500 条时需填写「源主键值」同步指定行。完成后在「最近入表记录」查看读取、新增、更新、无变化条数或失败原因。
- **从对象浏览查看真实记录和关系。** 在「对象与关系 → 对象浏览 → 实例配置」中，为已发布对象配置该表单、主键和属性映射，再为已发布关系指定来源属性和目标对象主键。浏览按来源表单的记录与字段权限返回实例。关系两端可互相跳转。例如 QMS 缺陷按工单号匹配到 MES 工单，工单也可以反向找到多个缺陷。

## 6. 外部数据源演示环境

仓库提供了一套模拟外部系统的 PostgreSQL 环境，用于演示连接和元数据扫描：

- `docker/docker-compose.external-sources.yml` 启动 6 个 PostgreSQL 实例（MES、ERP、QMS、WMS、SCM、CRM），本机端口为 15432 到 15437。
- `scripts/create_demo_source_databases.py` 在指定实例中创建演示库、表、数据和只读角色，支持 `--host`、`--port`、`--user`、`--password` 和 `--only`。只读角色的密码是脚本中的常量，只能用于本地演示。
- `scripts/start_isolated_demo_sources.ps1` 在 Windows 上启动隔离的演示数据源。
- `scripts/register_demo_external_sources.py` 调用后端接口登记这些数据源并触发扫描（支持 `--api-base`、`--isolated`、`--no-scan` 等参数）。该脚本发送请求时不带登录令牌，而当前所有数据源接口都要求登录，因此直接运行会得到 401；需要先补充认证后才能使用。在补充之前，可以用管理员账号在“接入数据源”向导中手工登记。

## 7. 扩展连接器时的约束

新增真实连接器时，应遵守以下约束：

- 不要把连接凭据写入提交的文件；凭据应来自环境变量或加密存储。
- 把外部系统视为不可靠：每次同步都需要超时、重试、状态和错误记录。
- 原始数据与规范化后的记录分开保存，所有业务数据都通过明确的映射步骤进入表单或对象。
- 不要根据外部数据自动创建物理表；物理表只由表单引擎创建（见[表单引擎](low-code/forms.md)）。
- 同步操作应当幂等，重复运行不能产生重复记录。
- 新连接器应当替换第 3.2 节中对应类型的模拟分支，同时保持连接测试、扫描、同步状态的接口形态不变，避免前端再次区分真假结果。
