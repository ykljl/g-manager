# 备份与恢复手册

## 备份边界

数据库保存台账、历史、名单版本、通知和证据索引。截图是受保护目录中的 PNG 文件。备份必须同时包含数据库与对应截图目录。独立保护生产环境的 `.env`，其中含后台令牌和数据库密码。浏览器配置含会话数据，应由 Windows 所有者单独处理，禁止复制进云端备份包。

## OCI 备份

在项目目录使用 Bash，开启 `umask 077`，选择用户授权的独立备份盘。下面用已有反向代理部署为例。备份过程临时停止后台，数据库继续运行。把备份目录定期复制到用户控制的加密存储。

```bash
set -e
umask 077
backup_dir="$HOME/g-manager-backups/$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$backup_dir"
compose() { docker compose -f compose.yaml -f compose.existing-proxy.yaml "$@"; }
compose stop api
trap 'compose up -d api' EXIT
compose exec -T db pg_dump -U gmanager -d gmanager -Fc > "$backup_dir/database.dump"
compose run --rm --no-deps -T --entrypoint tar api -C /var/lib/g-manager/evidence -czf - . > "$backup_dir/evidence.tar.gz"
(cd "$backup_dir" && sha256sum database.dump evidence.tar.gz > SHA256SUMS)
```

使用内置 Caddy 的部署可把函数定义改为 `docker compose --profile caddy "$@"`。证书卷隶属既有网关或 Compose 本身，可以按其运维方式另行备份。

## OCI 恢复演练

1. 在独立实例或隔离的 Compose 项目、数据库和证据卷中验证。确保 Docker 服务、PostgreSQL 主版本和代码版本匹配。
2. 用 `sha256sum -c SHA256SUMS` 检查备份后，启动空数据库。先执行 `pg_restore --list database.dump` 检查格式与表内容。
3. 将转储恢复到空数据库，并把截图恢复到对应空证据卷。

```bash
compose up -d db
compose exec -T db pg_restore --exit-on-error --no-owner -U gmanager -d gmanager < "$backup_dir/database.dump"
compose run --rm --no-deps -T --entrypoint tar api --no-same-owner -C /var/lib/g-manager/evidence -xzf - < "$backup_dir/evidence.tar.gz"
compose up -d api
```

4. 检查健康接口，登录抽查账号、历史和截图。确认目标重建可用后再执行正式切换。生产恢复前另外留存当前数据库和证据备份。

## Windows 本机

停止本机后台后，备份 `.local\g-manager.sqlite3` 和 `.local\evidence`。若 SQLite 仍有同名 `-wal` 或 `-shm` 附件，一同保留。将压缩包放入仅当前账号可读的目录。恢复时先保存当前版本，用同一代代码启动并跑迁移，检查账号和历史证据。生产云数据库和本机 SQLite 是独立环境。
