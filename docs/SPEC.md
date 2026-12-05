<!-- 实例化为 docs/SPEC.md -->
# CloudStrmKit 技术规格（SPEC）

> 更新日期：2026-11-29
> 对应版本：v0.10.23
> 状态：已上线（生产稳定运行，维护中）
> 依赖需求：`docs/PRD.md`

---

## 一、范围

- **本规格覆盖**：MoviePilot v3 插件（单插件）、115 直链换取、STRM 生成、飞牛影视刷新、定时对账、插件配置页与运维接口。
- **本规格不覆盖**：Emby/Jellyfin/Plex、飞牛 8005 Emby 兼容端点、115 全盘事件监听、转码与代理中转、刮削增强。

### 1.1 已核实的宿主事实（本方案的地基）

| 能力 | 宿主位置 | 结论 |
|---|---|---|
| 插件基类 | `app/sdk/plugin/base.py` `_PluginBase` | v2 风格生命周期：`init_plugin/get_state/get_api/get_form/get_page/get_service` |
| 插件动态路由 | `app/adapters/web/plugin/routes.py`、`app/factory.py` | 前缀 `{API_V1_STR}/plugin/{plugin_id}`；声明 `allow_anonymous: True` 可免鉴权；可返回任意 `Response`（含 `RedirectResponse`） |
| 整理完成事件 | `EventType.TransferComplete`（`app/chain/transfer/settlement.py`） | 载荷 `TransferResultContractData`：`fileitem/meta/mediainfo/transferinfo` |
| 整理拦截事件 | `ChainEventType.TransferIntercept` | 写盘前可取消并自行处理（本版不使用，保留为后续优化点） |
| 115 存储 | `app/modules/filemanager/storages/u115.py` `U115Pan` | WeakSingleton，`https://proapi.115.com`，`access_token` 属性 + `_request_api`；`/open/ufile/downurl` 用 `pick_code` 换直链；`FileItem.pickcode` 可用 |
| 飞牛影视 | `app/modules/trimemedia/` | 登录/签名/媒体库/`refresh_library_by_items`/`refresh_root_library` 均已实现 |
| 媒体服务器服务发现 | `app/sdk/services.py` `MediaServerHelper` | `get_services(name_filters=)` / `get_service(name, type_filter=)` 返回 `ServiceInfo(name/instance/type/config)` |
| 插件本地开发 | `PLUGIN_LOCAL_REPO_PATHS` 环境变量 | 可挂载本地插件仓库目录（`plugins` / `plugins.v2` / `plugins.v3`）热加载 |
| Python 版本 | MP v3 镜像 3.14.7 | 与插件 `requires-python >=3.14` 一致 |

---

## 二、总体方案

### 2.1 技术选型

| 项 | 选择 | 理由 | 备选与否决原因 |
|---|---|---|---|
| 运行形态 | MoviePilot v3 插件（同进程） | 零新增服务；复用宿主 115 授权、飞牛客户端、事件总线、HTTP 端口与现成反代 | 独立服务：多一个容器/端口，与"零外部服务"目标冲突 |
| 语言/运行时 | Python 3.14 | 宿主环境 | Go 独立二进制：违背插件形态 |
| 115 直链 | **插件内直连 115 开放平台**：从宿主 115 存储取 token，用 `urllib` 禁用环境代理请求 `/open/ufile/downurl`，以请求方 UA 换链 | V1 实测：宿主 `U115Pan._request_api` 受 MP 容器 `HTTP_PROXY` 影响换链失败，直连成功；且直链绑定换链 UA | p115client：重依赖；复用宿主 RequestUtils：代理环境不可靠 |
| 数据存储 | 插件数据目录 JSON 索引（原子写 + 线程锁） | 数据量小（< 10k 条）、无外部依赖、可读可备份 | SQLite：可用插件 get_database，但 JSON 足够；预留升级 |
| 直链缓存 | 进程内 TTL 缓存 + LRU 上限 | 限频/防风控；无需持久化（重启可重建） | 磁盘缓存：收益低 |
| HTTP 客户端 | 标准库 `urllib`（显式 `ProxyHandler({})` 禁代理） | 规避 MP 容器全局代理；无第三方依赖 | 宿主 RequestUtils：受代理配置影响（实测换链失败） |
| 前端配置页 | Vuetify JSON 组件树（宿主原生） | 插件标准做法 | Vue 自定义页：重 |

### 2.2 模块划分

```
plugins.v3/cloudstrmkit/
├── __init__.py        # 插件入口：生命周期、配置、事件、API、定时服务、配置页/详情页
├── config.py          # Pydantic 配置模型、默认值、校验
├── index.py           # STRM 索引：加载/保存/增删改查/锁
├── strm.py            # 路径映射、STRM 内容生成、原子写入/删除
├── redirect.py        # /play 实现：验签、UA 换链、缓存、限频、锁、302 响应、播放日志
├── u115.py            # 115 直链换取（宿主 token + 直连 API + 请求方 UA 绑定）与 pickcode 查询
├── attachments.py     # 刮削附属文件同步（115 → 本地 NFO/海报/字幕）+ 补全/孤儿清理
├── backfill.py        # 附件补全后台任务（状态机/进度持久化/暂停/互斥）
├── fnos.py            # 飞牛刷新封装（去抖合并、路径映射、降级）
├── reconcile.py       # 对账：history/scan 两种模式、删除同步、待确认、历史持久化
├── diagnostics.py     # 诊断：整理事件记录
├── notifier.py        # 通知：对接宿主通知服务，冷却去重，未配置静默降级
└── pyproject.toml     # 插件元数据（无第三方依赖）
```

数据流：

```
TransferComplete ──> strm.py（映射+写文件） ──> index.py（落库）
                        ├──> attachments.py（115 目录白名单文件 → 本地）
                        └──> fnos.py（去抖） ──> 飞牛 mdb_scan
播放请求 ──> redirect.py ──> index.py（查 pickcode）──> u115.py（换链）──> 302
定时任务 ──> reconcile.py ──> index.py + strm.py + attachments.py + u115.list
```

---

## 三、数据模型

### 3.1 索引文件

位置：`get_data_path() / "index.json"`；结构：

```json
{
  "version": 1,
  "items": {
    "a1b2c3d4": {
      "id": "a1b2c3d4",
      "storage": "u115",
      "pan_path": "/电影/流浪地球2 (2023)/流浪地球2.mkv",
      "pickcode": "abcdefgh12345678x",
      "strm_path": "/vol2/1000/Media/Strm/电影/流浪地球2 (2023)/流浪地球2.strm",
      "size": 123456789,
      "mtime": 1762000000,
      "media_type": "movie",
      "created_at": 1762000000,
      "attachments": [
        {
          "pan_path": "/电影/流浪地球2 (2023)/流浪地球2.nfo",
          "local_path": "/vol2/1000/Media/Strm/电影/流浪地球2 (2023)/流浪地球2.nfo",
          "size": 4096,
          "mtime": 1762000000,
          "source": "plugin"
        }
      ]
    }
  }
}
```

- `attachments`：本插件从 115 复制到本地的附属文件清单（`source=plugin`）。删除/清理只针对该清单内的本地文件；用户手动放入的文件不会记录、不会被删除。
- 目录级文件（`tvshow.nfo`、`poster.jpg` 等）归属到该目录下**首个**视频条目，或单独维护 `dir_attachments` 节（实现时二选一，优先单独节避免重复记录）。

- `id`：`sha1(pan_path)` 前 8 位 + 冲突序号，保证稳定、可放进 URL。
- 写入：`tmp` 文件 + `os.replace` 原子替换；进程内 `threading.RLock` 串行化。
- 启动时加载；损坏时备份为 `index.json.bak` 并重建（对账可恢复）。

### 3.2 数据文件清单

均位于 `get_data_path()`（容器内 `/config/plugins/CloudStrmKit/`）：

| 文件 | 内容 | 保留策略 |
|---|---|---|
| `index.json` | STRM 索引主数据 | 原子写，长期 |
| `pending_deletions.json` | 待确认删除列表 | 确认/取消后清空 |
| `last_reconcile.json` | 最近一次对账结果（含补漏/清理/刷新明细） | 覆盖写 |
| `reconcile_history.json` | 对账历史 | 最近 20 次 |
| `play_logs.json` | 播放日志 | 最近 200 条，重启/重载保留 |
| `backfill_state.json` | 附件补全任务状态与进度 | 覆盖写；重载后 running→interrupted |
| `diag_events.json` | 整理事件诊断记录 | 最近若干条，可手动清空 |

### 3.3 直链缓存（内存）

```python
key = (pickcode, ua_hash)     # ua_hash = sha1(UA)[:16]
value = {"url": ..., "expire_at": monotonic+ttl, "fetched_at": ...}
```

- TTL 默认 7200 秒，可配；上限 1024 条 LRU。
- 同一 key 命中缓存直接返回；未命中时经全局 QPS 限频后换链（失败重试一次）。
- 缓存 TTL 取配置值与直链 URL 内过期时间中较近者，避免拿到已失效直链。

---

## 四、模块设计

### 4.1 插件入口 `__init__.py`

继承 `app.sdk.plugin._PluginBase`，元信息：

| 字段 | 值 |
|---|---|
| `plugin_name` | 云盘STRM工具箱 |
| `plugin_id` / 目录 | `CloudStrmKit` / `cloudstrmkit` |
| `plugin_version` | 与 `package.v3.json` 的 `version` 保持一致（当前 0.10.23） |
| `plugin_config_prefix` | `cloudstrmkit_` |
| `auth_level` | 1 |
| `plugin_order` | 99 |

生命周期：

- `init_plugin(config)`：加载配置 → 初始化索引/诊断/115 客户端/播放服务/对账器/通知器 → 注册事件处理器 → 由宿主按 `get_service` 注册定时任务。
- `get_state()`：返回配置中的 `enabled`。
- `get_api()`：注册 29 条路由（`/play` 匿名签名；其余 bear），完整清单见 4.11。
- `get_service()`：返回 3 个 cron 任务——日常对账、定期一致性扫描、附件补全；`trigger` 必须是 `CronTrigger.from_crontab()` 对象（字符串会注册失败，v0.10.4 修复）。
- `stop_service()`/`close()`：停止线程、保存索引；注意停止时会写回内存索引，迁移/修改索引必须走插件内部接口，避免旧实例回写覆盖。

⚠️ 宿主事件处理器为 async；处理体必须 `run_in_threadpool`/专用队列执行，禁止阻塞事件循环。

### 4.2 事件处理（F1）

```python
@eventmanager.register(EventType.TransferComplete)
async def on_transfer_complete(self, event) -> None:
    fields = extract_transfer_fields(event.event_data)   # dict/对象双兼容
    self._diag.record(fields)                            # 诊断留痕
    if not self._config.enabled:
        return
    task = self._build_task(fields)                      # 过滤存储/视频扩展
    if task is None:
        return
    self._queue.put_nowait(task)                         # 有界队列（maxsize=2000）
```

后台单线程队列执行：

1. 逐文件路径映射 → `strm_path`
2. 取 `pickcode`：优先事件 `target_item.pickcode`；缺失则 `u115.get_pickcode(path)`（走 `U115Pan`）
3. 写 STRM（原子）
4. 写索引
5. 合并到飞牛刷新批次（去抖 3 秒）

> 存储匹配：`source_storage` 名称精确匹配，或存储值含 `115` / 为 `u115`、`115网盘`（兼容类型与名称两种事件载荷）。

### 4.3 路径映射与双路径（`strm.py`）

插件运行在 MoviePilot 容器内，**写文件用容器内路径，飞牛刷新用 NAS 宿主路径**，两者通过配置解耦：

| 配置 | 含义 | 示例 |
|---|---|---|
| `strm_root_local` | 容器内 STRM 根目录（插件写入用） | `/strm_test` |
| `strm_root_fnos` | 飞牛视角 STRM 根目录（刷新时传给飞牛） | `/path/to/strm` |
| `path_mappings` | 115 前缀 => 容器内 STRM 根，每行一条 | `/movie => /strm_test/movie`<br>`/tv => /strm_test/tv` |

流程：

1. **生成**：115 路径 → 容器内路径（`path_mappings` 最长前缀匹配，剩余子路径保留，扩展名替换为 `.strm`），写文件。
2. **刷新**：容器内路径 → 飞牛路径（用 `strm_root_fnos` 替换 `strm_root_local` 前缀）→ 作为 `refresh_library_by_items(target_path)` 的入参，飞牛据此匹配媒体库目录。
3. 未匹配任何映射时记录告警并跳过，不猜测；容器内路径无法换算为飞牛路径时，刷新降级为全库扫描并告警。
4. 路径分隔符统一 `/`；非法字符按 `PathUtils` 规则清洗。

### 4.4 STRM 内容与签名（`strm.py`）

```
{base_url}/api/v1/plugin/CloudStrmKit/play/{id}/{e}/{sig}
hmac = HMAC_SHA256(secret, f"{id}:{e}")[:32]
```

- 采用**路径式 URL**（无查询串）：媒体服务器对带查询串的 STRM 可能走服务端代理而非直连，路径式与旧方案形态对齐。旧查询串路由 `/play?f=&e=&sig=` 保留兼容。
- `e` 默认 365 天有效期（播放器会长期持有 URL）；签名密钥 32 位随机，配置页可重置（重置后需「全量重写」）。
- `base_url` 为播放器可访问的 MP 地址（如内网直连或公网反代入口），必须不含尾部斜杠。

### 4.5 302 服务（`redirect.py`）

```
GET/HEAD /api/v1/plugin/CloudStrmKit/play/{f}/{e}/{sig}   # 路径式（当前 STRM 形态）
GET/HEAD /api/v1/plugin/CloudStrmKit/play?f=&e=&sig=      # 查询串（兼容旧 STRM）
  1. 校验参数 → 400；验签、验过期 → 403
  2. 查索引 → 无 → 404（写日志）
  3. 缓存命中（键 = pickcode + UA）→ 302
  4. 换链：u115.get_download_url(pickcode, ua=request.headers["user-agent"])
     - 直连 proapi.115.com，显式禁用环境代理
     - 直链与换链 UA 绑定（V1 实测），因此必须原样使用请求方 UA
  5. 失败分类：401/403 授权失效 → 502 + 告警；429/风控 → 503 + 冷却（Retry-After）
  6. 302：Location 为 115 直链；Content-Type: text/html；Cache-Control: no-store
```

- **不加 `Content-Disposition: attachment`**：会被播放器/媒体服务器判定为下载而走服务端中转（v0.10.19 对齐旧方案结论）。
- 限频：全局串行限频（默认 2 QPS，生产可调）；同一 `(pickcode, UA)` 缓存命中直接复用。
- 缓存：默认 TTL 7200 秒，实际取配置 TTL 与直链 URL 内过期时间中较近者；换链失败自动重试一次。
- 日志：`deque(maxlen=200)` + `play_logs.json` 持久化；同一片同一 IP 24 小时内只记一条，去重键无条件清理过期项。
- 风控冷却：`770004` 触发分级退避（基数 `cooldown_seconds`，1/5/15/60 倍，上限 3600s）；`990001` 归授权错误不冷却；HTTP 429 短冷却 30s；缓存命中不受冷却影响；`Retry-After` 返回剩余秒。
- single-flight：同一 `(pickcode, UA)` 并发只发一次换链，等待者复用结果；等待超时返回 503；锁在 finally 清理。
- 计数：`chain_attempts`/`cache_hits`/`chain_failures`/`singleflight_waits` 通过 `/stats` 暴露。

### 4.6 飞牛刷新（`fnos.py`）

```python
helper = MediaServerHelper()
svc = helper.get_service(name=config.fnos_instance, type_filter="trimemedia")
if svc and hasattr(svc.instance, "refresh_library_by_items"):
    svc.instance.refresh_library_by_items(items)   # items: list[RefreshMediaItem]
```

- `RefreshMediaItem` 字段：`title/year/type/category/target_path`（`target_path` 为**飞牛视角**路径）。
- 路径换算：用 `strm_root_fnos` 替换容器内 `strm_root_local` 前缀，得到飞牛媒体库路径；无映射则全库扫描兜底。
- 去抖：`deque` 收集 → 定时器 3 秒后合并成一次调用。
- 识别媒体信息：从事件 `mediainfo` 快照取 title/year/type，避免额外识别请求。
- 降级：`refresh_library_by_items` 返回 None/False → 调 `refresh_root_library()`；再失败记录告警。

### 4.7 对账（`reconcile.py`）

- 触发：
  - 日常对账：`reconcile_cron`（默认 `30 4 * * *`），按 `reconcile_mode`（默认 `history`）执行；
  - 定期一致性扫描：`scan_cron`（默认关闭），强制 `scan` 模式；
  - 手动：`POST /reconcile?paths=&mode=` 或 `run_once` 保存配置后触发一次。
- 两种模式：
  - `history`（快）：从 MoviePilot 整理历史（`app.sdk.queries`）读取 115 目标路径，按 `pan_path` 补漏；不删除。
  - `scan`（慢）：`U115Pan.list` 递归配置的媒体库根（跳过回收站），全量比对；补漏 + 清理孤儿 + 删除同步。目录列举 0.5 秒/次节流，列举失败即中止剩余根目录（防 115 风控 770004）。
- 差异处理：以 `pan_path` 为键比对索引；新增/删除/大小或 mtime 变化分别处理；新补漏条目恢复附件同步（单次限额）。
- 删除同步（仅 `scan`）：`delete_sync` 默认开启，三重保护见 PRD F4；批量候选超阈值转 `pending_deletions.json` 挂起。
- 结果：`last_reconcile.json` 持久化最近结果（含补漏/清理/刷新明细），`reconcile_history.json` 保留最近 20 次。
- 并发保护：与事件处理共用索引锁；运行中互斥（`running` 标记），手动触发时若已在运行直接返回。

### 4.8 配置页与详情页

`get_form`：Vuetify 折叠面板分组——概述、基础、路径、播放（302 与安全）、附属文件、对账。存储名与飞牛实例优先用下拉（读取宿主配置），无候选时退回文本框。

`get_page`：统计卡片（索引/附属/pickcode/对账模式）、对账状态与最近明细、健康体检面板、对账趋势、最近播放/最近生成（20 条滚动）、操作接口提示。

### 4.9 刮削附属文件同步（`attachments.py`）

**目的**：MP 整理时把 NFO/海报上传到了 115，而飞牛扫描的是本地 STRM 目录；飞牛会读取本地 NFO，因此必须把附属文件复制到本地。

**同步范围（按目录而非按文件）**：

1. 对每个视频，列出其 115 所在目录（一次 `U115Pan.list`，结果按目录缓存，TTL 60 秒）。
2. 命中以下任一条件的文件被复制到本地同相对目录：
   - 扩展名 ∈ `copy_exts`（默认 `nfo,jpg,jpeg,png,webp,srt,ass,ssa,sub`）
   - 文件名主体（stem）∈ 固定刮削名集合：`poster/fanart/backdrop/banner/logo/thumb/landscape/clearart/disc/tvshow/season/season01..season99`
   - 文件名以该视频文件主名开头（覆盖 MP 的 `<视频名>.nfo`、`<视频名>-poster.jpg`、`<视频名>.zh-CN.srt` 等）
3. 过滤：大小 > `attachment_max_mb`（默认 10MB）跳过；隐藏文件/临时文件（`.tmp`、`*.part`）跳过。
4. 冲突策略：`skip`（默认，本地已存在则跳过）/ `overwrite`（对比 115 mtime 后覆盖）。
5. 复制后写入索引 `attachments`（或目录级 `dir_attachments`），标记 `source=plugin`。

**删除规则**：

- 视频从 115 删除 → 删除该条目的 STRM + 索引中 `source=plugin` 的附属文件；不删除未记录文件。
- 对账时附属文件在 115 已不存在 → 删除本地记录过的副本并移除索引。

**附件补全（backfill）**：

- 遍历索引，本地缺少相关附件的条目从 115 补同步；已有附件的条目跳过。
- `POST /attachments/backfill?limit=N` 启动**后台任务**并立即返回；运行中重复触发返回"进行中"；单次上限 200，默认 20，条目间隔 0.2 秒节流。
- `GET /attachments/backfill/status` 返回状态机与进度；`POST /attachments/backfill/pause` 在条目边界暂停。
- 进度持久化 `backfill_state.json`；插件重载后标记 interrupted，不自动续跑。
- 定时任务 `attachment_backfill_cron` 启动同一后台任务（与手动互斥）。
- 大索引需分多天补齐；补全失败不阻塞播放主链路。

**限频与性能**：

- 附属文件下载与直链换链共用全局限频（默认 2 QPS），小文件下载不提高并发。
- 同一目录的附属文件只同步一次（目录级去重），一季剧集不会重复拉取 `tvshow.nfo`/`poster.jpg`。
- 同步失败不阻塞 STRM 生成：STRM 先生效，附属文件在下次补全/对账重试。
- `scan` 模式默认跳过附件同步（`reconcile_sync_attachments` 可单独开启），避免全量扫描时下载风暴。

**飞牛侧兼容性**：

- 飞牛读取本地 NFO 的命名兼容性随生产运行验证；如个别命名不识别，可用孤儿清理 + 重新同步处理。

### 4.10 通知（`notifier.py`）

- 对接宿主通知服务，调用模块类 `post_message`（由模块按配置分发到实例）。
- 事件：对账完成（有变化）、播放失败（502/503）、整理生成异常；同类告警按 `dedupe_key` + 冷却去重。
- `notify_enabled` 关闭或宿主未配置渠道时静默降级；`/diag/notify-test` 返回服务列表与错误详情。

### 4.11 运维 API

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/ping` | 匿名 | 健康检查（版本、启用状态、索引条数） |
| GET/HEAD | `/play/{f}/{e}/{sig}` | 匿名 + 签名 | 302 播放（路径式） |
| GET/HEAD | `/play?f=&e=&sig=` | 匿名 + 签名 | 302 播放（查询串兼容） |
| GET | `/stats` | bear | 索引统计 |
| GET | `/play/logs` | bear | 最近播放日志 |
| POST | `/reconcile` | bear | 手动对账（`paths`/`mode`） |
| GET | `/reconcile/status` | bear | 对账状态与最近结果 |
| GET | `/reconcile/history` | bear | 最近对账历史（最多 20 条） |
| POST | `/rebuild` | bear | 全量重写 STRM |
| GET | `/rebuild/status` | bear | 全量重写状态 |
| GET | `/delete/pending` | bear | 待确认删除列表 |
| POST | `/delete/confirm` | bear | 确认删除挂起项 |
| POST | `/delete/cancel` | bear | 取消删除 |
| POST | `/attachments/backfill` | bear | 启动附件补全后台任务（`limit`） |
| GET | `/attachments/backfill/status` | bear | 补全任务状态与进度 |
| POST | `/attachments/backfill/pause` | bear | 请求暂停补全任务 |
| GET | `/attachments/orphans` | bear | 孤儿附属文件扫描（只读） |
| POST | `/attachments/cleanup` | bear | 确认清理孤儿附属文件（`paths`） |
| GET | `/diag/event-log` | bear | 最近整理事件载荷 |
| POST | `/diag/backfill-pickcode` | bear | 回填缺失 pickcode |
| GET | `/diag/migrate-path` | bear | 迁移索引路径前缀（`old`/`new`） |
| GET | `/diag/u115` | bear | 115 换链探针 |
| GET | `/diag/u115-list` | bear | 115 目录列举诊断 |
| GET | `/diag/reconcile-source` | bear | 对账数据源诊断 |
| GET | `/diag/health` | bear | 九项健康体检（只读，60s 缓存） |
| GET | `/diag/play-test` | bear | 只读播放自检（换链 + HEAD，不写索引/日志） |
| POST | `/diag/cooldown/clear` | bear | 清除 115 风控冷却 |
| GET | `/diag/notify-test` | bear | 通知服务测试 |
| POST | `/diag/clear-events` | bear | 清空事件记录 |

---

## 五、配置项

| 键 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `enabled` | bool | false | 插件总开关 |
| `source_storage` | string | `115网盘` | MoviePilot 中 115 存储名称 |
| `fnos_instance` | string | 空 | MoviePilot 中飞牛媒体服务器实例名 |
| `base_url` | string | 空 | 播放器可访问的 MP 地址（无尾斜杠） |
| `strm_root_local` | string | `/strm_test` | 容器内 STRM 根目录（写入用） |
| `strm_root_fnos` | string | 空 | 飞牛视角 STRM 根目录（刷新用，NAS 宿主路径） |
| `path_mappings` | text | 空 | `115前缀 => 容器内根`，每行一条 |
| `video_exts` | string | `mkv,mp4,ts,m2ts,avi,mov,wmv` | 视频扩展名 |
| `min_size_mb` | int | 100 | 最小文件大小（MB） |
| `media_types` | list | `movie,tv` | 处理类型 |
| `library_roots` | text | 空 | 对账用的 115 媒体库根路径，每行一个 |
| `cache_ttl` | int | 7200 | 直链缓存秒数（自动受直链有效期约束） |
| `qps` | float | 2.0 | 115 换链限频（每秒请求数） |
| `cooldown_seconds` | int | 60 | 风控冷却基数（秒）；连续 770004 按 1/5/15/60 倍退避，上限 3600 |
| `secret` | string | 空（自动生成） | STRM 签名密钥 |
| `copy_exts` | string | `nfo,jpg,jpeg,png,webp,srt,ass,ssa,sub` | 附属文件扩展名白名单 |
| `attachment_max_mb` | int | 10 | 附属文件大小上限（MB） |
| `attachment_conflict` | string | `skip` | 附属文件冲突策略：skip/overwrite |
| `attachment_backfill_limit` | int | 50 | 附件补全单次处理条目数 |
| `attachment_backfill_cron` | string | 空（关闭） | 附件补全定时 Cron |
| `reconcile_cron` | string | `30 4 * * *` | 日常对账 Cron |
| `reconcile_mode` | string | `history` | 对账模式：history（快）/ scan（慢） |
| `scan_cron` | string | 空（关闭） | 定期一致性扫描 Cron（强制 scan） |
| `run_once` | bool | false | 保存后立即执行一次一致性扫描并自动复位 |
| `reconcile_sync_attachments` | bool | false | 对账时同步附属文件 |
| `delete_sync` | bool | true | 115 删除后同步删除本地 STRM（仅 scan） |
| `delete_sync_verify` | bool | true | 删除前逐条确认 115 文件确实不存在 |
| `delete_sync_batch_limit` | int | 20 | 单次自动删除上限，超过挂起等确认 |
| `delete_sync_max_ratio` | float | 0.2 | 单次删除占索引比例上限（0–1） |
| `notify_enabled` | bool | true | 对账完成/播放失败/生成异常通知 |
| `debug` | bool | false | 调试日志 |

> v0.11.0 起已移除未接入的死配置 `web_channel_enabled`/`web_cookie`/`media_types`；115 网页版对大文件（>1GB）要求客户端下载，cookie 换链不适用于本场景。

---

## 六、部署方式

1. **插件目录**：开发期用 `PLUGIN_LOCAL_REPO_PATHS` 挂载本地仓库（目录结构 `plugins.v3/cloudstrmkit/`），MP 自动发现热加载。
2. **容器挂载**（必须）：
   - 宿主 STRM 目录 → 容器内挂载点，插件 `strm_root_local` 默认 `/strm_test`；生产按实际挂载配置（如 `/strm`）
     示例：`- /path/to/strm:/strm`
   - 插件数据目录（默认在 MP 的 `config/plugins/<插件名>/`）
3. **路径对照**：`strm_root_fnos` 填宿主/飞牛视角路径（如 `/path/to/strm`），用于飞牛刷新时传 `target_path`；容器内路径由插件用 `strm_root_local` 换算。
4. **MP 容器端口**：复用 3001 + 现有 Lucky 反代域名；无需新增端口。
5. **飞牛侧**：媒体库指向宿主 STRM 目录；0.9.1+；用管理员账号配置到 MoviePilot。
6. **对齐项**：`base_url` 必须能从飞牛客户端访问；局域网访问 MP 域名需 NAT 回环或内网 DNS 分流。
7. **目录规划建议**：见 README「目录规划」章节——不绑定旧方案目录名，迁移时用插件「全量重写 STRM」即可。

### 6.1 两种运行模式（公网 / 无公网）

| 模式 | `base_url` | 可达路径 | 前提 |
|---|---|---|---|
| A 公网直连（推荐，有公网时） | 公网域名（MP 反代入口） | 局域网/外网客户端直接请求 | 有公网入口（IPv4/IPv6 + Lucky 反代） |
| B 内网地址（无公网降级） | 内网 MP 地址（如 `http://<NAS内网IP>:3001`） | 局域网直连；外网经 FN ID 中继时由飞牛服务端在内网解析并 302 | 飞牛服务端会解析 STRM 内网 URL（需实测 V3） |

- 模式切换：改 `base_url` + 执行「全量重写 STRM」即可，无需重新整理。
- **FN Connect 不支持代理 MoviePilot 这类第三方端口**（只代理飞牛已注册服务），因此无公网时不能靠 FN ID 直接反代 MP；模式 B 的原理是让解析发生在内网侧。
- 若公网仅回收 IPv4 而保留 IPv6，优先用 IPv6 域名（AAAA）维持模式 A。

---

## 七、风险与缓解

| 风险 | 影响 | 缓解 |
|---|---|---|
| `U115Pan` 私有方法/属性变动 | 换链失效 | 封装隔离（`u115.py` 单点）；降级为自实现（读取宿主存储配置的 access_token + 刷新） |
| 115 UA 绑定规则变化 | 403 | 用请求 UA 换链；缓存按 UA 隔离；实测验证（Day 1） |
| 飞牛刷新接口/管理员约束 | 入库延迟 | 鸭子类型调用 + 全库降级；文档强调管理员账号 |
| MP 异步事件阻塞 | 整个宿主卡顿 | 事件只入队，重活在后台线程 |
| 索引并发写损坏 | 数据不一致 | 原子写 + 锁 + 启动校验 + 对账重建 |
| 飞牛版本升级改接口 | 刷新/播放异常 | 聚焦标准 STRM 302（官方能力），不依赖私有播放接口 |
| 115 风控 | 播放失败 | 缓存、QPS 限频、分级冷却、错误分类 |
| 冷却误伤正常播放 | 整点不可播 | 缓存优先；仅 770004/429 冷却；手动清除；分级退避 |
| 并发换链重复消耗限频 | 触发风控 | 同一 (pickcode, UA) single-flight；计数可观测 |
| 115 全量扫描触发风控（770004，冷却 1 小时） | 对账/扫描失败 | `scan` 0.5 秒/目录节流、失败即中止、`scan` 跳过附件同步、每周低峰执行 |
| 删除同步误删 | 丢失可用 STRM | 三重保护：批量阈值/比例挂起、逐条确认 115 不存在、异常中止；待确认列表人工复核 |
| 115 开放平台限速（约 1MB/s） | 4K 高码率卡顿 | 政策限制，插件侧无解；建议 1080p 或 115 官方客户端 |
| 飞牛 Web 端走服务端代理 | Web 端播放不经 302 | 飞牛侧行为；以客户端播放为主 |
| 公网 IP 被运营商回收 | STRM 内公网地址不可达 | 切到模式 B（内网地址 + 飞牛服务端解析）；或改用 IPv6/穿透；插件支持改 `base_url` 后全量重写 |

---

## 八、预研结论与验证清单

- 预研结论（MoviePilot v3.2.3 源码核实 13 条）、工程结构与开发工作流、补齐的边界规则（R1–R15）、返工风险清单、V1–V12 验证清单、Day 0 预研任务：**全部见 [`docs/DESIGN-REVIEW.md`](DESIGN-REVIEW.md)**。
- 架构假设已全部有源码支撑：匿名 302 路由、UA 换链、宿主 115 授权复用、飞牛刷新、事件驱动、本地插件加载。
- 实现顺序约束：**Day 0 先验证本地插件仓安装（V10），再写业务逻辑**；T3 先验证 V1/V4/V7/V9 再写 `u115.py`。

关键预研结论摘要：

| # | 结论 | 对实现的影响 |
|---|---|---|
| P7 | `U115Pan._request_api` 自带 token 刷新、下载端点独立限流、风控共享冷却、有限重试 | 换链直接复用，不自建限流 |
| P8 | `U115Pan.access_token` 自动续期 | 插件不管理 115 授权生命周期 |
| P9/P10 | `RefreshMediaItem(title/year/type/category/target_path)` + `refresh_library_by_items` | 飞牛刷新按路径匹配媒体库，需双路径换算 |
| P5 | 事件支持 async handler | 事件处理可 async，但重活仍入后台队列 |
| P1/P2 | 本地插件仓 = `package.v3.json` + `plugins.v3/<id>/` | 工程结构按此定稿（见 DESIGN-REVIEW 第二节） |

完整清单见 DESIGN-REVIEW：V1–V12。
