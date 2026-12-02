# -*- coding: utf-8 -*-
"""CF object_info 加速层（由外部工具 CF-Dep-Manager 控制）

背景
----
ComfyUI 的 GET /object_info 每次请求都会重新遍历全部节点并逐个调用
INPUT_TYPES()，节点多、模型目录大的环境下单次可达数十秒（本机实测 8004 个
节点约 30 秒），而前端每次打开或刷新页面都会请求它一次。

本模块只做一件事：把上一次算好的 JSON 原样存下来，在开关打开时直接返回，
不重新计算。

设计原则（重要）
----------------
1. 开关与参数全部外置在 user/cf_object_info_cache.json，改文件即刻生效，
   不需要重启 ComfyUI，也不需要热重载。
2. 关闭时 try_get() 恒返回 None，主流程与原生 ComfyUI 完全一致。
3. 任何异常一律吞掉并回落到原生逻辑 —— 本模块绝不能让 ComfyUI 起不来。
4. 缓存带 TTL，过期自动重算，避免新下载的模型长时间不出现。

外部工具可以：
- 改 flag 文件的 enabled/ttl 来开关与调参
- bust 加一 = 作废当前缓存
- 请求 GET /object_info_cache/status 查看命中情况
"""

import json
import os
import threading
import time

_BASE = os.path.dirname(os.path.abspath(__file__))
_USER_DIR = os.path.join(_BASE, "user")
# CF-ACCEL: 运行时文件（开关/缓存）统一存放在外部工具目录 CF-Dep-Manager\runtime，
# 这里经 user\cf_runtime 目录衔接（Junction）访问。衔接缺失时自动回退 user，
# 保证任何情况下 ComfyUI 都能正常启动。
_RUNTIME_DIR = os.path.join(_USER_DIR, "cf_runtime")
if not os.path.isdir(_RUNTIME_DIR):
    _RUNTIME_DIR = _USER_DIR

FLAG_PATH = os.path.join(_RUNTIME_DIR, "cf_object_info_cache.json")
DATA_PATH = os.path.join(_RUNTIME_DIR, "cf_object_info_cache.bin")
META_PATH = os.path.join(_RUNTIME_DIR, "cf_object_info_cache.meta.json")

_DEFAULT_CFG = {"enabled": False, "ttl": 300, "bust": 0}

_lock = threading.RLock()
# 配置缓存：靠 flag 文件的 mtime 判断是否被外部改过，避免每帧都读文件
_cfg_cache = {"mtime": None, "cfg": dict(_DEFAULT_CFG)}
# 已加载的缓存内容
_mem = {"payload": None, "meta": None}
_stats = {"hits": 0, "misses": 0, "last_build_ms": 0, "last_hit_ms": 0}


def _safe_int(value, fallback):
    try:
        return int(value)
    except (TypeError, ValueError):
        return fallback


def read_flag():
    """读取开关文件；文件不存在或损坏时返回默认值（关闭）。"""
    try:
        st = os.stat(FLAG_PATH)
    except OSError:
        return dict(_DEFAULT_CFG)

    mtime_ns = st.st_mtime_ns
    with _lock:
        if _cfg_cache["mtime"] == mtime_ns:
            return dict(_cfg_cache["cfg"])

    cfg = dict(_DEFAULT_CFG)
    try:
        with open(FLAG_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            cfg["enabled"] = bool(raw.get("enabled", False))
            cfg["ttl"] = max(0, _safe_int(raw.get("ttl", 300), 300))
            cfg["bust"] = _safe_int(raw.get("bust", 0), 0)
    except Exception:
        # 文件写到一半、编码异常等，一律按关闭处理
        cfg = dict(_DEFAULT_CFG)

    with _lock:
        _cfg_cache["mtime"] = mtime_ns
        _cfg_cache["cfg"] = dict(cfg)
    return cfg


def enabled():
    try:
        return bool(read_flag()["enabled"])
    except Exception:
        return False


def _load_from_disk():
    """把磁盘上的缓存读进内存（只读一次，之后靠 _mem 命中）。"""
    if _mem["payload"] is not None:
        return True
    try:
        with open(DATA_PATH, "rb") as f:
            payload = f.read()
        with open(META_PATH, "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        return False
    if not payload or not isinstance(meta, dict):
        return False
    _mem["payload"] = payload
    _mem["meta"] = meta
    return True


def try_get():
    """命中则返回可以直接作为响应体的 bytes，否则返回 None。"""
    cfg = read_flag()
    if not cfg["enabled"]:
        return None

    t0 = time.time()
    with _lock:
        if not _load_from_disk():
            _stats["misses"] += 1
            return None

        meta = _mem["meta"] or {}
        if meta.get("bust") != cfg["bust"]:
            # 外部要求作废
            _mem["payload"] = None
            _mem["meta"] = None
            _stats["misses"] += 1
            return None

        created = float(meta.get("created", 0) or 0)
        ttl = cfg["ttl"]
        if ttl > 0 and created > 0 and (time.time() - created) > ttl:
            _stats["misses"] += 1
            return None

        payload = _mem["payload"]

    _stats["hits"] += 1
    _stats["last_hit_ms"] = int((time.time() - t0) * 1000)
    return payload


def put(payload, node_count=0, build_ms=0):
    """把刚算出来的 object_info 响应体存下来。开关关闭时不写盘。"""
    if not payload:
        return
    cfg = read_flag()
    if not cfg["enabled"]:
        return

    meta = {
        "created": time.time(),
        "bust": cfg["bust"],
        "size": len(payload),
        "node_count": node_count,
        "build_ms": build_ms,
    }
    with _lock:
        try:
            tmp_data = DATA_PATH + ".tmp"
            with open(tmp_data, "wb") as f:
                f.write(payload)
            os.replace(tmp_data, DATA_PATH)

            tmp_meta = META_PATH + ".tmp"
            with open(tmp_meta, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
            os.replace(tmp_meta, META_PATH)
        except Exception:
            # 存不下来不影响本次请求，下次照样重算
            return
        _mem["payload"] = payload
        _mem["meta"] = meta
        _stats["last_build_ms"] = int(build_ms)


def clear_cache():
    """删除磁盘与内存里的缓存，并把 bust 加一（下次请求必然重算）。"""
    with _lock:
        _mem["payload"] = None
        _mem["meta"] = None
        for path in (DATA_PATH, META_PATH):
            try:
                if os.path.exists(path):
                    os.remove(path)
            except Exception:
                pass
        cfg = read_flag()
        try:
            write_flag(enabled=cfg["enabled"], ttl=cfg["ttl"], bust=cfg["bust"] + 1)
        except Exception:
            pass


def write_flag(enabled=None, ttl=None, bust=None):
    """供外部工具参考；ComfyUI 内部也会在 clear_cache 里用。"""
    cfg = read_flag()
    new_cfg = {
        "enabled": cfg["enabled"] if enabled is None else bool(enabled),
        "ttl": cfg["ttl"] if ttl is None else max(0, _safe_int(ttl, cfg["ttl"])),
        "bust": cfg["bust"] if bust is None else _safe_int(bust, cfg["bust"]),
    }
    os.makedirs(_RUNTIME_DIR, exist_ok=True)
    tmp = FLAG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(new_cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, FLAG_PATH)
    with _lock:
        _cfg_cache["mtime"] = None
    return new_cfg


def status():
    cfg = read_flag()
    info = {
        "installed": True,
        "enabled": cfg["enabled"],
        "ttl": cfg["ttl"],
        "bust": cfg["bust"],
        "cache_exists": False,
        "cache_size": 0,
        "created": 0,
        "age": 0,
        "fresh": False,
        "node_count": 0,
        "build_ms": 0,
        "hits": _stats["hits"],
        "misses": _stats["misses"],
        "last_hit_ms": _stats["last_hit_ms"],
        "flag_path": FLAG_PATH,
        "data_path": DATA_PATH,
        "now": time.time(),
    }
    with _lock:
        _load_from_disk()
        meta = _mem["meta"] or {}
    if meta:
        created = float(meta.get("created", 0) or 0)
        age = max(0.0, time.time() - created) if created else 0.0
        info.update(
            cache_exists=True,
            cache_size=int(meta.get("size", 0) or 0),
            created=created,
            age=round(age, 1),
            node_count=int(meta.get("node_count", 0) or 0),
            build_ms=int(meta.get("build_ms", 0) or 0),
        )
        ttl = cfg["ttl"]
        info["fresh"] = bool(
            meta.get("bust") == cfg["bust"] and (ttl <= 0 or age <= ttl)
        )
    return info


CACHE = status  # 兼容：外部若按对象方式调用
