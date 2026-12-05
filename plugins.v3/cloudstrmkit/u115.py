"""
115 直链换取与文件查询封装。

设计要点（来自 T3 实测）：
- 直链与换链时的 User-Agent 严格绑定，因此必须用请求方 UA 换链；
- 宿主 `U115Pan._request_api` 在带全局代理的 MP 容器中换链失败，故本模块用
  `urllib` 直连 115 开放平台并显式禁用环境代理；
- token 仍从宿主 115 存储实例读取（由宿主负责刷新与持久化）；
- 直链按 `(pickcode, UA)` 做进程内 TTL 缓存，并做全局 QPS 限频与错误分类。
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from app.sdk.logging import logger

# 115 开放平台地址
OPEN_API_BASE = "https://proapi.115.com"
# 获取下载地址接口
DOWNURL_PATH = "/open/ufile/downurl"
# 115 网页版换链接口（官方下载通道，需要 Cookie）
# 未提供 UA 时的兜底 UA
DEFAULT_USER_AGENT = "W115Storage/2.0"
# 请求超时（秒）
REQUEST_TIMEOUT = 20


class U115Error(Exception):
    """115 操作基础异常。"""


class U115AuthError(U115Error):
    """115 未授权、token 失效或刷新失败。"""


class U115RateLimited(U115Error):
    """115 限频或风控冷却。"""

    def __init__(self, message: str, retry_after: int = 0, code: Any = None) -> None:
        """
        :param message: 错误说明
        :param retry_after: 建议等待秒数
        :param code: 115 业务错误码（如 770004）
        """
        super().__init__(message)
        self.retry_after = max(0, int(retry_after or 0))
        self.code = code


class U115NotFound(U115Error):
    """文件不存在或无法获取下载地址。"""


def _copy_u115_error(error: BaseException) -> U115Error:
    """跨线程等待时复制错误，避免复用同一异常的 traceback。"""
    if isinstance(error, U115RateLimited):
        return U115RateLimited(str(error), retry_after=error.retry_after, code=error.code)
    if isinstance(error, U115AuthError):
        return U115AuthError(str(error))
    if isinstance(error, U115NotFound):
        return U115NotFound(str(error))
    return U115Error(str(error))


class _TTLCache:
    """带 TTL 与容量上限的线程安全 LRU 缓存。"""

    def __init__(self, maxsize: int = 1024) -> None:
        """
        初始化缓存。

        :param maxsize: 最大条目数
        """
        self._data: "OrderedDict[str, Tuple[float, Any]]" = OrderedDict()
        self._lock = threading.Lock()
        self._maxsize = max(16, maxsize)
        self._hits = 0
        self._misses = 0

    def get(self, key: str) -> Optional[Any]:
        """
        读取缓存（过期自动删除）。

        :param key: 缓存键
        :return: 缓存值或 None
        """
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self._misses += 1
                return None
            expire_at, value = item
            if expire_at <= time.monotonic():
                self._data.pop(key, None)
                self._misses += 1
                return None
            self._data.move_to_end(key)
            self._hits += 1
            return value

    def set(self, key: str, value: Any, ttl: int) -> None:
        """
        写入缓存。

        :param key: 缓存键
        :param value: 缓存值
        :param ttl: 有效期（秒）
        """
        with self._lock:
            self._data[key] = (time.monotonic() + max(1, ttl), value)
            self._data.move_to_end(key)
            while len(self._data) > self._maxsize:
                self._data.popitem(last=False)

    def clear(self) -> int:
        """
        清空缓存。

        :return: 清理条目数
        """
        with self._lock:
            count = len(self._data)
            self._data.clear()
            return count

    def stats(self) -> Dict[str, int]:
        """
        返回缓存统计。

        :return: 条目数与命中计数
        """
        with self._lock:
            return {
                "size": len(self._data),
                "hits": self._hits,
                "misses": self._misses,
            }


def _cache_key(pickcode: str, user_agent: str) -> str:
    """
    生成直链缓存键（pickcode + UA 摘要）。

    :param pickcode: 文件提取码
    :param user_agent: 换链 UA
    :return: 缓存键
    """
    ua_digest = hashlib.sha1(user_agent.encode("utf-8")).hexdigest()[:16]
    return f"{pickcode}|{ua_digest}"


def _extract_first_url(download_data: Dict[str, Any]) -> Optional[str]:
    """
    从 115 downurl 响应 data 中提取第一个文件的直链。

    :param download_data: 响应 data 字段
    :return: 直链或 None
    """
    try:
        first = next(iter(download_data.values()))
        if not isinstance(first, dict):
            return None
        return (first.get("url") or {}).get("url")
    except Exception:  # noqa: BLE001 - 结构异常按无直链处理
        return None


def _ttl_from_url(url: str, fallback: int) -> int:
    """
    按直链 URL 中的过期时间戳（t 参数）计算安全缓存时长。

    115 直链带 `t=<过期时间戳>`，缓存到过期前 60 秒可避免播放器拿到失效直链
    导致重新连接/卡顿。

    :param url: 115 直链
    :param fallback: 无法解析时使用的配置 TTL
    :return: 缓存秒数（<=0 表示不缓存）
    """
    try:
        query = urllib.parse.urlparse(url).query
        params = urllib.parse.parse_qs(query)
        raw = (params.get("t") or ["0"])[0]
        expiry = int(raw)
        if expiry <= 0:
            return fallback
        remaining = expiry - int(time.time()) - 60
        if remaining <= 0:
            logger.debug("【CloudStrmKit】115 直链临近过期，不写入缓存")
            return 0
        return min(fallback, remaining)
    except Exception:  # noqa: BLE001 - 解析失败按配置 TTL
        return fallback


class U115Client:
    """115 直连客户端（token 来自宿主，请求绕过环境代理）。"""

    def __init__(
        self,
        cache_ttl: int = 7200,
        qps: float = 2.0,
        cache_maxsize: int = 1024,
        cooldown_seconds: int = 60,
        singleflight_timeout: float = 20.0,
    ) -> None:
        """
        初始化客户端。

        :param cache_ttl: 直链缓存有效期（秒）
        :param qps: 全局请求限频（每秒请求数）
        :param cache_maxsize: 直链缓存最大条目数
        :param cooldown_seconds: 风控冷却基数（秒），连续触发按 1/5/15/60 倍退避
        :param singleflight_timeout: 等待同一文件换链结果的超时秒数
        """
        self._cache = _TTLCache(cache_maxsize)
        self._ttl = max(30, int(cache_ttl))
        self._qps = max(0.1, float(qps))
        self._throttle_lock = threading.Lock()
        self._last_request_at = 0.0
        self._last_cached = False
        # 风控冷却状态（分级退避）与换链计数
        self._base_cooldown = max(1, int(cooldown_seconds))
        self._risk_lock = threading.Lock()
        self._cooldown_until_mono = 0.0
        self._cooldown_until_wall = 0.0
        self._risk_strikes = 0
        self._risk_reason = ""
        self._last_error_code: Any = None
        self._counters = {
            "chain_attempts": 0,
            "cache_hits": 0,
            "chain_failures": 0,
            "singleflight_waits": 0,
        }
        # 同一 (pickcode, UA) 的并发换链去重
        self._flight_lock = threading.Lock()
        self._flights: Dict[str, Dict[str, Any]] = {}
        self._singleflight_timeout = max(0.01, float(singleflight_timeout))

    @property
    def last_cached(self) -> bool:
        """
        最近一次换链是否命中缓存（供播放日志诊断）。

        :return: 是否命中缓存
        """
        return self._last_cached

    # ------------------------------------------------------------------
    # 宿主与 token
    # ------------------------------------------------------------------
    @staticmethod
    def _get_pan() -> Any:
        """
        获取宿主 115 存储实例（延迟导入，避免插件加载时依赖宿主内部模块）。

        :return: U115Pan 实例
        """
        from app.modules.filemanager.storages.u115 import U115Pan

        return U115Pan()

    def get_token(self) -> str:
        """
        读取宿主 115 访问令牌（刷新由宿主负责）。

        :return: access_token
        :raises U115AuthError: 未授权或刷新失败
        """
        try:
            token = getattr(self._get_pan(), "access_token", None)
        except Exception as err:  # noqa: BLE001
            raise U115AuthError(f"读取 115 授权失败：{err}") from err
        if not token:
            raise U115AuthError("115 未授权或 token 刷新失败，请检查 MoviePilot 的 115 存储配置")
        return str(token)

    # ------------------------------------------------------------------
    # 限频
    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        """按配置 QPS 串行限频。"""
        with self._throttle_lock:
            now = time.monotonic()
            wait = self._last_request_at + (1.0 / self._qps) - now
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()

    # ------------------------------------------------------------------
    # 换链
    # ------------------------------------------------------------------
    def _request_downurl(self, pickcode: str, user_agent: str) -> Dict[str, Any]:
        """
        直连 115 开放平台获取下载地址。

        :param pickcode: 文件提取码
        :param user_agent: 换链 UA（直链将绑定该 UA）
        :return: 响应 data 字段
        :raises U115AuthError: 授权失败
        :raises U115RateLimited: 限频/风控
        :raises U115Error: 其他失败
        """
        self._throttle()
        token = self.get_token()
        payload_data = urllib.parse.urlencode({"pick_code": pickcode}).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {token}",
            "User-Agent": user_agent or DEFAULT_USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
        }
        request = urllib.request.Request(
            OPEN_API_BASE + DOWNURL_PATH,
            data=payload_data,
            headers=headers,
            method="POST",
        )
        # 显式空 ProxyHandler：忽略 HTTP_PROXY/HTTPS_PROXY 环境变量
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=REQUEST_TIMEOUT) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as err:
            if err.code in (401, 403):
                raise U115AuthError(f"115 授权失败（HTTP {err.code}）") from err
            if err.code == 429:
                raise U115RateLimited("115 限频（HTTP 429）", retry_after=30, code=429) from err
            raise U115Error(f"115 接口返回 HTTP {err.code}") from err
        except Exception as err:  # noqa: BLE001 - 网络层统一包装
            raise U115Error(f"115 接口请求失败：{err}") from err

        try:
            payload = json.loads(raw)
        except Exception as err:  # noqa: BLE001
            raise U115Error(f"115 响应不是合法 JSON：{raw[:200]}") from err

        code = payload.get("code")
        if code != 0:
            message = str(payload.get("message") or "")
            if code in (401, 403):
                raise U115AuthError(f"115 授权失败（code={code} {message}）")
            if code == 429:
                raise U115RateLimited(f"115 限频（code={code} {message}）", retry_after=30, code=429)
            if code == 770004:
                raise U115RateLimited(f"115 访问上限（code={code} {message}）", code=770004)
            if code == 990001:
                raise U115AuthError(f"115 登录失效（code={code} {message}）")
            raise U115Error(f"115 业务错误（code={code} {message}）")
        return payload.get("data") or {}

    # ------------------------------------------------------------------
    # 风控冷却与计数
    # ------------------------------------------------------------------
    def _cooldown_remaining(self) -> int:
        """返回当前冷却剩余秒数（0 表示未冷却）。"""
        with self._risk_lock:
            return max(0, int(self._cooldown_until_mono - time.monotonic()))

    def _check_cooldown(self) -> None:
        """冷却期内直接拒绝换链，避免持续触发风控。"""
        remaining = self._cooldown_remaining()
        if remaining > 0:
            with self._risk_lock:
                reason = self._risk_reason or "115 风控冷却"
            raise U115RateLimited(f"115 冷却中：{reason}", retry_after=remaining)

    def _register_risk(self, code: Any, reason: str) -> int:
        """记录一次风控命中并按 1/5/15/60 倍分级退避（上限 3600 秒）。"""
        factors = (1, 5, 15, 60)
        with self._risk_lock:
            self._risk_strikes += 1
            factor = factors[min(self._risk_strikes, len(factors)) - 1]
            seconds = min(3600, self._base_cooldown * factor)
            self._cooldown_until_mono = time.monotonic() + seconds
            self._cooldown_until_wall = time.time() + seconds
            self._risk_reason = reason
            self._last_error_code = code
        logger.warning(
            f"【CloudStrmKit】115 风控冷却 {seconds} 秒（连续第 {self._risk_strikes} 次）：{reason}"
        )
        return seconds

    def _register_short_cooldown(self, code: Any, reason: str, seconds: int = 30) -> int:
        """记录一次短冷却（HTTP 429 等），不计入 770004 连续次数。"""
        with self._risk_lock:
            self._cooldown_until_mono = time.monotonic() + seconds
            self._cooldown_until_wall = time.time() + seconds
            self._risk_reason = reason
            self._last_error_code = code
        logger.warning(f"【CloudStrmKit】115 短冷却 {seconds} 秒：{reason}")
        return seconds

    def _reset_risk(self) -> None:
        """换链成功后清零冷却与连续计数。"""
        with self._risk_lock:
            self._cooldown_until_mono = 0.0
            self._cooldown_until_wall = 0.0
            self._risk_strikes = 0
            self._risk_reason = ""
            self._last_error_code = None

    def clear_cooldown(self) -> Dict[str, Any]:
        """手动清除冷却状态（运维接口用）。"""
        self._reset_risk()
        logger.info("【CloudStrmKit】已手动清除 115 风控冷却")
        return self.cooldown_info()

    def cooldown_info(self) -> Dict[str, Any]:
        """返回冷却状态与换链计数（供 /stats 与验收观察）。"""
        with self._risk_lock:
            remaining = max(0, int(self._cooldown_until_mono - time.monotonic()))
            info = {
                "cooldown_remaining": remaining,
                "cooldown_until": (
                    int(self._cooldown_until_wall) if remaining > 0 else None
                ),
                "risk_strikes": self._risk_strikes,
                "reason": self._risk_reason or None,
                "last_error_code": self._last_error_code,
                "base_cooldown": self._base_cooldown,
            }
            info.update(self._counters)
            return info

    def get_download_url(self, pickcode: str, user_agent: str) -> str:
        """
        获取 115 直链（缓存优先 + single-flight 去重）。

        :param pickcode: 文件提取码
        :param user_agent: 请求方 UA（直链绑定此 UA）
        :return: 直链
        :raises U115NotFound: 无法获取直链
        """
        ua = (user_agent or DEFAULT_USER_AGENT).strip()
        key = _cache_key(pickcode, ua)
        cached = self._cache.get(key)
        if cached:
            self._last_cached = True
            with self._risk_lock:
                self._counters["cache_hits"] += 1
            return str(cached)
        self._last_cached = False
        # 缓存优先：命中缓存的直链在冷却期仍可使用；未命中才受冷却约束
        self._check_cooldown()

        leader, flight = self._flight_begin(key)
        if not leader:
            if not flight["event"].wait(self._singleflight_timeout):
                with self._flight_lock:
                    flight["waiters"] = max(0, int(flight["waiters"]) - 1)
                raise U115RateLimited("等待同一文件换链超时", retry_after=5)
            with self._flight_lock:
                flight["waiters"] = max(0, int(flight["waiters"]) - 1)
                url, error = flight["url"], flight["error"]
                if flight["waiters"] == 0:
                    self._flights.pop(key, None)
            if error is not None:
                raise _copy_u115_error(error)
            with self._risk_lock:
                self._counters["singleflight_waits"] += 1
            return str(url)

        try:
            url = self._fetch_download_url(pickcode, ua, key)
        except BaseException as err:  # noqa: BLE001 - 原样传递给等待者
            self._flight_end(key, flight, None, err)
            raise
        self._flight_end(key, flight, url, None)
        return url

    def _flight_begin(self, key: str) -> Tuple[bool, Dict[str, Any]]:
        """登记一个换链航班；返回 (是否 leader, 航班状态)。"""
        with self._flight_lock:
            flight = self._flights.get(key)
            if flight is None:
                flight = {"event": threading.Event(), "url": None, "error": None, "waiters": 0}
                self._flights[key] = flight
                return True, flight
            flight["waiters"] = int(flight["waiters"]) + 1
            return False, flight

    def _flight_end(self, key: str, flight: Dict[str, Any], url: Optional[str], error: Any) -> None:
        """结束航班并唤醒等待者；无人等待时清理键。"""
        with self._flight_lock:
            flight["url"] = url
            flight["error"] = error
            flight["event"].set()
            if int(flight["waiters"]) == 0:
                self._flights.pop(key, None)

    def _fetch_download_url(self, pickcode: str, ua: str, key: str) -> str:
        """实际执行换链（leader 路径，含一次重试与风控登记）。"""
        cached = self._cache.get(key)
        if cached:
            self._last_cached = True
            with self._risk_lock:
                self._counters["cache_hits"] += 1
            return str(cached)
        self._check_cooldown()
        last_error: Optional[U115Error] = None
        for attempt in range(2):
            try:
                with self._risk_lock:
                    self._counters["chain_attempts"] += 1
                data = self._request_downurl(pickcode, ua)
                url = _extract_first_url(data)
                if not url:
                    raise U115NotFound(f"115 未返回下载地址（pickcode={pickcode}）")
                ttl = _ttl_from_url(url, self._ttl)
                if ttl > 0:
                    self._cache.set(key, url, ttl)
                self._reset_risk()
                logger.debug(f"【CloudStrmKit】115 换链成功：{pickcode} UA={ua[:40]}")
                return url
            except U115RateLimited as err:
                with self._risk_lock:
                    self._counters["chain_failures"] += 1
                code = getattr(err, "code", None)
                if code == 770004:
                    seconds = self._register_risk(code, str(err))
                else:
                    seconds = self._register_short_cooldown(code, str(err), 30)
                raise U115RateLimited(str(err), retry_after=seconds, code=code) from err
            except U115AuthError:
                with self._risk_lock:
                    self._counters["chain_failures"] += 1
                raise
            except U115NotFound:
                raise
            except U115Error as err:
                last_error = err
                if attempt == 0:
                    logger.warning(f"【CloudStrmKit】115 换链失败，0.5 秒后重试：{err}")
                    time.sleep(0.5)
        with self._risk_lock:
            self._counters["chain_failures"] += 1
        raise last_error or U115Error("115 换链失败")

    # ------------------------------------------------------------------
    # 文件查询
    # ------------------------------------------------------------------
    def get_pickcode(self, pan_path: str) -> str:
        """
        按 115 路径查询 pickcode。

        :param pan_path: 115 文件完整路径
        :return: pickcode
        :raises U115NotFound: 文件不存在
        :raises U115Error: 查询失败
        """
        try:
            pan = self._get_pan()
            item = pan.get_item(Path(pan_path))
        except Exception as err:  # noqa: BLE001
            raise U115Error(f"查询 115 文件失败：{err}") from err
        pickcode = getattr(item, "pickcode", None) if item else None
        if not pickcode:
            raise U115NotFound(f"未找到 115 文件：{pan_path}")
        return str(pickcode)

    # ------------------------------------------------------------------
    # 维护
    # ------------------------------------------------------------------
    def clear_cache(self) -> int:
        """
        清空直链缓存。

        :return: 清理条目数
        """
        return self._cache.clear()

    def stats(self) -> Dict[str, Any]:
        """
        返回客户端统计信息。

        :return: 缓存与限频配置
        """
        return {
            "cache": self._cache.stats(),
            "ttl": self._ttl,
            "qps": self._qps,
            "base_url": OPEN_API_BASE,
        }
