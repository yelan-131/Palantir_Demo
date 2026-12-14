# 表单附件、知识库原件与审计归档

2026-12-13 · [数据库设计](README.md) · [只读容量检查](storage-profile.sql) · [隔离验证](verification.md)

**旧版升级前先保护原件。** 旧版生产和 release 容器可能把知识库原件保存在容器可写层。重建容器会丢失这一层，挂载空卷也会遮住旧文件。先按第 2 节导出和核验。新部署默认使用本地持久卷，无须安装对象存储，也不会自动迁移原件。

## 1. 数据分别存在哪里

| 对象 | 数据库与权限 | 原件和恢复依据 |
| --- | --- | --- |
| 表单附件、图片、图纸 | 单据保留原有附件引用，下载经过表单或本体入口的访问检查 | `form_files` 挂到 `/data/form_files`。按租户、表单、字段名摘要及文件 ID 保存内容、同名 `.json` 描述和 `.mf.json` 校验记录 |
| 知识库上传、直接抽取 | `knowledge_documents` 继续存内部 `source_path`、正文、OCR 结果和授权。分块单独存表。`private` 文档限同租户所有者和管理员，其他范围继续按租户过滤 | `knowledge_assets` 挂到 `/app/storage/knowledge_assets`。新文件使用 `tenants/<租户 ID>/<随机 ID>` 和相邻校验记录。旧的扁平文件仅按数据库引用识别，无法确定归属时跳过 |
| 审计日志 | `audit_logs` 记录主从事件、执行来源、前后值与时间 | [按租户及主事件月份归档](audit-history.md)，保留跨月明细和在线原表 |

生产与 release 使用以上两个独立卷。开发 Compose 仍使用宿主机挂载。自定义部署应核对 `FORM_FILE_STORAGE_DIR` 和 `KNOWLEDGE_STORAGE_DIR`，原件路径必须与数据库旧引用一致。新镜像构建排除后端 `storage/`，新知识卷关闭镜像内容自动复制。

[文件服务](../../../backend/app/services/asset_storage.py)为新文件记录对象键、字节数、SHA-256 和远程核验状态。对象键由服务端生成，按租户及用途隔离，不包含上传原名。客户端下载前先把内容写到私有临时文件，完整校验后才发送。需要为并发下载预留临时磁盘。知识库解析和 OCR 仍会将单个文件读入内存。旧格式文件没有历史摘要，第一次复制前应与原始备份核对。新格式缺失校验记录时拒绝使用，须从备份补回记录。

## 2. 旧版首次增加知识卷

先暂停上传、解析、OCR 写入和相关后台任务，备份数据库与表单附件卷。核对当前容器挂载和实际目录。如已使用独立挂载，先确认新配置仍指向原副本。以下为旧容器内有原件、目标卷为空的 Bash 示例，在原 Compose 项目及目录下运行，保留既有项目名称和环境文件。生产覆盖层改用对应的两个 `-f` 参数。

```bash
set -euo pipefail
umask 077
compose=(docker compose --env-file .env -f docker/docker-compose.release.yml)
old="$("${compose[@]}" ps -q backend)"
test -n "$old"
backup="$(mktemp -d "$HOME/knowledge-backup.XXXXXXXX")"
docker exec "$old" tar -C /app/storage/knowledge_assets -cf - . | tar -C "$backup" -xf -
printf 'Backup directory: %s\n' "$backup"
```

核对旧容器与备份的文件数量、大小和摘要，将备份另存到受保护介质。目录不存在、为空或备份报错时先核对数据库中有路径的文档和实际旧目录。未确认前保留旧容器。准备包含本批配置的新镜像和 Compose 文件，沿用同一个项目名，在执行部署脚本或 `up` 重建服务之前，将备份只读挂入一次性后端容器。

```bash
"${compose[@]}" run --rm --no-deps -T -v "$backup:/import:ro" --entrypoint python backend - <<'PY'
from pathlib import Path
from hashlib import file_digest
import shutil, stat
src, dst = Path("/import"), Path("/app/storage/knowledge_assets")
def manifest(root):
    result = {}
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            continue
        if not stat.S_ISREG(mode):
            raise SystemExit("Unexpected entry in backup")
        with path.open("rb") as f:
            result[path.relative_to(root)] = file_digest(f, "sha256").hexdigest()
    return result
expected = manifest(src)
if not expected or any(dst.iterdir()):
    raise SystemExit("Expected nonempty backup and empty volume")
shutil.copytree(src, dst, dirs_exist_ok=True)
if manifest(dst) != expected:
    raise SystemExit("Verification failed")
print(len(expected), "files verified")
PY
```

复制会拒绝空备份、非普通文件和非空目标卷。中途失败时保留备份和目标，人工核对，不要清空后重试。核验成功后才重建应用。再次核对挂载、原件扫描结果和授权 OCR 读回。没有旧原件的全新安装可直接使用两个卷。

## 3. 可选的私有对象存储

| `ASSET_STORAGE_MODE` | 新写入 | 读取 |
| --- | --- | --- |
| `local`（默认） | 本地文件、描述及摘要 | 本地 |
| `mirror` | 同时保留本地和远程，回读核验后才成功 | 本地 |
| `s3` | 与 `mirror` 相同 | 有已核验镜像记录的文件读远程，历史未复制的文件仍读本地。远程内容损坏或不可用时直接报错 |

使用[环境模板](../../../.env.private.example)中的 `ASSET_S3_ENDPOINT`、`ASSET_S3_BUCKET`、`ASSET_S3_REGION`、`ASSET_S3_PREFIX`、`ASSET_S3_ACCESS_KEY` 和 `ASSET_S3_SECRET_KEY`。密钥由运行环境注入。生产端点使用 HTTPS。预先准备独立私有桶或前缀，允许应用读取和条件写入对象。需要支持 SigV4、路径式寻址、条件创建和 SHA-256 校验。先在隔离前缀验证服务兼容性。桶、端点和前缀由配置决定，切换它们后必须重新复制并核验，再切换读取。

**对象存储不能独立恢复整个系统。** 始终备份数据库、两个本地卷、描述文件、校验记录和远程对象。多副本部署仍需共享同一份本地目录及元数据。本批没有引入数据库迁移、远程删除、跨资源事务或自动清理。上传中断或响应丢失可能留下无引用文件。知识库入库发生异常时，尝试写入含摘要的 `.pending` 标记，不移动或删除原件、回执及远程对象。盘点按数据库快照确定归属。已提交文档仍可正常读取。未关联且标记和摘要核对通过的文件按 `pending_review` 单列，需人工核对事务结果，不能据此自动删除。无标记或内容损坏的未关联文件计入异常。

## 4. 分批核对、复制、恢复和回退

在后端工作目录使用与应用相同的路径和数据库布局。操作账号需能读取所选租户、表单和字段，核对知识库归属时需要检查其他租户的冲突路径。工具只读数据库。先固定备份时间并暂停所选范围的写入。以下编号仅供演练。

```bash
python -m scripts.manage_assets --tenant-id 3 --kind forms --form-id 17
python -m scripts.manage_assets --tenant-id 3 --kind knowledge
```

[管理工具](../../../backend/scripts/manage_assets.py)默认 `scan`。表单按登记字段和磁盘文件对盘点，包含已归档字段及可能未挂单的上传。没有逐条解析当前单据和历史快照。整组文件与描述同时缺失时，须借助既有备份清单发现缺口。知识库按路径引用核对，统计无原件引用、重复、跨租户冲突和新目录下未关联文件。未登记的旧扁平文件不推断归属。演示种子目录不纳入复制。为避免大小写、Unicode 和路径别名掩盖历史引用冲突，知识原件读回与盘点分批检查其他租户的路径。文档较多时应评估这一检查的耗时。

在仍使用本地读取时配置好远程参数。建议让新增文件先以 `mirror` 模式写入。对每个租户及表单分别运行以下步骤。将数组换成 `scope=(--tenant-id 3 --kind knowledge)` 可选中该租户的知识库。

```bash
scope=(--tenant-id 3 --kind forms --form-id 17)
python -m scripts.manage_assets "${scope[@]}" --action mirror
python -m scripts.manage_assets "${scope[@]}" --action mirror --apply
python -m scripts.manage_assets "${scope[@]}" --action verify
```

- 不带 `--apply` 的 `mirror` 只核对本地。执行复制时，相同内容可以重试，同键不同内容会报错。只有远程回读的字节数与摘要都匹配才写入已镜像标记。
- `verify` 对比本地、校验记录与远程内容。报告只输出范围、数量和字节数。核对 `assets`、`verified` 与备份清单。异常时退出码非零，部分文件可能已成功。空批次不能通过复制、远程核验和恢复。
- 按范围核对授权下载、跨租户拒绝、历史版本、OCR 增强和备份恢复，再将读取切换到 `s3`。模式开关作用于整个后端，只有已镜像文件会切读。

```bash
python -m scripts.manage_assets "${scope[@]}" --action restore
python -m scripts.manage_assets "${scope[@]}" --action restore --apply
python -m scripts.manage_assets "${scope[@]}" --action verify
```

恢复预览会下载并验证可用副本。执行时只补回已有镜像校验记录且本地缺失的原件，保留所有现存文件。若本地有损坏内容，先隔离和核对备份。若整个卷丢失，先恢复卷和元数据。回退前暂停写入、核对全部本地副本和数量，再将模式切回 `local`，重启应用并抽查读取。工具不会删除远程副本。

## 5. 容量与审计归档条件

在仓库根目录用只读账号执行。适用于 PostgreSQL `0060` 到 `0062`。

```bash
psql -X -v tenant_id=3 -f docs/design/database/storage-profile.sql
```

报告按租户统计文档、原件路径、正文、OCR、分块和向量的逻辑字节。审计部分按月统计事件数、前后值字节和跨月父子事件。逻辑字节不包含索引、压缩影响和实际文件大小。

容量统计按事件本身的时间分月。[审计归档工具](audit-history.md)按主事件月份打包，跨月明细会随主事件一起保存，因此两种统计口径的单月数量可能不同。归档后保留原表及业务依赖。[自动归档维护进程](retention.md)使用独立私有目录，按租户轮检冷副本。若以后按月分区，先验证现有单列主键、父事件自引用及按 ID 定位的兼容性。
