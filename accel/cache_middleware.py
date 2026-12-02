"""Cache control middleware for ComfyUI server"""

import json
import os

from aiohttp import web
from typing import Callable, Awaitable

# Time in seconds
ONE_HOUR: int = 3600
ONE_DAY: int = 86400
IMG_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".ppm",
    ".bmp",
    ".pgm",
    ".tif",
    ".tiff",
    ".webp",
)

# CF-ACCEL: 静态资源缓存开关（由 CF-Dep-Manager 控制）
# 中间件每次请求都会执行，因此改开关文件即刻生效，不需要重启 ComfyUI。
# 文件不存在时默认开启（保持优化后的行为）；显式写 enabled=false 才回到原生 no-store。
# 开关文件放在外部工具目录 CF-Dep-Manager\runtime，经 user\cf_runtime 衔接访问；
# 衔接缺失时回退 user，行为与旧版本一致。
_USER_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "user"
)
_RUNTIME_DIR = os.path.join(_USER_DIR, "cf_runtime")
if not os.path.isdir(_RUNTIME_DIR):
    _RUNTIME_DIR = _USER_DIR
_STATIC_FLAG = os.path.join(_RUNTIME_DIR, "cf_static_cache.json")
_static_cache = {"mtime": None, "enabled": True}


def _extensions_cache_enabled() -> bool:
    try:
        st = os.stat(_STATIC_FLAG)
    except OSError:
        return True
    if _static_cache["mtime"] == st.st_mtime_ns:
        return _static_cache["enabled"]

    enabled = True
    try:
        with open(_STATIC_FLAG, "r", encoding="utf-8") as f:
            enabled = bool(json.load(f).get("enabled", True))
    except Exception:
        enabled = True
    _static_cache["mtime"] = st.st_mtime_ns
    _static_cache["enabled"] = enabled
    return enabled


@web.middleware
async def cache_control(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.Response]]
) -> web.Response:
    """Cache control middleware that sets appropriate cache headers based on file type and response status"""
    response: web.Response = await handler(request)

    path_filename = request.path.rsplit("/", 1)[-1]
    is_entry_point = path_filename.startswith("index") and path_filename.endswith(
        ".json"
    )

    if request.path.endswith(".js") or request.path.endswith(".css") or is_entry_point:
        if request.path not in ("/user.css", "/api/userdata/user.css", "/userdata/user.css"):
            # 自定义节点的前端扩展（/extensions/<pkg>/...）动辄上千个文件、几十 MB，
            # 且前端是裸 import() 不带版本号，沿用 no-store 会导致每次刷新全量重下。
            # 因此只对自定义节点的扩展放行缓存；核心扩展 /extensions/core/ 与 /scripts/
            # 以及前端入口文件仍保持 no-store，保证 ComfyUI 本体升级后立即生效。
            # 改动了某个插件的 JS 后，浏览器按一次 Ctrl+F5 强制刷新即可。
            if (
                request.path.startswith("/extensions/")
                and not request.path.startswith("/extensions/core/")
                and _extensions_cache_enabled()
            ):
                response.headers.setdefault("Cache-Control", "public, max-age=86400")
            else:
                response.headers.setdefault("Cache-Control", "no-store")
        return response

    # Early return for non-image files - no cache headers needed
    if not request.path.lower().endswith(IMG_EXTENSIONS):
        return response

    # Handle image files
    if response.status == 404:
        response.headers.setdefault("Cache-Control", f"public, max-age={ONE_HOUR}")
    elif response.status in (200, 201, 202, 203, 204, 205, 206, 301, 308):
        # Success responses and permanent redirects - cache for 1 day
        response.headers.setdefault("Cache-Control", f"public, max-age={ONE_DAY}")
    elif response.status in (302, 303, 307):
        # Temporary redirects - no cache
        response.headers.setdefault("Cache-Control", "no-cache")
    # Note: 304 Not Modified falls through - no cache headers set

    return response
