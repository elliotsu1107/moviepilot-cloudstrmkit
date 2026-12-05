"""pytest 公共夹具：在导入插件包前注入 MoviePilot 宿主模块的最小桩。

插件各模块顶层只依赖少量宿主符号（logger/EventType/MediaType/eventmanager/_PluginBase），
其余宿主模块均为函数内延迟导入，因此这里只需覆盖顶层依赖即可在纯 Python 环境跑单测。
"""

from __future__ import annotations

import logging
import sys
import types
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "plugins.v3"))


def _module(name: str) -> types.ModuleType:
    """注册一个空模块并返回。"""
    module = types.ModuleType(name)
    module.__path__ = []  # type: ignore[attr-defined]
    sys.modules[name] = module
    return module


def _install_stubs() -> None:
    """注入 app 包树与插件依赖的最小桩。"""
    app = _module("app")
    schemas = _module("app.schemas")
    sdk = _module("app.sdk")
    app.schemas = schemas  # type: ignore[attr-defined]
    app.sdk = sdk  # type: ignore[attr-defined]

    # app.schemas.types：MediaType / EventType
    types_module = _module("app.schemas.types")

    class MediaType:
        MOVIE = "movie"
        TV = "tv"

    class EventType:
        TransferComplete = "TransferComplete"

    types_module.MediaType = MediaType  # type: ignore[attr-defined]
    types_module.EventType = EventType  # type: ignore[attr-defined]
    schemas.types = types_module  # type: ignore[attr-defined]

    # app.sdk.logging：logger
    logging_module = _module("app.sdk.logging")
    logging_module.logger = logging.getLogger("cloudstrmkit-tests")  # type: ignore[attr-defined]
    sdk.logging = logging_module  # type: ignore[attr-defined]

    # app.sdk.events：eventmanager
    events_module = _module("app.sdk.events")

    class _EventManager:
        def register(self, *args, **kwargs):
            def decorator(func):
                return func

            return decorator

    events_module.eventmanager = _EventManager()  # type: ignore[attr-defined]
    sdk.events = events_module  # type: ignore[attr-defined]

    # app.sdk.plugin：_PluginBase
    plugin_module = _module("app.sdk.plugin")

    class _PluginBase:
        plugin_name = ""
        plugin_desc = ""
        plugin_version = ""
        plugin_author = ""
        plugin_icon = ""
        plugin_config_prefix = ""
        plugin_order = 0
        auth_level = 0

        def __init__(self, *args, **kwargs) -> None:  # noqa: D401 - 测试桩
            pass

    plugin_module._PluginBase = _PluginBase  # type: ignore[attr-defined]
    sdk.plugin = plugin_module  # type: ignore[attr-defined]


_install_stubs()
