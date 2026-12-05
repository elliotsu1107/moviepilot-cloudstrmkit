# moviepilot-cloudstrmkit

**CloudStrmKit** —— 飞牛影视（fnOS / 飞牛影视）专用的 MoviePilot 插件：**整理完成 → 生成 115 网盘 STRM → 飞牛媒体库实时刷新 → 播放 302 直连 115**。

## 解决什么问题

- 现有商业方案功能冗余且收费，302 代理层对本场景（只有飞牛影视 + 115 + qB）没必要。
- 旧方案生成 STRM 依赖手动/凌晨定时任务，整理完成的影片不能立即可见可播。
- 现成开源插件（如 P115StrmHelper）面向 Emby 生态，功能全集但体量大、依赖重、GPL 传染，且未针对飞牛刷新做定向适配。

## 目标链路

```
qB 下载完成 → MoviePilot 整理并上传 115（本地保留做种）
    → 插件监听整理完成事件，生成 .strm（内容为路径式签名 302 地址）
    → 调飞牛影视 API 刷新媒体库
    → 飞牛各端播放时请求插件 /play → 302 到 115 直链（NAS 只出 KB 级响应）
```

## 项目目录与部署副本

本项目采用“本地开发 + NAS 部署副本”双目录：

| 角色 | 路径 | 说明 |
|---|---|---|
| 本地项目（Git 仓库） | `<本地项目根>` | 唯一开发目录，与 GitHub 仓库一致 |
| 部署副本（MP 读取） | `<部署副本目录>` | 即 NAS 宿主 `<NAS插件目录>/moviepilot-cloudstrmkit`；仅作为 MoviePilot 的本地插件仓，不是项目主目录，映射可能变动 |

### MoviePilot Compose 配置

给 MP 容器增加一条挂载和两个环境变量（改动前备份原文件）：

```yaml
    volumes:
      - /path/to/moviepilot/plugins-src:/plugins-src
    environment:
      - PLUGIN_LOCAL_REPO_PATHS=/plugins-src/moviepilot-cloudstrmkit
      - PLUGIN_AUTO_RELOAD=true
```

### 开发工作流

1. 在 `<本地项目根>` 修改代码并提交 Git
2. 运行同步脚本，把本地项目镜像到部署副本（部署目录不在脚本里硬编码，用参数或环境变量指定）：

   Windows（robocopy）：

   ```powershell
   $env:CLOUDSTRMKIT_DEPLOY_DIR = '\\NAS\share\moviepilot\plugins-src\moviepilot-cloudstrmkit'
   powershell -ExecutionPolicy Bypass -File scripts\sync-to-nas.ps1
   # 或：... -Target '\\NAS\share\...\moviepilot-cloudstrmkit'
   ```

   Linux / macOS（rsync）：

   ```bash
   # 方式一：本地或已挂载目录（SMB/NFS 挂载点、同机目录）
   CLOUDSTRMKIT_DEPLOY_DIR=/path/to/plugins-src ./scripts/sync-to-nas.sh

   # 方式二：SSH 远端（地址/端口/账号全部通过环境变量传入）
   CLOUDSTRMKIT_DEPLOY_HOST=<NAS地址> \
   CLOUDSTRMKIT_DEPLOY_PATH=/path/to/plugins-src \
   CLOUDSTRMKIT_DEPLOY_PORT=<SSH端口> \
   CLOUDSTRMKIT_DEPLOY_USER=<用户名> \
   ./scripts/sync-to-nas.sh

   # 加 -n 仅演练（dry-run），不写入任何文件
   ```

3. MP → 插件 → 插件市场 → 本地插件 → 安装/同步 CloudStrmKit
4. 需要时在插件详情页点「重新加载」

> **版本号规则**：仅改文档/脚本时无需升版本；改插件运行代码（`plugins.v3/cloudstrmkit/`）必须同时递增 `package.v3.json` 的 `version` 与 `__init__.py` 的 `plugin_version`，否则安装不生效。
>
> 部署副本随时可丢弃重建：删掉 NAS 目录后重新执行同步脚本即可，项目数据以本地 Git 仓库为准。

## 运行模式

| 模式 | `base_url` | 适用 | 说明 |
|---|---|---|---|
| A 公网直连（推荐，有公网时） | 公网域名（MP 反代入口） | 有公网 IPv4/IPv6 | 局域网/外网客户端直接请求，无需反代飞牛 |
| B 无公网降级 | 内网 MP 地址 | 公网 IP 被回收 | STRM 写内网地址；局域网直连；外网经 FN ID 时由飞牛服务端在内网解析并 302（需实测确认） |

注意：**FN Connect 不支持代理 MoviePilot 这类第三方/Docker 端口**，只代理飞牛已注册服务。因此无公网时不能靠 FN ID 直接反代 MP；模式 B 的原理是让解析发生在内网侧。若公网仅回收 IPv4 而保留 IPv6，优先继续用模式 A（AAAA 记录）。

模式切换：改 `base_url` → 执行「全量重写 STRM」，无需重新整理。

## 目录规划（STRM 落点）

原则：**容器内路径固定、宿主路径可配**。插件写文件用容器内 `/strm_test`（默认），飞牛刷新用配置的宿主路径（`strm_root_fnos`）。这样以后换目录只改挂载和配置，代码不动。

### 推荐目录

| 项 | 建议 |
|---|---|
| 宿主 STRM 根 | 独立媒体目录（如 `/path/to/strm`），不要放在 MP 的 `config` 目录内，也不要放在下载目录内 |
| 容器内 STRM 根 | 插件 `strm_root_local` 默认 `/strm_test`；生产可配为独立挂载点（如 `/strm`），换目录时改挂载与配置即可 |
| 飞牛媒体库 | 直接指向宿主 STRM 根 |
| 目录层级 | 与 115 路径保持一致，不要多级嵌套过深（路径映射难维护） |

### 目录结构（与 115 路径一致）

```
/path/to/strm/            # 宿主 STRM 根 → 容器内 /strm_test
├── movie/电影/华语电影/<影片>/<影片>.strm
├── movie/电影/外语电影/<影片>/<影片>.strm
└── tv/电视剧/国产剧/<剧名>/Season 1/<集>.strm
```

### 挂载与配置对应

```yaml
# docker-compose（MP 容器）
volumes:
  - /path/to/strm:/strm_test
```

| 插件配置 | 值 |
|---|---|
| `strm_root_local` | `/strm_test` |
| `strm_root_fnos` | `/path/to/strm` |
| `path_mappings` | `/movie => /strm_test/movie`<br>`/tv => /strm_test/tv` |

### 测试隔离与切换策略

开发期与验收期采用“双目录、双媒体库”隔离，避免影响正在使用的旧方案：

| 阶段 | 旧目录/旧媒体库 | 新目录/新媒体库 | 插件行为 |
|---|---|---|---|
| 阶段 1：开发与验证 | 保留，飞牛影视照常使用 | 独立测试目录 + 飞牛新建测试媒体库 | 只写入新目录，不碰旧目录 |
| 阶段 2：验收通过 | 停用旧方案 | 切换为正式目录 | 迁移旧 STRM，或由插件「全量重新生成」新一版 STRM |
| 阶段 3：收尾 | 删除旧方案软件与旧目录 | 正式目录 | 飞牛媒体库指向新目录（等价重建媒体库） |

> 阶段 2 的媒体库路径切换等价于换库，观看进度可能受影响；建议先在阶段 1 完整验证播放/刷新/对账后再切换。

## 使用说明

### 安装（本地插件仓模式）

1. MoviePilot 容器挂载本地插件仓目录，并设置环境变量：

   ```yaml
   volumes:
     - /path/to/plugins-src:/plugins-src
   environment:
     - PLUGIN_LOCAL_REPO_PATHS=/plugins-src/moviepilot-cloudstrmkit
   ```

2. 插件市场 → 本地插件 → 安装 CloudStrmKit
3. 电影/电视剧整理完成后插件自动生成 STRM（无需手动触发）

### 必填配置

| 配置项 | 说明 | 示例 |
|---|---|---|
| `source_storage` | MoviePilot 中 115 存储的名称 | `115网盘` |
| `fnos_instance` | 飞牛媒体服务器实例名（需管理员账号） | `MyFnos` |
| `base_url` | 对外基础地址（播放器可访问的 MP 地址，无尾斜杠） | `https://media.example.com` |
| `strm_root_local` | 容器内 STRM 根目录 | `/strm` |
| `strm_root_fnos` | 飞牛视角的 STRM 根目录（宿主路径） | `/path/to/strm` |
| `path_mappings` | 115 前缀 → 容器内根，每行一条 | `/movie => /strm/movie` |
| `library_roots` | 对账用的 115 媒体库根路径 | `/movie/电影`、`/tv/电视剧` |

### 常用可选配置

| 配置项 | 默认 | 说明 |
|---|---|---|
| `reconcile_cron` | `30 4 * * *` | 日常对账 Cron（`history` 模式） |
| `reconcile_mode` | `history` | `history` 基于整理历史（快）/ `scan` 扫描 115 全库（慢） |
| `scan_cron` | 空（关闭） | 定期一致性扫描 Cron（强制 `scan` 模式） |
| `run_once` | `false` | 保存配置后立即执行一次一致性扫描并自动复位 |
| `attachment_backfill_cron` | 空（关闭） | 附件补全定时任务 Cron |
| `attachment_backfill_limit` | `50` | 附件补全单次处理条目数 |
| `cache_ttl` | `7200` | 直链缓存秒数（自动受直链有效期约束） |
| `qps` | `2.0` | 115 换链限频（每秒请求数） |
| `cooldown_seconds` | `60` | 风控冷却基数（连续 770004 按 1/5/15/60 倍退避） |
| `delete_sync` | `true` | 115 删除后同步删除本地 STRM（仅 `scan` 模式） |
| `delete_sync_verify` | `true` | 删除前逐条确认 115 确实不存在（防误删） |
| `delete_sync_batch_limit` | `20` | 单次自动删除上限，超过挂起等人工确认 |
| `delete_sync_max_ratio` | `0.2` | 单次删除占索引比例上限，超过挂起 |
| `notify_enabled` | `true` | 对账完成/播放失败/整理生成异常通知（带冷却去重） |
| `reconcile_sync_attachments` | `false` | 对账时同步附属文件（首次全量建议关闭） |

### 对账策略（推荐）

| 任务 | 配置 | 作用 |
|---|---|---|
| 日常对账 | `reconcile_mode=history` + `reconcile_cron`（如 `30 4 * * *`） | 秒级补漏（基于整理历史） |
| 定期一致性扫描 | `scan_cron`（如 `30 3 * * 0` 每周日） | 全量扫描 115：补漏 + 清理 115 已删除的 STRM（带三重保护） |
| 附件补全 | `attachment_backfill_cron`（如 `0 2 * * *`）+ `attachment_backfill_limit` | 每天分批补全本地缺失的 NFO/海报/字幕 |

> `scan` 全量遍历较慢且请求量大（目录列举 0.5 秒/次、失败即中止），建议只在低峰期定期执行；批量删除会挂起等人工确认（`GET /delete/pending`）。
>
> 删除同步三重保护：① 超过 `delete_sync_batch_limit` 条或 `delete_sync_max_ratio` 比例 → 转待确认；② `delete_sync_verify` 逐条确认 115 文件确实不存在；③ 查询异常立即中止并告警。

### 处理流程

1. MoviePilot 整理完成 → `TransferComplete` 事件
2. 插件过滤 115 存储与视频扩展 → 后台队列生成 `.strm`（路径式签名播放 URL：`{base_url}/api/v1/plugin/CloudStrmKit/play/{f}/{e}/{sig}`）
3. 同步 115 同目录的 NFO/海报/字幕到本地（可配）
4. 调用飞牛 `refresh_library_by_items` 刷新媒体库
5. 播放器请求 `/play/{f}/{e}/{sig}` → 验签 → 插件用**请求方 UA**换取 115 直链 → 302

### 插件接口

除 `/ping` 与 `/play` 外均需 MoviePilot Bearer token。

| 方法 | 接口 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/ping` | 匿名 | 健康检查（返回版本与索引条数） |
| GET/HEAD | `/play/{f}/{e}/{sig}` | 签名 | 302 播放（路径式，当前 STRM 使用形态） |
| GET/HEAD | `/play?f=&e=&sig=` | 签名 | 302 播放（查询串形式，兼容旧 STRM） |
| GET | `/stats` | bear | 索引统计 |
| GET | `/play/logs` | bear | 最近播放日志（持久化，最多 200 条） |
| POST | `/reconcile` | bear | 手动对账（`?paths=` 按 115 路径前缀精准执行，`?mode=history\|scan` 指定模式） |
| GET | `/reconcile/status` | bear | 对账状态与最近结果 |
| GET | `/reconcile/history` | bear | 最近 20 次对账结果（含明细） |
| POST | `/rebuild` | bear | 全量重写 STRM（改 `base_url`/密钥后使用） |
| GET | `/rebuild/status` | bear | 全量重写状态 |
| GET | `/delete/pending` | bear | 待确认删除列表（超过阈值挂起） |
| POST | `/delete/confirm` | bear | 确认删除挂起的 STRM |
| POST | `/delete/cancel` | bear | 取消删除（清空列表） |
| POST | `/attachments/backfill` | bear | 启动附件补全后台任务（`?limit=` 单次条目数） |
| GET | `/attachments/backfill/status` | bear | 补全任务状态与进度 |
| POST | `/attachments/backfill/pause` | bear | 请求暂停补全任务 |
| GET | `/attachments/orphans` | bear | 扫描孤儿附属文件（只读） |
| POST | `/attachments/cleanup` | bear | 确认清理孤儿附属文件（`?paths=` 逗号分隔） |
| GET | `/diag/event-log` | bear | 最近整理事件载荷 |
| POST | `/diag/backfill-pickcode` | bear | 回填索引中缺失的 pickcode |
| GET | `/diag/health` | bear | 九项健康体检（索引/STRM/对账/磁盘/映射/附件/115/飞牛） |
| GET | `/diag/play-test` | bear | 只读播放自检（换链 + HEAD） |
| POST | `/diag/cooldown/clear` | bear | 清除 115 风控冷却 |
| GET | `/diag/migrate-path` | bear | 迁移索引 STRM 路径前缀（`?old=`/`?new=`，迁移后执行 `/rebuild`） |
| GET | `/diag/u115` | bear | 115 换链探针（UA 绑定验证） |
| GET | `/diag/u115-list` | bear | 115 目录列举诊断 |
| GET | `/diag/reconcile-source` | bear | 对账数据源诊断 |
| GET | `/diag/notify-test` | bear | 通知服务测试 |
| POST | `/diag/clear-events` | bear | 清空事件记录 |

### 数据文件

位于 MoviePilot 插件数据目录（容器内 `/config/plugins/CloudStrmKit/`）：

| 文件 | 内容 |
|---|---|
| `index.json` | STRM 索引（115 路径、pickcode、STRM 路径、附属文件记录） |
| `pending_deletions.json` | 待确认删除列表（超过阈值挂起，等待人工确认） |
| `last_reconcile.json` | 最近一次对账结果（含补漏/清理/刷新明细） |
| `reconcile_history.json` | 最近 20 次对账结果 |
| `play_logs.json` | 播放日志（最多 200 条，重启/重载保留） |
| `backfill_state.json` | 附件补全任务状态与进度（重载后标记 interrupted） |
| `diag_events.json` | 整理事件诊断记录（`/diag/event-log`） |

### 已知限制

- **115 直链与 UA 绑定**：播放请求的 UA 必须原样用于换链（插件已自动处理）；更换播放器一般不影响
- **直链有效期短**：直链缓存默认 7200 秒（2 小时，且自动受直链有效期约束），过期自动重新换链；STRM 本身长期有效（默认 365 天）
- **115 风控**：全库扫描属于高频操作，日常请用 `history` 对账模式；`scan` 模式仅用于兜底（较慢，建议定时执行）
- **115 开放平台限速（实测）**：开放平台 API 换出的直链下载速度约 1MB/s（新旧方案一致，多连接不叠加），4K 高码率片源会卡顿；1080p 片源可流畅。115 官方客户端走独立通道不受此限。这是 115 政策限制，插件侧无法解决。
- **115 网页版渠道对大文件不可行**：网页版下载对 >1GB 文件要求使用 115 客户端，故 web 渠道（cookie 换链）不适用于本场景
- **飞牛 Web 端播放可能走服务端代理**：部分场景下飞牛 Web 端不直连 302，会走 MediaServer 服务端代理，属飞牛侧行为
- **删除同步仅 `scan` 模式生效**：`history` 模式只补漏不删除；批量删除默认挂起等待人工确认
- **飞牛刷新需管理员账号**：非管理员实例会刷新失败
- **路径映射必须覆盖媒体库根**：未映射的 115 路径会被跳过并记录警告
- **首次全量建立索引依赖整理历史**：若历史缺失，需用 `scan` 模式（较慢）
- **附件补全分批执行**：大索引需按 `attachment_backfill_limit` 分多天补完，已跳过已有附件的条目；任务在后台运行，可查状态/暂停
- **115 风控冷却**：命中 770004 时按 60s→300s→900s→3600s 分级冷却，冷却期内已缓存直链仍可播放；可用 `POST /diag/cooldown/clear` 手动清除

### 故障排查

| 现象 | 可能原因 | 处理 |
|---|---|---|
| 播放 403 | 签名无效或链接过期 | 重新生成 STRM |
| 播放 404 | 索引缺少该文件 | 执行一次对账补漏 |
| 播放 502 | 115 授权失效 / 换链失败 | 检查 MP 的 115 存储授权 |
| 播放 503 | 115 限频 | 等待冷却或降低 `qps` |
| 飞牛不刷新 | 实例名错误 / 非管理员 | 检查 `fnos_instance` 与飞牛账号 |
| 对账很慢 | 用了 `scan` 模式 | 改用 `history` 模式 |
| 附件长期缺失 | 补全未跑或限额用完 | 手动 `POST /attachments/backfill?limit=200` 或等定时任务 |
| 迁移目录后播放 404 | 索引里仍是旧 STRM 路径 | 先 `GET /diag/migrate-path` 迁移，再 `POST /rebuild` |

## 许可证

本项目采用 [MIT License](LICENSE)。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/PRD.md](docs/PRD.md) | 需求与验收标准 |
| [docs/SPEC.md](docs/SPEC.md) | 技术方案 |
| [docs/DESIGN-REVIEW.md](docs/DESIGN-REVIEW.md) | 预研结论、工程结构、边界规则、返工风险、验证清单 |
| [docs/PLAN.md](docs/PLAN.md) | 实施计划 |
| [docs/CHANGELOG.md](docs/CHANGELOG.md) | 变更记录 |
| [docs/CONVENTIONS.md](docs/CONVENTIONS.md) | 项目约定声明 |

## 状态

v0.11.0：核心链路已在生产稳定运行——整理完成 → 生成 STRM（路径式签名 URL）→ 飞牛刷新 → 播放 302 直链。事件驱动 + 定时对账（`history` 补漏 / `scan` 一致性扫描）+ 附件补全 + 删除三重保护 + 通知 + 详情页可视化均已上线。

- 已验证：内网/外网/安卓客户端播放与拖动进度条、MP 重启恢复、签名/过期/篡改拒绝、UA 绑定、对账补漏、改名/改分类清理、孤儿附件清理。
- 剩余限制：无公网降级模式（模式 B）未实测；4K 高码率受 115 开放平台 ~1MB/s 限速（115 政策限制，插件侧无解）。
