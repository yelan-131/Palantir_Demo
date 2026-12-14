# 私有化部署

更新日期：2026-12-01（对应代码版本 0.3.27 草稿，核对安装、迁移、诊断与回滚命令）

本文面向在客户或私有环境中安装、升级和回滚 ManuFoundry 的运维人员，覆盖预构建镜像的在线安装、离线安装、部署诊断、备份与回滚。开发环境和当前生产服务器的 Compose 用法见[部署](deployment.md)。

## 1. 部署形态

私有化部署使用预构建的后端和前端镜像，在单台 Docker 主机上用 Docker Compose 运行，不在目标主机上构建源码。支持以下方式：

- 在线安装：从镜像仓库（默认 `ghcr.io`）拉取镜像。
- 离线安装：从离线包中的镜像 tar 文件执行 `docker load`。
- Linux 使用 bash 脚本，Windows Server 或 Docker Desktop 使用 PowerShell 脚本。

当前版本不提供 Kubernetes 部署和集群高可用。

一次部署包含 `manufoundry-postgres`（PostgreSQL 16）、`manufoundry-neo4j`（Neo4j 5 社区版，配置启动时加载 APOC）、`manufoundry-backend` 和 `manufoundry-frontend`。PostgreSQL、Neo4j 和后端的宿主端口只绑定到 `127.0.0.1`。前端发布 `FRONTEND_PORT`（默认 80），转发到容器端口 80。默认持久化卷保存 PostgreSQL、Neo4j 和表单附件。知识库上传文件的独立备份见第 7 节。

## 2. 所需文件

部署主机需要 Docker、`docker compose` 和可用 `python` 命令启动的 Python 3。以下文件须保留仓库中的相对路径。本文的命令从这些文件所在目录的根目录执行。

| 文件 | 用途 |
| --- | --- |
| `docker/docker-compose.release.yml` | 私有化部署的 Compose 定义 |
| `.env.private.example` | 环境变量模板，复制为 `.env` 后填写 |
| `scripts/deploy-private.sh`、`scripts/deploy-private.ps1` | 安装与升级 |
| `scripts/rollback-private.sh`、`scripts/rollback-private.ps1` | 切换回指定镜像版本 |
| `scripts/doctor.py` | 部署前后的诊断（需要主机上有 Python 3） |

镜像名为 `${IMAGE_REGISTRY}/${IMAGE_NAMESPACE}/palantir-demo-backend:${IMAGE_TAG}` 和对应的 `palantir-demo-frontend`。仓库当前只有 `.github/workflows/ci.yml` 一个测试流水线，没有构建和推送这两个镜像、生成离线包或发布清单（`release-manifest.json`）的流水线（未实现）。镜像和离线包需要由发布方用 `backend/Dockerfile` 与 `frontend/Dockerfile` 另行构建并提供。

## 3. 配置 `.env`

在部署主机上把 `.env.private.example` 复制为 `.env`，替换所有占位值。`.env` 包含数据库密码和签名密钥，应只对运维人员可读，不要提交到版本库。

| 变量 | 说明 |
| --- | --- |
| `IMAGE_REGISTRY` | 镜像仓库地址，默认 `ghcr.io` |
| `IMAGE_NAMESPACE` | 镜像命名空间 |
| `IMAGE_TAG` | 要安装的镜像标签，格式由发布方决定（模板示例为 `0.3.5-a1b2c3d`） |
| `APP_PUBLIC_URL` | 用户访问前端的完整地址，用于邀请和密码重置邮件中的链接 |
| `CORS_ORIGINS` | 明确列出的前端来源，JSON 数组格式，不能包含 `*` |
| `SECRET_KEY` | JWT 签名密钥，至少 32 个字符，不能是模板占位值 |
| `POSTGRES_PASSWORD`、`NEO4J_PASSWORD` | 数据库密码 |
| `SMTP_HOST` 等 `SMTP_*` | 后端容器可访问的邮件服务，用于邀请和密码重置 |
| `FRONTEND_PORT`、`BACKEND_PORT` | 前端对外端口和后端本机端口 |
| `GHCR_USERNAME`、`GHCR_TOKEN` | 可选，仅在线安装且镜像为私有时需要 |

除上表外，还有两项要求需要特别注意：

- **`SMTP_HOST` 必须填写。** 后端镜像以 `APP_MODE=production` 运行，启动时会校验 `SECRET_KEY`、`CORS_ORIGINS` 和 `SMTP_HOST`。环境变量模板将 `SMTP_HOST` 留空，`doctor.py` 的静态检查也不会发现该项缺失。未填写时后端进程会退出。
- **全新安装需要 `PALANTIR_SEED_ADMIN_PASSWORD`。** 迁移 `0010` 创建缺失的 `admin` 账号时从该环境变量读取初始密码。按第 4 节传给一次性迁移容器。日常服务无需此密码。

默认部署跳过演示账号和制造业演示业务数据。空租户可以在「应用与菜单」点击「创建第一个应用」。[业务表单配置指南](../guides/low-code/business-form-guide.md#91-创建应用和菜单页面)

release Compose 向后端传入 `AI_PROVIDER`、`AI_BASE_URL`、`OPENAI_API_KEY` 和 `OPENAI_MODEL`。后端会将模板的默认提供方 `mock` 回退为 `glm`。要使用 AI 模型，在部署后通过「后台设置 → AI 与平台设置」或受支持的环境配置提供模型服务和凭据。

## 4. 在线安装

### 首次安装与空库迁移

准备第 3 节的 `.env`。使用私有镜像时先登录相应镜像仓库。在线安装执行下面三条命令，待 PostgreSQL 和 Neo4j 健康后再迁移。此前 Docker 主机上已导入全部镜像的离线安装，按第 5 节启动数据库后直接执行迁移。

```bash
python scripts/doctor.py --env .env --compose docker/docker-compose.release.yml --skip-runtime
docker compose --env-file .env -f docker/docker-compose.release.yml pull backend frontend
docker compose --env-file .env -f docker/docker-compose.release.yml up -d --wait postgres neo4j
```

Linux Bash 中读取密码并启动一次性迁移容器。

```bash
(
  printf '初始管理员密码: ' >&2
  IFS= read -rs PALANTIR_SEED_ADMIN_PASSWORD
  printf '\n' >&2
  export PALANTIR_SEED_ADMIN_PASSWORD
  docker compose --env-file .env -f docker/docker-compose.release.yml \
    run --rm --no-deps --pull never -e PALANTIR_SEED_ADMIN_PASSWORD migrate
)
```

Windows PowerShell 使用相同的 Compose 服务。

```powershell
$adminPassword = Read-Host '初始管理员密码' -AsSecureString
$env:PALANTIR_SEED_ADMIN_PASSWORD = [Net.NetworkCredential]::new('', $adminPassword).Password
try {
  docker compose --env-file .env -f docker/docker-compose.release.yml run --rm --no-deps --pull never -e PALANTIR_SEED_ADMIN_PASSWORD migrate
  if ($LASTEXITCODE -ne 0) { throw '数据库迁移失败' }
} finally {
  Remove-Item Env:PALANTIR_SEED_ADMIN_PASSWORD -ErrorAction SilentlyContinue
}
```

迁移成功后启动应用并按第 6 节验证。若已尝试用部署脚本初始化空库，且迁移因缺少初始密码失败，可以从这里的迁移步骤继续，现有数据库卷应保留。

```bash
docker compose --env-file .env -f docker/docker-compose.release.yml up -d --pull never backend frontend
python scripts/doctor.py --env .env --compose docker/docker-compose.release.yml --wait 60
```

最后使用新建的 `admin` 登录，修改初始密码，并按需开启多因素认证。

### 已有环境升级

先按第 7 节备份，查看[版本说明](../releases)中的升级要求，然后在 `.env` 更新 `IMAGE_TAG`。部署脚本会拉取应用镜像、执行静态诊断、等待数据库健康、运行一次性迁移任务、启动后端和前端，再执行部署后诊断。普通安装使用 `public` 并停在 `0060`。切换至 `domains` 前按[分域操作](../design/database/schema-migration.md)离线迁移并授权，再为后端设置 `APP_DB_USER` 和 `APP_DB_PASSWORD`。配置了 `GHCR_USERNAME` 和 `GHCR_TOKEN` 时，在线脚本会先登录 `ghcr.io`。

```bash
bash scripts/deploy-private.sh
```

```powershell
.\scripts\deploy-private.ps1
```

Bash 脚本支持 `--env <文件>` 和 `--compose <文件>`，PowerShell 对应 `-EnvFile` 和 `-ComposeFile`。Bash 遇到失败命令会退出。Windows PowerShell 可能在外部命令失败后继续执行，应核对迁移输出并按第 6 节再次验证。

## 5. 离线安装

离线包采用 zip 格式，内含可用 `docker load -i` 导入的 `*.tar` 镜像文件。主机需要具备与 release Compose 一致的后端、前端、`postgres:16-alpine` 和 `neo4j:5-community` 镜像。用 `docker compose --env-file .env -f docker/docker-compose.release.yml config --images` 核对所需的完整镜像名、仓库及标签。

Neo4j 的默认 `NEO4J_PLUGINS` 配置可能在启动时下载 APOC。完全断网时，先准备与 Neo4j 镜像版本匹配的本地 APOC 插件并关闭自动下载，再运行部署。对已有数据库可用下列脚本解包并升级。Linux 脚本需要 `unzip`。

```bash
bash scripts/deploy-private.sh --offline './palantir-demo-offline-<IMAGE_TAG>.zip'
```

```powershell
.\scripts\deploy-private.ps1 -Offline '.\palantir-demo-offline-<IMAGE_TAG>.zip'
```

脚本在离线模式跳过显式 `pull`，后续 `up` 仍按 Compose 的拉取策略运行。首次安装时先解包并逐个导入镜像，再用以下命令启动数据库，随后按第 4 节执行迁移和启动应用。完全断网的已有环境也可采用手动命令，加 `--pull never` 让缺少镜像时直接报错。

```bash
docker compose --env-file .env -f docker/docker-compose.release.yml up -d --pull never --wait postgres neo4j
```

## 6. 诊断

部署前后都可以运行诊断脚本：

```bash
python scripts/doctor.py --env .env --compose docker/docker-compose.release.yml
```

需要跳过 HTTP 和容器内 Alembic 检查时加 `--skip-runtime`，脚本仍会探测本机端口。需要等待 HTTP 健康检查时加 `--wait <秒数>`。

`doctor.py` 的检查内容如下：

- `docker` 和 `docker compose` 是否可用，Compose 配置能否解析。
- `.env` 中的必填项：`IMAGE_NAMESPACE`、`IMAGE_TAG`、`APP_PUBLIC_URL`、`CORS_ORIGINS`、`SECRET_KEY`、`POSTGRES_PASSWORD`、`NEO4J_PASSWORD`。`SECRET_KEY` 必须至少 32 位，且不能包含 `change-me` 或 `replace`。
- 前端、后端、PostgreSQL、Neo4j 端口是否在监听。这一项只做报告，不会判定失败。
- 运行时检查：后端 `http://127.0.0.1:<BACKEND_PORT>/health`，以及通过前端反向代理访问 `/api/v1/release/current`。
- 在一次性迁移容器运行 `alembic current`。按 `DATABASE_SCHEMA_MODE` 核对部署目标，`public` 对应 `0060`，`domains` 对应 `0061` 或已显式应用[配置投影](../design/database/config-documents.md)的 `0062`。

`doctor.py` 不校验 `SMTP_HOST` 和 `PALANTIR_SEED_ADMIN_PASSWORD`。后端容器启动失败时，用 `docker compose --env-file .env -f docker/docker-compose.release.yml ps -a` 和 `docker logs manufoundry-backend` 查找原因。部署后还应通过对外入口检查 `/api/v1/system/readiness` 的 JSON 正文和 `/api/v1/release/current` 的版本。若只有 `postgresRequired` 为 `false`，检查 release Compose 是否在 `services.backend.environment` 显式传入了 `DATABASE_BACKEND: postgresql`。仓库默认未设置该项，应用仍通过 PostgreSQL 运行，但就绪配置检查要求显式声明。

## 7. 备份

升级前必须备份数据库和数据卷。最小的 PostgreSQL 备份：

```bash
backup_file="backup-$(date +%Y%m%d%H%M).sql"
docker exec manufoundry-postgres sh -c 'exec pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > "$backup_file" &&
  test -s "$backup_file"
```

该命令读取容器内的 `POSTGRES_USER` 和 `POSTGRES_DB`。只有 `pg_dump` 成功且文件非空时才保留为可用备份。

备份 `form_files`、`knowledge_assets` 和 `neo4j_data` 卷，实际名称可能带 Compose 项目前缀。即使启用 S3 读取，仍须备份两个文件卷中的原件、描述与校验记录，并单独备份远程对象。

**从旧版首次增加知识卷时，先[导出旧容器原件并核验新卷](../design/database/storage.md)，再执行部署脚本。** 新卷挂载到 `/app/storage/knowledge_assets`，不会自动搬迁旧容器中的文件。保留旧数据库引用使用的绝对路径。

**警告：恢复操作会覆盖现有数据。** 先在独立环境演练数据库和数据卷的恢复并核对数据。正式恢复前停止 `backend` 和 `frontend`，避免恢复过程中有新写入。

## 8. 回滚

在线回滚脚本先将 `.env` 中的 `IMAGE_TAG` 改为目标值，再拉取应用镜像、重新启动 `backend` 和 `frontend` 并运行 `doctor.py --wait 60`。

Linux：

```bash
bash scripts/rollback-private.sh '<IMAGE_TAG>'
```

Windows PowerShell：

```powershell
.\scripts\rollback-private.ps1 -ImageTag '<IMAGE_TAG>'
```

bash 脚本同样支持 `--env` 和 `--compose`，PowerShell 脚本支持 `-EnvFile` 和 `-ComposeFile`。

使用回滚前需要了解以下限制：

- **镜像回滚会保留已应用的数据库迁移。** 回滚前核对目标镜像与当前数据库结构的兼容性。如需恢复旧结构和数据，按第 7 节准备并验证备份。
- 离线回滚先确认本机有目标标签的应用镜像，再编辑 `.env` 中的 `IMAGE_TAG`，使用以下命令。此前在线脚本若在拉取镜像时中断，应核对 `.env`，因为脚本在拉取前就写入目标标签。

  ```bash
  docker compose --env-file .env -f docker/docker-compose.release.yml up -d --pull never --no-deps backend frontend
  python scripts/doctor.py --env .env --compose docker/docker-compose.release.yml --wait 60
  ```

回滚完成后，可以在前端页头的“版本记录”或 `/api/v1/release/current` 中确认当前运行的版本。
