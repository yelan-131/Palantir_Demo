# 部署

更新日期：2026-12-01（对应代码版本 0.3.27 草稿，核对 Compose、迁移与验证命令）

本文按仓库中的 `docker/` 目录、两个 Dockerfile、`frontend/nginx.conf` 和 `AGENTS.md` 的部署约定编写。客户私有化部署（预构建镜像、离线包、Windows 脚本）见[私有化部署](private-deployment.md)。

## 1. 本地开发

不使用 Docker 时，先从仓库根目录按指南准备依赖和数据库，再在两个终端分别启动后端和前端。[后端开发指南](../development/backend.md) · [前端开发指南](../development/frontend.md)

```bash
# 终端 1
cd backend && python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
# 终端 2
cd frontend && npm run dev -- --host 127.0.0.1 --port 3000
```

Windows 下可用 `scripts/start-local-dev.cmd`、`scripts/run-backend-local.cmd`、`scripts/run-frontend-local.cmd`。Vite 依赖预构建失败时，可在 `frontend/` 内运行 `npm run build`，再用 `node local-static-server.mjs` 在本机 3000 端口提供静态页面，并将 `/api/` 转发到本机 8000 端口。

本地检查：

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/api/v1/system/readiness
curl -fsS http://127.0.0.1:8000/api/v1/release/current
curl -fsS http://127.0.0.1:8000/api/v1/productization/readiness
curl -I http://127.0.0.1:3000
```

## 2. Compose 文件

| 文件 | 用途 | 用法 |
| --- | --- | --- |
| `docker/docker-compose.yml` | 开发：后端 `Dockerfile.dev`（热重载）、前端 `Dockerfile.dev`（Vite），挂载源码 | 单独使用 |
| `docker/docker-compose.prod.yml` | 生产覆盖层：改用生产 Dockerfile，去掉源码挂载，端口收紧 | 与上一个文件叠加 |
| `docker/docker-compose.release.yml` | 私有化部署：从镜像仓库拉取预构建镜像，不在主机上构建 | 单独使用，配合 `.env` |
| `docker/docker-compose.external-sources.yml` | 6 个演示外部系统库（MES、ERP、QMS、WMS、SCM、CRM 的 PostgreSQL，端口 15432–15437） | 按需单独启动 |

生产服务器使用开发文件和生产覆盖层，从仓库根目录运行。Compose 需要支持覆盖层使用的 `!override`。初次部署空库按第 7 节先执行迁移。

```bash
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml up -d --build --remove-orphans
```

## 3. 服务与端口

| 服务 | 容器名 | 镜像或构建 | 开发端口 | 生产覆盖层端口 |
| --- | --- | --- | --- | --- |
| `frontend` | `manufoundry-frontend` | `frontend/Dockerfile`（Node 20 构建，nginx 提供静态文件） | `3000` | `80`，对外 |
| `backend` | `manufoundry-backend` | `backend/Dockerfile`（Python 3.11） | `8000` | `127.0.0.1:8000` |
| `postgres` | `manufoundry-postgres` | `postgres:16-alpine` | `5432` | `127.0.0.1:5432` |
| `neo4j` | `manufoundry-neo4j` | `neo4j:5-community`（带 APOC） | `7474`、`7687` | 仅绑定 `127.0.0.1` |

- 生产覆盖层对外发布前端的 80 端口。前端 nginx 把 `/api/` 转发到 `http://backend:8000/api/`，把 `/health` 转发到 `http://backend:8000/health`。页面路径在静态文件不存在时回退到 `index.html`。预构建镜像的宿主端口见[私有化部署](private-deployment.md#1-部署形态)。
- 审计日志的操作 IP 取自后端收到的当次请求。前端代理以实际连接地址覆盖 `X-Forwarded-For`。需要在容器部署中记录客户端地址时，在部署环境的 `FORWARDED_ALLOW_IPS` 中填入后端直接连接的可信代理地址，多个地址用逗号分隔。其默认值只信任 `127.0.0.1`。未受信的转发头会被忽略，此时记录直接连接的地址。外层还有负载均衡或 CDN 时，由入口按明确的代理地址名单恢复客户端地址。
- 后端镜像构建时会检查 `deepseek-harness-sdk` 与 `deepseek-harness-runtime-bin` 都是 `0.2.1rc2`，版本不符则构建失败。
- 表单附件挂载到 `/data/form_files`，知识原件挂载到 `/app/storage/knowledge_assets`。备份 `form_files`、`knowledge_assets`、`postgres_data` 和 `neo4j_data` 时保留描述和校验记录。**旧版首次加卷前按[原件导出与恢复](../design/database/storage.md)核对旧容器，再重建服务。**
- 生产覆盖层沿用 `docker-compose.yml` 中定义的 PostgreSQL 和 Neo4j 凭据。release 文件从部署环境读取 `POSTGRES_PASSWORD` 和 `NEO4J_PASSWORD`。
- 0.3.22 起不再包含 Redis。从旧版本升级的服务器上会残留 `manufoundry-redis` 容器，`up -d --remove-orphans` 会移除它，之后可按需删除 `redis_data` 数据卷。

## 4. 运行模式

生产覆盖层为后端设置：

```env
APP_MODE=production
DATABASE_BACKEND=postgresql
DEMO_AUTH_OPTIONAL=false
SECRET_KEY=${SECRET_KEY}          # 必须在服务器 .env 中提供，否则 compose 直接报错
APP_PUBLIC_URL=${APP_PUBLIC_URL:-http://111.229.172.100}
SMTP_HOST=${SMTP_HOST:-localhost}
```

生产模式启动时会校验 `SECRET_KEY` 至少 32 个字符且不使用默认弱值、禁用 `DEMO_AUTH_OPTIONAL`、`CORS_ORIGINS` 不含通配符，并要求提供 `SMTP_HOST`。生产环境禁用 SQLite 回退。生产模式关闭 `/docs`、`/redoc`、`/openapi.json`，读取 `/api/v1/system/metrics` 需要管理员令牌。

生产覆盖层继承开发文件中的固定 `CORS_ORIGINS` 列表。在 `.env` 中新增同名变量不会改变这个列表。前端走 nginx 同源代理时无需为它添加跨域来源。确实需要跨域访问时，在服务器的 Compose 覆盖配置中修改 `backend.environment.CORS_ORIGINS`。默认 `SMTP_HOST=localhost` 指后端容器本身，实际发送邀请和重置邮件时应配置容器可访问的 SMTP 服务。

AI 模型的地址与密钥既可以用环境变量提供，也可以由管理员在“AI 与平台设置”中保存（加密存储，优先于环境变量）。

## 5. 生产服务器

| 项 | 值 |
| --- | --- |
| SSH | `root@111.229.172.100`，使用已配置的私钥 |
| 项目目录 | `/root/Palantir_Demo` |
| 对外入口 | `http://111.229.172.100`（80 端口） |
| 后端 | 仅服务器本机可访问 `http://127.0.0.1:8000` |
| 服务器配置 | `/root/Palantir_Demo/.env`，只保存在服务器上，不提交到仓库 |

仓库中没有自动部署（CD）流程，更新服务器都是按下面的步骤手动完成。

## 6. 更新服务器

用户要求“更新服务器”“同步到服务器”时按以下流程执行（与 `AGENTS.md` 一致）：

1. 在本地提交并推送到 GitHub。
2. 将本地私钥路径填入 `DEPLOY_SSH_KEY`，使用 `ssh -i "$DEPLOY_SSH_KEY" root@111.229.172.100` 登录。
3. 更新代码，保留服务器本地的部署文件（如 `.env`），除非用户明确要求覆盖：

   ```bash
   cd /root/Palantir_Demo
   git status --short          # 先确认服务器本地改动
   git pull --ff-only
   ```

4. 重新构建并重启：

   ```bash
   docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml up -d --build --remove-orphans
   ```

5. 使用新版本后端镜像执行数据库迁移，并核对当前布局的目标版本。`public` 为 `0060`，`domains` 为 `0061` 或已启用[配置投影](../design/database/config-documents.md)的 `0062`。首次切换需要按[分域操作手册](../design/database/schema-migration.md)另行停写、迁移和授权。

   ```bash
   docker exec manufoundry-backend python -m scripts.upgrade_database
   docker exec manufoundry-backend alembic current
   docker exec manufoundry-backend alembic heads
   ```

6. 如果本次更新改了 `data/agent_registry/` 中的技能或工具定义，需要运行对应的注册或升级脚本，否则已有数据库不会变化（见[后端开发指南](../development/backend.md#8-ai-相关约定)）。
7. 按第 8 节验证。只有看到验证结果后，才能说部署成功。

## 7. 数据库初始化与演示数据

**空库迁移。** PostgreSQL 的表结构由 Alembic 创建。迁移 `0010_seed_super_admin` 从 `PALANTIR_SEED_ADMIN_PASSWORD` 读取初始密码并创建缺失的 `admin` 账号。首次部署先启动数据库服务、构建后端镜像，再用一次性容器执行迁移。以下命令在仓库根目录的 Bash 终端运行。

```bash
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml up -d --wait postgres neo4j
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml build backend
(
  printf '初始管理员密码: ' >&2
  IFS= read -rs PALANTIR_SEED_ADMIN_PASSWORD
  printf '\n' >&2
  export PALANTIR_SEED_ADMIN_PASSWORD
  docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml \
    run --rm --no-deps -e PALANTIR_SEED_ADMIN_PASSWORD backend python -m scripts.upgrade_database
)
```

迁移成功后，执行第 2 节的启动命令，再按第 8 节验证。密码仅在子 Shell 和迁移容器中使用。迁移保留已有账号的密码。

**警告：以下演示操作会清空数据或重置演示账号密码，只能用于专门的本地演示库。** `scripts/reseed_business_data.py` 会先提交 `TRUNCATE ... RESTART IDENTITY CASCADE`，清空种子数据表和依赖表，再分批提交导入。中途失败可能留下空表或部分数据。`scripts/seed_data.py` 会重置 `admin` 密码并创建使用固定弱密码的演示账号。

两个脚本依赖仓库中的 `backend/` 和 `data/seed/`。对已完成迁移的本地演示库，可从仓库根目录使用开发 Compose 的后端镜像临时挂载仓库，运行重灌脚本。

```bash
docker compose -f docker/docker-compose.yml \
  run --rm -v "$PWD:/repo" -w /repo backend python scripts/reseed_business_data.py
```

## 8. 验证

在本地或服务器上执行：

```bash
curl -I http://111.229.172.100
curl -fsS http://111.229.172.100/health                       # 期望 {"status":"healthy"}
curl -fsS http://111.229.172.100/api/v1/system/readiness
curl -fsS http://111.229.172.100/api/v1/release/current
curl -fsS http://111.229.172.100/api/v1/productization/readiness
```

`/health` 检查进程存活。`/api/v1/system/readiness` 使用 JSON 中的 `status` 报告就绪结果，即使返回 HTTP 200，也须查看正文是否为 `ready`。它会显示已应用的迁移版本，按当前布局核对目标版本。`/api/v1/release/current` 的 `version` 应与目标版本一致。

服务器本机可以进一步查看服务状态和日志。

```bash
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml ps
docker logs --tail 100 manufoundry-backend
docker logs --tail 100 manufoundry-frontend
```

访问受保护的接口需要登录令牌。公开端点和鉴权要求见 [API 参考](../development/api-reference.md)。

**SaaS 冒烟脚本。** `scripts/production_smoke.py` 读取就绪状态、用平台管理员登录、**真实创建**一个租户并发起一次租户导出，最后带令牌读取运行指标。默认 slug 为 `smoke-<秒级时间戳>`，默认域名为 `<slug>.local`。并发运行时需指定不同的 slug 和域名。检查后可在平台租户管理中处理这些租户。以下命令在 Bash 终端中读取凭据并运行脚本。

```bash
(
  printf '平台管理员账号: ' >&2
  IFS= read -r SMOKE_USERNAME
  printf '平台管理员密码: ' >&2
  IFS= read -rs SMOKE_PASSWORD
  printf '\n' >&2
  export SMOKE_USERNAME SMOKE_PASSWORD
  python scripts/production_smoke.py --base-url http://111.229.172.100
)
```

**部署前诊断。** 此命令面向 release Compose 预构建镜像的部署环境。脚本检查 `.env`、Compose 配置和本机端口，`--skip-runtime` 会跳过 HTTP 和容器内 Alembic 检查。

```bash
python scripts/doctor.py --env .env --compose docker/docker-compose.release.yml --skip-runtime
```

## 9. 回滚

```bash
cd /root/Palantir_Demo
git log --oneline -5
git switch --detach '<上一个正常的提交>'
docker compose --env-file .env -f docker/docker-compose.yml -f docker/docker-compose.prod.yml up -d --build
curl -fsS http://111.229.172.100/health
```

- 切换代码版本会保留已经执行的数据库迁移。回滚前先核对目标代码与当前数据库结构的兼容性，并备份数据。如需 `alembic downgrade`，应先在独立环境验证对应迁移和数据影响。
- 问题处理完后切回正常分支，避免服务器停留在游离提交上。

## 10. 部署注意事项

- 生效的 nginx 配置是 `frontend/nginx.conf`。
- 后端的 `/health` 在 `/api/v1` 之外，用于检查进程存活。数据库和迁移状态见 `/api/v1/system/readiness`。
- 跨域配置使用完整来源，包括协议和非默认端口。生产模式禁止通配符 `*`。
- 不要在仓库文件、脚本或工作流中写入生产管理员账号密码。
