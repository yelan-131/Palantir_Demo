# ManuFoundry

当前开发草稿为 [0.3.30 业务页面树状视图与记录详情](docs/releases/release-0.3.30.md)。树状视图支持自定义节点和按字段生成两种方式。

最近一次生产部署对应 [0.3.29](docs/releases/release-0.3.29.md)，日期为 2026-12-14。

0.3.27 增加空间关系探索、看板指标试算与租户开通记录。0.3.28 支持对象多来源表单，并完善身份管理和 AI 模型目录查询。

0.3.29 包含[审批来源索引及兼容迁移](docs/design/database/workflow.md)。现有 PostgreSQL 库升级至 `0058` 后先对照新旧来源，核对历史数据后再启用按单据查询。[旧库结构与表单租户升级](docs/design/database/tenant-upgrade.md)涵盖 `0059` 和 `0060`，支持不同租户使用相同表单编码。

[PostgreSQL 分域迁移与回退](docs/design/database/schema-migration.md)提供 11 个功能域的可选布局和独立建表账号。日常更新默认保留 `public`，停在 `0060`。切换到 `0061` 需要单独停写和授权。

[配置文档迁移与版本追溯](docs/design/database/config-documents.md)提供 `0062` 可选 JSONB 读取、原文核对及回退。已发布的独立业务表单可以[按表单启用明细子表](docs/design/database/detail-storage.md)，保留原数组并校验编辑版本。现有业务库未切换。

[表单附件与知识库原件](docs/design/database/storage.md)默认保留本地副本，可按租户复制到私有 MinIO 或 S3 兼容存储。旧版首次增加知识卷前，请先导出并核验原件，再重建容器。

[审计日志和历史版本](docs/design/database/audit-history.md)支持连续翻页、按租户和月份加密归档、离线核验与恢复。可单独盘点流程、表单和页面版本引用。现有审计表与历史版本完整保留。可按租户启用[冷热分层和定期归档](docs/design/database/retention.md)，单独设置冻结范围和到期复核时间。管理员可在[数据库运维中心](docs/design/database/operations-center.md)检查容量、分层、归档回执及异常，接入维护进程后可修改策略和发起任务。平台管理员还可查看[数据库健康与备份恢复](docs/design/database/health.md)，监控物理容量、慢查询、索引、连接池与阻塞，按需接入加密备份和隔离恢复服务。[持续监测与备份计划](docs/design/database/continuity.md)支持一周性能趋势、分级告警、每日备份、保留策略和异地副本取回。[数据库诊断和主备切换](docs/design/database/observability.md)涵盖 SQL 指纹、索引复核、容量预测、企业微信与钉钉、复制监测和独立双节点演练。[跨服务器 PostgreSQL 集群](docs/design/database/cluster.md)可独立部署，支持主站自动选主、写入口切换、异地复制及时间点恢复。

版本编号与发布流程见[版本策略](docs/operations/version-policy.md)，历次版本见[文档索引](docs/README.md#6-发布说明历史)。

ManuFoundry 是面向制造业的低代码数据工作台原型。用户可以搭建应用、表单、页面和菜单，在其中录入和审批业务数据，并结合知识库、对象图谱和 AI 助手完成查询与配置。项目仍在开发中，用于演示和产品探索，不建议直接用于商业生产。

## 功能

- **应用与页面**：应用库、应用菜单树、组件画布（业务列表、树状视图、筛选、指标、图表），页面与表单分别发布。
- **业务表单**：字段、布局、视图页签、默认值、计算、校验、编码规则、导入与附件；数据可存为 JSON 或物理表；发布后生成版本快照。
- **流程审批**：条件路由、会签、自动下发、统一待办；实例启动时固定流程版本。
- **分析看板**：数据集、共享指标库、可编辑看板与版本历史。
- **数据中心**：外部数据源、元数据扫描、数据管道、本体对象与映射、知识库（文档解析、分块检索、实体抽取）。
- **制造业演示模块**：运营总览、设备维护、质量分析与影响图谱、供应链风险。
- **身份与租户**：多租户、组织、角色、资源与字段级权限、会话管理、MFA、OIDC 单点登录、租户导出。
- **AI 助手**：基于 DeepSeek Harness，通过平台工具查询数据、生成表单与页面配置；写操作需要用户确认后才执行。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | React 18、TypeScript 5.7、Vite 6、React Router 7、Ant Design 5、Zustand、ECharts、Cytoscape、React Flow |
| 后端 | Python 3.11、FastAPI、SQLAlchemy 2（异步）、Alembic、Pydantic 2 |
| 数据 | PostgreSQL 16（本地可用 SQLite），Neo4j 5（可选） |
| AI | `deepseek-harness-sdk` / `deepseek-harness-runtime-bin` 0.2.1rc2 |
| 部署 | Docker Compose，nginx 提供前端并代理 `/api/` |
| 测试 | pytest、Node 内置测试运行器、TypeScript 检查；GitHub Actions CI |

## 目录

```text
backend/    FastAPI 应用、模型、迁移、服务、测试和验收脚本
frontend/   React 工作台界面与前端单元测试
data/       种子数据、AI 技能与工具注册表、演示知识资产、行业模板
docker/     Docker Compose 文件
docs/       架构、开发、运维、业务文档与发布说明
scripts/    种子数据、版本发布、部署诊断、冒烟测试、文档生成等脚本
.agent/     Agent 契约与技能、工具说明
```

## 快速开始

最快的方式是用 SQLite 启动后端，但这种方式没有登录账号。需要能登录的完整环境，请按[后端开发指南](docs/development/backend.md#22-方式二postgresql与服务器一致)使用 PostgreSQL。

```bash
# 数据库（仓库根目录）
docker compose -f docker/docker-compose.yml up -d postgres neo4j

# 后端
cd backend
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export PALANTIR_SEED_ADMIN_PASSWORD='<本地管理员密码>'
python -m scripts.upgrade_database
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

# 前端（另一个终端）
cd frontend
npm install
npm run dev
```

| 地址 | 用途 |
| --- | --- |
| `http://localhost:3000` | 前端，开发服务器把 `/api` 代理到 8000 端口 |
| `http://localhost:8000/docs` | 接口文档（仅演示模式） |
| `http://localhost:8000/health` | 后端健康检查 |

**账号。** 迁移只会用 `PALANTIR_SEED_ADMIN_PASSWORD` 创建 `admin`，仓库中没有默认密码。本地如需演示账号和制造业演示数据，可在仓库根目录运行 `python scripts/seed_data.py`；它会把 `admin` 密码设为 `admin123`，并创建密码为 `123456` 的演示账号，只能用于本地演示，不要在对外环境运行。

也可以用 Docker 启动整套开发环境：`docker compose -f docker/docker-compose.yml up -d --build`。

## 验证

从仓库根目录运行以下命令。后端测试使用已安装项目依赖的 Python 环境。

```bash
(cd backend && python -m pytest)
(cd frontend && node --test tests/*.test.cjs && npm run type-check && npm run build)
python scripts/docs/generate_api_reference.py --check    # 检查 API 参考是否与路由一致
```

CI（`.github/workflows/ci.yml`）在推送和 Pull Request 时运行后端测试、空库迁移与 PostgreSQL 并发测试、前端单元测试和构建，详见[测试说明](docs/operations/testing.md)。

## 部署

生产服务器使用 `docker/docker-compose.yml` 加 `docker/docker-compose.prod.yml`，对外只开放 80 端口，后端与数据库只绑定本机。更新流程、迁移、验证与回滚见[部署](docs/operations/deployment.md)；客户私有化部署见[私有化部署](docs/operations/private-deployment.md)。仓库中没有自动部署流程。

## 文档

从[文档索引](docs/README.md)开始阅读。常用入口：[架构总览](docs/architecture/overview.md)、[代码框架](docs/architecture/current-framework.md)、[数据模型](docs/architecture/data-model.md)、[API 参考](docs/development/api-reference.md)、[后端开发](docs/development/backend.md)、[前端开发](docs/development/frontend.md)。
