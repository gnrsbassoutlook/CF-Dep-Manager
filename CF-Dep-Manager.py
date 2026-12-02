import gradio as gr
import subprocess
import os
import sys
import glob
import json
import re
import time
import shutil
import tempfile
import configparser
import argparse
from datetime import datetime

# ---------------------- 路径与配置管理 ----------------------
CURRENT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(CURRENT_DIR, "cdm_config.json")
ACCEL_PATCH_DIR = os.path.join(CURRENT_DIR, "accel")
DEFAULT_PORT = 8186


def load_saved_port() -> int:
    """读取保存的端口配置，若无则使用默认端口 8186"""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return int(data.get("port", DEFAULT_PORT))
        except:
            pass
    return DEFAULT_PORT


# 换电脑时的兜底默认值：只影响界面初始值，界面上改一次就会被记住
DEFAULT_PYTHON_DIR = r"E:\ComfyUI\python"
DEFAULT_NODES_DIR = r"E:\ComfyUI\ComfyUI\custom_nodes"
DEFAULT_COMFY_URL = "http://127.0.0.1:8188"


def load_saved_config() -> dict:
    """读取本机配置（Python 目录 / 插件目录 / ComfyUI 地址）。

    这些值随机器而变，因此只存本地 cdm_config.json（已被 .gitignore 排除），
    不进仓库；换电脑后第一次打开是默认值，改一次即记住。
    """
    data = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            data = raw
    except Exception:
        data = {}
    return {
        "python_dir": str(data.get("python_dir") or DEFAULT_PYTHON_DIR),
        "custom_nodes": str(data.get("custom_nodes") or DEFAULT_NODES_DIR),
        "comfy_url": str(data.get("comfy_url") or DEFAULT_COMFY_URL),
    }


def update_config(**kwargs) -> None:
    """只更新传入的非空键，其余配置（尤其是端口）保持不动。"""
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        if not isinstance(cfg, dict):
            cfg = {}
    except Exception:
        cfg = {}
    for k, v in kwargs.items():
        if isinstance(v, str):
            v = v.strip()
        if v:
            cfg[k] = v
    try:
        tmp = CONFIG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_FILE)
    except Exception:
        # 配置写不进去不影响使用，下次启动仍是默认值
        pass


def save_and_sync_port(new_port) -> str:
    """保存端口到 json，并同步修改同目录下的 launch_cdm.bat"""
    try:
        new_port = int(new_port)
        if not (1024 <= new_port <= 65535):
            return "❌ 端口范围应在 1024 ~ 65535 之间！"
    except (ValueError, TypeError):
        return "❌ 请输入有效的数字端口号！"

    # 1. 保存到 cdm_config.json
    try:
        cfg = {}
        if os.path.exists(CONFIG_FILE):
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        cfg["port"] = new_port
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=4)
    except Exception as e:
        return f"❌ 写入配置文件失败: {str(e)}"

    # 2. 同步修改同目录下的 bat 脚本 (launch_cdm.bat 或 launch.bat)
    bat_synced = False
    bat_candidates = ["launch_cdm.bat", "launch.bat"]
    for bat_name in bat_candidates:
        bat_path = os.path.join(CURRENT_DIR, bat_name)
        if os.path.isfile(bat_path):
            try:
                with open(bat_path, "r", encoding="utf-8", errors="replace") as f:
                    bat_content = f.read()

                # 替换 set "PORT=xxxx" 或 http://127.0.0.1:xxxx
                bat_content = re.sub(r'set\s+"PORT=\d+"', f'set "PORT={new_port}"', bat_content)
                bat_content = re.sub(r'127\.0\.0\.1:\d+', f'127.0.0.1:{new_port}', bat_content)

                with open(bat_path, "w", encoding="utf-8") as f:
                    f.write(bat_content)
                bat_synced = True
            except Exception as e:
                return f"⚠️ 端口已记录，但同步修改 {bat_name} 失败: {str(e)}"

    bat_msg = "✅ `launch_cdm.bat` 已同步修改！" if bat_synced else "ℹ️ 未在同级目录找到 bat 文件（已仅保存配置）。"
    return (
        f"🎉 **端口已成功修改为 `{new_port}`！**\n\n"
        f"{bat_msg}\n\n"
        f"⚠️ **请关闭当前命令终端黑窗口，重新双击运行 `launch_cdm.bat` 重启生效！**"
    )


# ---------------------- 核心业务函数 ----------------------
def get_python_exe(python_dir: str) -> str:
    return os.path.join(python_dir.strip(), "python.exe")


def get_pip_list(python_dir: str):
    python_exe = get_python_exe(python_dir)
    if not os.path.exists(python_exe):
        return f"错误：找不到 Python 可执行文件\n{python_exe}", {}, []

    try:
        result = subprocess.run(
            [python_exe, "-m", "pip", "list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace"
        )
        raw = result.stdout + result.stderr

        pkg_dict = {}
        pkg_list = []
        data_rows = []

        for line in raw.splitlines():
            line = line.strip()
            if not line or "---" in line or line.lower().startswith("package"):
                continue
            parts = line.split()
            if len(parts) >= 2:
                name, ver = parts[0], parts[1]
                pkg_dict[name.lower()] = ver
                pkg_list.append(name)
                data_rows.append((name, ver))

        if data_rows:
            max_name_len = max(len(n) for n, _ in data_rows)
            header = f"{'Package'.ljust(max_name_len)}    {'Version'.rjust(15)}"
            separator = f"{'-' * max_name_len}    {'-' * 15}"
            body = [f"{n.ljust(max_name_len)}    {v.rjust(15)}" for n, v in data_rows]
            formatted = "\n".join([header, separator] + body)
        else:
            formatted = raw

        return formatted, pkg_dict, sorted(pkg_list)
    except Exception as e:
        return f"执行出错：{str(e)}", {}, []


def install_package(python_dir: str, package_name: str, no_deps: bool) -> str:
    python_exe = get_python_exe(python_dir)
    if not os.path.exists(python_exe):
        return f"错误：找不到 Python 可执行文件\n{python_exe}"

    if isinstance(package_name, list):
        package_name = package_name[0] if package_name else ""
    package_name = package_name.strip()
    if not package_name:
        return "请先选择或输入要安装的依赖包名"

    cmd = [python_exe, "-m", "pip", "install", package_name]
    if no_deps:
        cmd.append("--no-deps")

    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            encoding="utf-8", errors="replace"
        )
        return result.stdout + "\n" + result.stderr
    except Exception as e:
        return f"安装出错：{str(e)}"


def uninstall_package(python_dir: str, package_name: str) -> str:
    python_exe = get_python_exe(python_dir)
    if not os.path.exists(python_exe):
        return f"错误：找不到 Python 可执行文件\n{python_exe}"

    if isinstance(package_name, list):
        package_name = package_name[0] if package_name else ""
    package_name = package_name.strip()
    if not package_name:
        return "请先选择或输入要卸载的依赖包名"

    cmd = [python_exe, "-m", "pip", "uninstall", package_name, "-y"]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True,
            encoding="utf-8", errors="replace"
        )
        return result.stdout + "\n" + result.stderr
    except Exception as e:
        return f"卸载出错：{str(e)}"


def scan_custom_requirements(custom_nodes_dir: str):
    if not os.path.isdir(custom_nodes_dir):
        return [], {"错误": f"插件目录不存在：{custom_nodes_dir}"}

    pattern = os.path.join(custom_nodes_dir, "**", "requirements*.txt")
    req_files = sorted(set(glob.glob(pattern, recursive=True)))

    if not req_files:
        return [], {"提示": "未找到任何 requirements 相关文件"}

    file_list = []
    content_map = {}
    for fp in req_files:
        rel = os.path.relpath(fp, custom_nodes_dir)
        file_list.append(rel)
        try:
            with open(fp, "r", encoding="utf-8", errors="replace") as f:
                content_map[rel] = f.read()
        except Exception as e:
            content_map[rel] = f"读取失败：{str(e)}"

    return file_list, content_map


def get_plugin_git_url(custom_nodes_dir: str, file_rel_path: str) -> str:
    plugin_dir_name = os.path.dirname(file_rel_path)
    if not plugin_dir_name:
        return ""
    plugin_full_path = os.path.join(custom_nodes_dir, plugin_dir_name)
    return extract_repo_url(plugin_full_path)


def read_git_url_from_config(plugin_dir: str) -> str:
    git_config = os.path.join(plugin_dir, ".git", "config")
    if not os.path.isfile(git_config):
        return ""
    try:
        config = configparser.ConfigParser()
        config.read(git_config, encoding="utf-8")
        if 'remote "origin"' in config:
            url = config['remote "origin"'].get("url", "")
            if url:
                if url.startswith("git@"):
                    url = url.replace("git@github.com:", "https://github.com/")
                if url.endswith(".git"):
                    url = url[:-4]
                return url.rstrip("/")
    except:
        pass
    return ""


def extract_repo_url(plugin_dir: str) -> str:
    if not os.path.isdir(plugin_dir):
        return ""

    manifest_path = os.path.join(plugin_dir, "manifest.json")
    if os.path.isfile(manifest_path):
        try:
            with open(manifest_path, "r", encoding="utf-8", errors="replace") as f:
                data = json.load(f)
            repo = data.get("repository", "")
            if isinstance(repo, dict):
                repo = repo.get("url", "")
            elif isinstance(repo, list) and repo:
                repo = repo[0]
            if isinstance(repo, str) and repo.startswith("http"):
                return repo.rstrip("/")
        except:
            pass

    init_path = os.path.join(plugin_dir, "__init__.py")
    if os.path.isfile(init_path):
        try:
            with open(init_path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
            patterns = [
                r'GITHUB_REPO\s*=\s*[\'"](.+?)[\'"]',
                r'REPO_URL\s*=\s*[\'"](.+?)[\'"]',
                r'__github__\s*=\s*[\'"](.+?)[\'"]',
                r'github\.com/[^\s"\'<>]+'
            ]
            for pat in patterns:
                match = re.search(pat, content, re.IGNORECASE)
                if match:
                    url = match.group(0) if pat.startswith(r'github') else match.group(1)
                    if not url.startswith("http"):
                        url = "https://" + url
                    return url.rstrip("/")
        except:
            pass

    url = read_git_url_from_config(plugin_dir)
    if url:
        return url

    git_dir = os.path.join(plugin_dir, ".git")
    if os.path.isdir(git_dir):
        try:
            result = subprocess.run(
                ["git", "remote", "get-url", "origin"],
                cwd=plugin_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace"
            )
            url = result.stdout.strip()
            if url.startswith("git@"):
                url = url.replace("git@github.com:", "https://github.com/")
            if url.endswith(".git"):
                url = url[:-4]
            if url:
                return url.rstrip("/")
        except:
            pass

    return ""


def scan_all_plugin_git(custom_nodes_dir: str):
    if not os.path.isdir(custom_nodes_dir):
        return 0, 0, []

    total = 0
    git_plugins = []

    for item in sorted(os.listdir(custom_nodes_dir)):
        item_path = os.path.join(custom_nodes_dir, item)
        if not os.path.isdir(item_path):
            continue
        total += 1
        
        url = extract_repo_url(item_path)
        if url:
            git_plugins.append((item, url))

    return total, len(git_plugins), git_plugins


def build_git_links_md(plugin_list):
    if not plugin_list:
        return "*未找到匹配的插件*"
    lines = []
    for name, url in plugin_list:
        lines.append(f'- <span style="font-size: 1.15em;">[{name}]({url}){{target=_blank}}</span>')
    return "\n".join(lines)


def parse_version(ver_str: str):
    try:
        ver_str = ver_str.strip()
        m = re.match(r'(\d+(?:\.\d+)*)', ver_str)
        if not m:
            return (0,)
        return tuple(int(p) for p in m.group(1).split('.'))
    except:
        return (0,)


def check_version_constraint(current_ver: str, constraint: str) -> bool:
    if not constraint or not current_ver or current_ver == "未安装":
        return True
    
    current = parse_version(current_ver)
    constraint = constraint.strip()
    
    match = re.match(r'(==|>=|<=|>|<|~=|!=)\s*(.+)', constraint)
    if not match:
        op = '>='
        ver = constraint
    else:
        op, ver = match.groups()
    
    target = parse_version(ver)
    
    if op == '==':
        return current == target
    elif op == '>=':
        return current >= target
    elif op == '<=':
        return current <= target
    elif op == '>':
        return current > target
    elif op == '<':
        return current < target
    elif op == '!=':
        return current != target
    elif op == '~=':
        return current >= target and current[0] == target[0]
    else:
        return True


def find_package_in_plugins(pkg_name: str, content_map: dict, current_version: str = ""):
    if isinstance(pkg_name, list):
        pkg_name = pkg_name[0] if pkg_name else ""
    if not pkg_name.strip() or not content_map:
        return []

    pkg_lower = pkg_name.strip().lower()
    choices = []

    for file_path, content in content_map.items():
        ver_info = ""
        constraint_str = ""
        for line in content.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name_part = line
            for sep in ["==", ">=", "<=", "~=", "!="]:
                if sep in line:
                    idx = line.find(sep)
                    name_part = line[:idx]
                    constraint_str = line[idx:]
                    break
            else:
                name_part = line
                constraint_str = ""
            
            if name_part.strip().lower() == pkg_lower:
                ver_info = line.strip()
                break
        if ver_info:
            display_text = f"{file_path}    {ver_info}"
            if current_version and current_version != "未安装":
                if not check_version_constraint(current_version, constraint_str):
                    display_text = f"⚠️ 冲突  {display_text}"
            choices.append((display_text, file_path))

    return choices


# ---------------------- 临时文件 / 垃圾文件管理 ----------------------
try:
    from send2trash import send2trash as _send2trash
except Exception:
    _send2trash = None

LAUNCHER_EXE_NAME = "绘世启动器.exe"
LAUNCHER_PREF_REL = os.path.join(".launcher", "preference.json")

COMFY_ARG_KEYS = [
    "--temp-directory",
    "--output-directory",
    "--input-directory",
    "--user-directory",
    "--base-directory",
]

TEMP_CATEGORIES = [
    ("🖼️ 预览图 / 图片", {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff", ".gif"}),
    ("🎬 视频", {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v"}),
    ("🎵 音频", {".wav", ".mp3", ".flac", ".ogg", ".m4a"}),
    ("🧩 数据 / 文本", {".json", ".txt", ".csv", ".yaml", ".yml", ".log"}),
]


def fmt_size(size) -> str:
    try:
        size = float(size)
    except (TypeError, ValueError):
        return "—"
    if size < 1024:
        return f"{size:.0f} B"
    for unit in ("KB", "MB", "GB", "TB"):
        size /= 1024.0
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}" if size < 10 else f"{size:.1f} {unit}"
    return f"{size:.1f} TB"


def fmt_time(ts) -> str:
    if not ts:
        return "—"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, ValueError, OverflowError):
        return "—"


def _is_inside(child: str, parent: str) -> bool:
    """判断 child 是否位于 parent 之内（含 parent 本身），Windows 下不区分大小写"""
    if not child or not parent:
        return False
    c = os.path.normcase(os.path.abspath(child)).rstrip("\\/")
    p = os.path.normcase(os.path.abspath(parent)).rstrip("\\/")
    if not p:
        return False
    return c == p or c.startswith(p + os.sep)


def find_launcher_root(paths):
    """从给定目录向上查找秋叶（绘世）启动器根目录"""
    for start in paths:
        if not start:
            continue
        cur = os.path.abspath(start.strip().strip('"'))
        if os.path.isfile(cur):
            cur = os.path.dirname(cur)
        for _ in range(5):
            if os.path.isfile(os.path.join(cur, LAUNCHER_PREF_REL)):
                return cur
            if os.path.isfile(os.path.join(cur, LAUNCHER_EXE_NAME)):
                return cur
            parent = os.path.dirname(cur)
            if parent == cur:
                break
            cur = parent
    return ""


def parse_extra_args(extra: str) -> dict:
    """从启动器的 extra_args 字符串里提取 --temp-directory 等参数"""
    found = {}
    if not extra:
        return found
    for key in COMFY_ARG_KEYS:
        pattern = re.escape(key) + r'(?:\s*=\s*|\s+)(?:"([^"]*)"|\'([^\']*)\'|([^\s"\']+))'
        match = re.search(pattern, extra)
        if match:
            value = next((g for g in match.groups() if g is not None), "")
            if value:
                found[key] = value
    return found


def resolve_comfy_context(python_dir: str, custom_nodes_dir: str) -> dict:
    """
    根据启动器配置推导 ComfyUI 的真实目录结构。
    注意：ComfyUI 的 main.py 会把 --temp-directory 指向的目录再拼上 "temp" 子目录，
    所以 D:\\ComfyUI-TEMP 实际生效的是 D:\\ComfyUI-TEMP\\temp。
    """
    python_dir = (python_dir or "").strip().strip('"')
    nodes = (custom_nodes_dir or "").strip().strip('"')
    comfy_base = ""
    if nodes:
        if os.path.basename(nodes.rstrip("\\/")).lower() == "custom_nodes":
            comfy_base = os.path.dirname(nodes.rstrip("\\/"))
        elif os.path.isdir(os.path.join(nodes, "custom_nodes")):
            comfy_base = nodes

    launcher_root = find_launcher_root([nodes, python_dir])
    extra_args = ""
    pref_path = ""
    if launcher_root:
        pref_path = os.path.join(launcher_root, LAUNCHER_PREF_REL)
        try:
            with open(pref_path, "r", encoding="utf-8", errors="replace") as f:
                pref = json.load(f)
            extra_args = (pref.get("args") or {}).get("extra_args") or ""
        except Exception:
            extra_args = ""

    comfy_base = os.path.normpath(comfy_base) if comfy_base else ""
    args = parse_extra_args(extra_args)
    default_temp = os.path.join(comfy_base, "temp") if comfy_base else ""

    temp_arg = args.get("--temp-directory", "")
    if temp_arg:
        temp_dir = os.path.normpath(os.path.join(os.path.abspath(temp_arg), "temp"))
        temp_source = f"启动器自定义参数：`--temp-directory {temp_arg}`（ComfyUI 会自动追加 temp 子目录）"
    else:
        temp_dir = default_temp
        temp_source = "未检测到 `--temp-directory`，使用 ComfyUI 默认 temp 目录"

    out_arg = args.get("--output-directory", "")
    output_dir = os.path.normpath(os.path.abspath(out_arg)) if out_arg else (
        os.path.join(comfy_base, "output") if comfy_base else "")

    return {
        "python_dir": python_dir,
        "custom_nodes": nodes,
        "comfy_base": comfy_base,
        "launcher_root": launcher_root,
        "pref_path": pref_path,
        "extra_args": extra_args,
        "args": args,
        "temp_dir": temp_dir,
        "temp_source": temp_source,
        "default_temp": default_temp,
        "temp_is_custom": bool(temp_arg),
        "output_dir": output_dir,
    }


def scan_directory(root: str, top_n: int = 10) -> dict:
    """统计目录体积、文件数、类型分布、时间分布、最大文件"""
    result = {
        "size": 0, "files": 0, "dirs": 0,
        "newest": 0, "oldest": 0,
        "cats": {}, "top": [], "ages": [0, 0, 0, 0],
        "errors": 0, "empty_dirs": [],
    }
    if not root or not os.path.isdir(root):
        return result

    def _on_error(_err):
        result["errors"] += 1

    now = time.time()
    root_abs = os.path.abspath(root)
    big_files = []

    for dirpath, dirnames, filenames in os.walk(root, onerror=_on_error):
        result["dirs"] += len(dirnames)
        if not filenames and not dirnames and os.path.abspath(dirpath) != root_abs:
            result["empty_dirs"].append(dirpath)
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp)
            except OSError:
                result["errors"] += 1
                continue
            size, mtime = st.st_size, st.st_mtime
            result["size"] += size
            result["files"] += 1
            if mtime > result["newest"]:
                result["newest"] = mtime
            if not result["oldest"] or mtime < result["oldest"]:
                result["oldest"] = mtime

            ext = os.path.splitext(fn)[1].lower()
            cat = "📦 其他"
            for label, exts in TEMP_CATEGORIES:
                if ext in exts:
                    cat = label
                    break
            c = result["cats"].setdefault(cat, {"count": 0, "size": 0})
            c["count"] += 1
            c["size"] += size

            age = now - mtime
            if age < 86400:
                result["ages"][0] += 1
            elif age < 7 * 86400:
                result["ages"][1] += 1
            elif age < 30 * 86400:
                result["ages"][2] += 1
            else:
                result["ages"][3] += 1

            big_files.append((size, fp))

    big_files.sort(key=lambda x: x[0], reverse=True)
    result["top"] = big_files[:top_n]
    return result


def _comfy_is_running(ports=(8188, 8189)) -> bool:
    """粗略判断 ComfyUI 是否在运行（仅检查本地默认端口是否监听）"""
    import socket
    for port in ports:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return True
        except OSError:
            continue
    return False


def _render_temp_panel(ctx: dict):
    """生成临时目录概览（路径、来源、体积、分类、最大文件、其他位置）"""
    temp_dir = ctx["temp_dir"]
    exists = bool(temp_dir) and os.path.isdir(temp_dir)

    head = ["#### 📍 临时目录定位"]
    if not ctx["comfy_base"]:
        head.append("⚠️ 未能识别 ComfyUI 主目录，请检查上方「插件目录」是否指向 `...\\ComfyUI\\custom_nodes`。")

    head.append(f"- **临时目录**：`{temp_dir or '未识别'}`")
    head.append(f"- **判定依据**：{ctx['temp_source']}")
    if ctx["launcher_root"]:
        head.append(f"- **启动器根目录**：`{ctx['launcher_root']}`")
        head.append(f"- **配置文件**：`{ctx['pref_path']}`")
    else:
        head.append("- **启动器配置**：未找到 `.launcher/preference.json`，按 ComfyUI 默认规则推导")
    if ctx["extra_args"]:
        head.append(f"- **启动器自定义参数原文**：`{ctx['extra_args']}`")
    if ctx["output_dir"]:
        head.append(f"- **输出目录**：`{ctx['output_dir']}`（非临时文件，未纳入清理）")
    head.append(f"- **目录状态**：{'✅ 存在' if exists else '❌ 不存在（ComfyUI 首次运行会自动创建）'}")
    if _comfy_is_running():
        head.append("- ⚠️ 检测到 **ComfyUI 可能正在运行**（8188 端口已监听），建议先关闭再清理，避免文件被占用")

    if not exists:
        return ("\n".join(head), "—", "—", "")

    stat = scan_directory(temp_dir)
    head.append("")
    head.append("#### 📊 占用概览")
    head.append(f"- **总占用**：**{fmt_size(stat['size'])}**（{stat['files']} 个文件，{stat['dirs']} 个子目录）")
    head.append(f"- **文件时间**：最早 {fmt_time(stat['oldest'])} ／ 最新 {fmt_time(stat['newest'])}")
    head.append(
        f"- **时间分布**：24 小时内 {stat['ages'][0]} 个 ／ 1-7 天 {stat['ages'][1]} 个 ／ "
        f"7-30 天 {stat['ages'][2]} 个 ／ 30 天以上 {stat['ages'][3]} 个"
    )
    if stat["errors"]:
        head.append(f"- ⚠️ 有 {stat['errors']} 个文件无法读取（可能被占用）")

    if stat["files"] == 0:
        cat_md = "*目录是空的，没有需要清理的内容。*"
        top_md = "*—*"
    else:
        rows = ["| 类型 | 文件数 | 占用 |", "| --- | ---: | ---: |"]
        for label, _ in TEMP_CATEGORIES:
            data = stat["cats"].get(label)
            if data:
                rows.append(f"| {label} | {data['count']} | {fmt_size(data['size'])} |")
        other = stat["cats"].get("📦 其他")
        if other:
            rows.append(f"| 📦 其他 | {other['count']} | {fmt_size(other['size'])} |")
        rows.append(f"| **合计** | **{stat['files']}** | **{fmt_size(stat['size'])}** |")
        cat_md = "\n".join(rows)

        top_rows = ["| # | 大小 | 文件 |", "| ---: | ---: | --- |"]
        for i, (size, fp) in enumerate(stat["top"], 1):
            rel = os.path.relpath(fp, temp_dir)
            top_rows.append(f"| {i} | {fmt_size(size)} | `{rel}` |")
        top_md = "\n".join(top_rows)

    other_md = []
    if ctx["temp_is_custom"] and ctx["default_temp"] and os.path.isdir(ctx["default_temp"]):
        legacy = scan_directory(ctx["default_temp"], top_n=1)
        if legacy["files"]:
            other_md.append(
                f"🔒 **工作目录内另有历史遗留 temp**：`{ctx['default_temp']}`，"
                f"{fmt_size(legacy['size'])}／{legacy['files']} 个文件，最后修改 {fmt_time(legacy['newest'])}。\n"
                "该目录位于 ComfyUI 工作目录内，本工具**只读不改**，需要清理请手动在资源管理器中删除。"
            )
    if temp_dir and ctx["comfy_base"] and _is_inside(temp_dir, ctx["comfy_base"]):
        other_md.append("⚠️ 当前临时目录位于 ComfyUI 工作目录内，清理时需要额外勾选「允许清理工作目录内的 temp」。")

    return ("\n".join(head), cat_md, top_md, "\n\n".join(other_md))


def refresh_temp_panel(python_dir, custom_nodes_dir):
    try:
        ctx = resolve_comfy_context(python_dir, custom_nodes_dir)
    except Exception as e:
        return f"❌ 解析启动器配置失败：{e}", "", "", "", {}
    head, cat, top, other = _render_temp_panel(ctx)
    return head, cat, top, other, ctx


def _safety_check(path: str) -> str:
    if not path or not os.path.isdir(path):
        return "目录不存在"
    norm = os.path.normpath(os.path.abspath(path))
    if len(norm) <= 3:
        return "拒绝清理磁盘根目录"
    if "temp" not in os.path.basename(norm).lower():
        return "目录名不含 temp，出于安全考虑拒绝清理"
    return ""


def clean_temp_dir(ctx, keep_hours, to_trash, confirmed, allow_in_workdir):
    if not confirmed:
        return "⚠️ 请先勾选「我确认要清理该临时目录」，再点清理。"
    if not ctx or not isinstance(ctx, dict) or not ctx.get("temp_dir"):
        return "⚠️ 请先点击「检测并扫描」。"

    path = ctx["temp_dir"]
    err = _safety_check(path)
    if err:
        return f"⛔ 已阻止清理：{err}\n\n路径：`{path}`"

    comfy_base = ctx.get("comfy_base") or ""
    if comfy_base and _is_inside(path, comfy_base) and not allow_in_workdir:
        return (
            f"⛔ 该临时目录位于 ComfyUI 工作目录内（`{comfy_base}`）。\n\n"
            "为保护工作目录，工具默认不动这里。确需清理请勾选「允许清理工作目录内的 temp」。"
        )

    try:
        keep_hours = float(keep_hours or 0)
    except (TypeError, ValueError):
        keep_hours = 0
    deadline = time.time() - keep_hours * 3600

    before = scan_directory(path, top_n=0)
    targets = []
    skipped = 0
    for dirpath, _dirnames, filenames in os.walk(path):
        for fn in filenames:
            fp = os.path.join(dirpath, fn)
            try:
                st = os.stat(fp)
            except OSError:
                continue
            if keep_hours > 0 and st.st_mtime > deadline:
                skipped += 1
                continue
            targets.append((fp, st.st_size))

    if not targets:
        if skipped:
            return (
                f"✅ 按保留策略跳过了 {skipped} 个文件（都是最近 {int(keep_hours)} 小时内修改的），"
                f"没有可清理的内容。"
            )
        return f"✅ 没有需要清理的文件，`{path}` 已是干净状态。"

    use_trash = bool(to_trash)
    trash_note = ""
    if use_trash and _send2trash is None:
        use_trash = False
        trash_note = "ℹ️ 未安装 send2trash，已改为直接删除。\n\n"

    deleted = freed = 0
    failed = []
    for fp, size in targets:
        try:
            if use_trash:
                _send2trash(fp)
            else:
                os.remove(fp)
            deleted += 1
            freed += size
        except Exception as e:
            failed.append(f"`{os.path.basename(fp)}` → {e}")

    removed_dirs = 0
    root_abs = os.path.abspath(path)
    for dirpath, _dirnames, _filenames in os.walk(path, topdown=False):
        if os.path.abspath(dirpath) == root_abs:
            continue
        try:
            if not os.listdir(dirpath):
                os.rmdir(dirpath)
                removed_dirs += 1
        except OSError:
            pass

    after = scan_directory(path, top_n=0)
    lines = [
        f"### {'🗑️ 已移入回收站' if use_trash else '🧹 已删除'}",
        "",
        f"- **目录**：`{path}`",
        f"- **清理文件**：{deleted} 个",
        f"- **释放空间**：**{fmt_size(freed)}**",
    ]
    if skipped:
        lines.append(f"- **按保留策略跳过**：{skipped} 个（{int(keep_hours)} 小时内修改过）")
    if removed_dirs:
        lines.append(f"- **顺带移除空目录**：{removed_dirs} 个")
    if failed:
        lines.append(f"- **失败**：{len(failed)} 个（多为文件被占用）")
        for item in failed[:5]:
            lines.append(f"    - {item}")
    lines.append("")
    lines.append(
        f"清理前 **{fmt_size(before['size'])}**（{before['files']} 个文件） → "
        f"清理后 **{fmt_size(after['size'])}**（{after['files']} 个文件）"
    )
    if use_trash:
        lines.append("")
        lines.append("*文件已进回收站，如需彻底释放空间请清空回收站。*")
    return trash_note + "\n".join(lines)


def open_folder(path: str) -> str:
    path = (path or "").strip().strip('"')
    if not path:
        return "❌ 路径为空，请先扫描。"
    if not os.path.isdir(path):
        return f"❌ 目录不存在：`{path}`"
    try:
        if os.name == "nt":
            os.startfile(path)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
        return f"✅ 已打开：`{path}`"
    except Exception as e:
        return f"❌ 打开失败：{e}"


def open_temp_folder(ctx):
    return open_folder((ctx or {}).get("temp_dir", "") if isinstance(ctx, dict) else "")


def open_output_folder(ctx):
    return open_folder((ctx or {}).get("output_dir", "") if isinstance(ctx, dict) else "")


def _dir_size(root: str):
    total = count = 0
    if not root or not os.path.isdir(root):
        return 0, 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for fn in filenames:
            try:
                total += os.path.getsize(os.path.join(dirpath, fn))
                count += 1
            except OSError:
                pass
    return total, count


def scan_c_disk(python_dir, custom_nodes_dir):
    """
    只排查与 ComfyUI 相关的 C 盘占用。
    为避免越界，本函数不统计、不展示、不修改任何其他软件的临时文件。
    """
    try:
        ctx = resolve_comfy_context(python_dir, custom_nodes_dir)
    except Exception:
        ctx = {}

    home = os.path.expanduser("~")
    sys_temp = tempfile.gettempdir()

    # ---------- 1. ComfyUI 自身的临时目录 ----------
    comfy_temp_rows = []
    temp_dir = ctx.get("temp_dir") or ""
    if temp_dir:
        size, count = _dir_size(temp_dir)
        state = "✅ 外部目录（ComfyUI 实际使用）" if os.path.isdir(temp_dir) else "尚未创建"
        comfy_temp_rows.append((temp_dir, size, count, state))

    legacy_dir = ctx.get("default_temp") or ""
    if ctx.get("temp_is_custom") and legacy_dir and os.path.isdir(legacy_dir):
        size, count = _dir_size(legacy_dir)
        if count:
            comfy_temp_rows.append((legacy_dir, size, count, "🔒 工作目录内历史遗留（只读，不清理）"))

    # ---------- 2. C 盘上 ComfyUI 专属条目 ----------
    # 判定方式：%TEMP% 下名称包含 comfy / torchinductor / triton 的条目，
    # 这三类是 ComfyUI 本体的临时目录与它调用 torch 编译产生的缓存。
    c_drive_items = []
    comfy_keywords = ("comfy", "torchinductor", "triton")
    if os.path.isdir(sys_temp):
        try:
            for item in sorted(os.listdir(sys_temp)):
                low = item.lower()
                if not any(k in low for k in comfy_keywords):
                    continue
                fp = os.path.join(sys_temp, item)
                if os.path.isdir(fp):
                    size, count = _dir_size(fp)
                elif os.path.isfile(fp):
                    try:
                        size, count = os.path.getsize(fp), 1
                    except OSError:
                        size, count = 0, 0
                else:
                    continue
                if size == 0 and count == 0:
                    continue
                if "comfy" in low:
                    note = "ComfyUI 本体 / 节点产生的临时目录"
                elif "torchinductor" in low:
                    note = "torch.compile 编译缓存（ComfyUI 用到编译加速节点时产生）"
                else:
                    note = "Triton 编译缓存（ComfyUI 用到编译加速节点时产生）"
                c_drive_items.append((item, fp, size, count, note))
        except OSError:
            pass

    # ---------- 3. 插件下载模型触发的位置（只读参考） ----------
    cache_targets = [
        ("HuggingFace 缓存", os.path.join(home, ".cache", "huggingface"),
         "ComfyUI 插件通过 huggingface 下载模型 / 分词器时写入"),
        ("ModelScope 缓存", os.path.join(home, ".cache", "modelscope"),
         "ComfyUI 插件通过 modelscope 下载模型时写入"),
        ("torch hub 缓存", os.path.join(home, ".cache", "torch"),
         "torch.hub 下载预训练权重时写入"),
    ]
    cache_rows = []
    for label, path, note in cache_targets:
        if path and os.path.isdir(path):
            size, count = _dir_size(path)
            if count:
                cache_rows.append((label, path, size, count, note))

    # ---------- 渲染 ----------
    lines = ["### 🖥️ C 盘排查（仅 ComfyUI 相关）", ""]
    lines.append(
        "> 只扫描与 ComfyUI 有关的目录和条目：**不列出、不统计、不修改**系统中其他软件的临时文件。"
        "本页仅为查看，不提供任何删除操作。"
    )
    lines.append("")

    lines.append("**结论**")
    if ctx.get("temp_is_custom"):
        lines.append(
            f"- ✅ 临时目录已被启动器参数重定向到 **{temp_dir}**，ComfyUI 的中间图 / 预览图不会再写进 C 盘。"
        )
    else:
        lines.append(
            f"- ⚠️ 未检测到 `--temp-directory`，ComfyUI 临时文件写在 `{temp_dir or 'ComfyUI/temp'}`（工作目录内）。"
        )
    if c_drive_items:
        total_c = sum(i[2] for i in c_drive_items)
        lines.append(
            f"- ⚠️ C 盘 `%TEMP%` 下发现 **{len(c_drive_items)}** 个 ComfyUI / torch 相关条目，"
            f"合计 **{fmt_size(total_c)}**，需要时可自行清理（本工具不动）。"
        )
    else:
        lines.append("- ✅ C 盘 `%TEMP%` 下**未发现**任何 ComfyUI / torch 相关的临时目录，说明临时文件确实只写在 D 盘。")
    if cache_rows:
        total_cache = sum(i[2] for i in cache_rows)
        lines.append(
            f"- ℹ️ 另检测到插件下载模型产生的缓存 **{fmt_size(total_cache)}**（属缓存而非垃圾，删后需重新下载）。"
        )
    lines.append("")

    lines.append("**1️⃣ ComfyUI 临时目录**")
    lines.append("")
    lines.append("| 路径 | 占用 | 文件数 | 状态 |")
    lines.append("| --- | ---: | ---: | --- |")
    for path, size, count, state in comfy_temp_rows:
        lines.append(f"| `{path}` | {fmt_size(size)} | {count} | {state} |")
    if not comfy_temp_rows:
        lines.append("| — | — | — | 未识别到临时目录 |")
    lines.append("")

    lines.append("**2️⃣ C 盘 `%TEMP%` 下与 ComfyUI 相关的条目**")
    lines.append("")
    if c_drive_items:
        lines.append("| 条目 | 占用 | 说明 |")
        lines.append("| --- | ---: | --- |")
        for name, fp, size, count, note in c_drive_items:
            lines.append(f"| `{name}` | {fmt_size(size)} | {note} |")
        lines.append("")
        lines.append(f"*扫描位置：`{sys_temp}`，仅匹配名称含 comfy / torchinductor / triton 的条目。*")
    else:
        lines.append(f"✅ 已扫描 `{sys_temp}`，没有发现 ComfyUI 相关条目。")
    lines.append("")

    if cache_rows:
        lines.append("**3️⃣ 插件下载模型产生的缓存（缓存，非临时垃圾，仅供参考）**")
        lines.append("")
        lines.append("| 位置 | 路径 | 占用 | 说明 |")
        lines.append("| --- | --- | ---: | --- |")
        for label, path, size, count, note in cache_rows:
            lines.append(f"| {label} | `{path}` | {fmt_size(size)}（{count} 个） | {note} |")
        lines.append("")
        lines.append("*这些目录由插件下载行为产生，不属于临时文件；如需释放空间请用对应工具的清理命令，本工具不处理。*")
    return "\n".join(lines)



# ---------------------- ComfyUI 加载加速（object_info 缓存） ----------------------
ACCEL_FLAG_NAME = "cf_object_info_cache.json"


def _runtime_dirs(custom_nodes_dir: str) -> dict:
    """运行时文件的真身目录（本工具目录\\runtime）与 ComfyUI 侧的衔接目录。"""
    root = os.path.dirname(os.path.abspath((custom_nodes_dir or "").rstrip("\\/")))
    user_dir = os.path.join(root, "user")
    return {
        "root": root,
        "user": user_dir,
        "real": os.path.join(CURRENT_DIR, "runtime"),
        "bridge": os.path.join(user_dir, "cf_runtime"),
    }


def ensure_runtime_bridge(custom_nodes_dir: str) -> str:
    """确保 runtime 目录存在，并让 ComfyUI 的 user\\cf_runtime 指向它。

    只是把「文件放哪」统一到工具目录，不影响任何加速逻辑；
    衔接建不起来时 ComfyUI 会读写 user 目录（旧行为），不会不可用。
    """
    d = _runtime_dirs(custom_nodes_dir)
    try:
        os.makedirs(d["real"], exist_ok=True)
    except Exception as exc:
        return f"❌ 无法创建 runtime 目录：{exc}"

    if os.path.isdir(d["bridge"]):
        try:
            if os.path.realpath(d["bridge"]).lower() == os.path.realpath(d["real"]).lower():
                return "✅ 衔接正常"
        except Exception:
            pass
        return f"⚠️ 衔接指向别处：`{os.path.realpath(d['bridge'])}`"

    try:
        r = subprocess.run(
            ["cmd", "/c", "mklink", "/J", d["bridge"], d["real"]],
            capture_output=True,
            text=True,
            timeout=20,
        )
        if r.returncode == 0 and os.path.isdir(d["bridge"]):
            return "✅ 衔接已建立"
        detail = (r.stderr or r.stdout or "").strip()
    except Exception as exc:
        detail = str(exc)
    return f"❌ 衔接创建失败（ComfyUI 退回 user 目录）：{detail}"


# ---------------------- 加速层部署（换电脑 / ComfyUI 更新后一键修复） ----------------------
_SERVER_IMPORT_OLD = """import aiohttp
from aiohttp import web
import logging
"""

_SERVER_IMPORT_NEW = """import aiohttp
from aiohttp import web
import logging

# CF-ACCEL: object_info 加速层（可选，缺失时自动降级为原生行为）
try:
    import object_info_cache as _cf_accel
except Exception:
    _cf_accel = None
"""

_SERVER_HANDLER_OLD = '''        @routes.get("/object_info")
        async def get_object_info(request):
            self.asset_manager.ensure_scan_started()
            with folder_paths.cache_helper:
                out = {}
                for x in nodes.NODE_CLASS_MAPPINGS:
                    try:
                        out[x] = node_info(x)
                    except Exception:
                        logging.error(f"[ERROR] An error occurred while retrieving information for the '{x}' node.")
                        logging.error(traceback.format_exc())
                return web.json_response(out)
'''

_SERVER_HANDLER_NEW = '''        @routes.get("/object_info_cache/status")
        async def get_object_info_cache_status(request):
            # CF-ACCEL: 供外部控制台（CF-Dep-Manager）探测加速层状态
            try:
                if _cf_accel is None:
                    return web.json_response(
                        {"installed": False, "error": "object_info_cache.py 未加载"}
                    )
                return web.json_response(_cf_accel.status())
            except Exception as exc:
                return web.json_response({"installed": False, "error": str(exc)})

        @routes.get("/object_info")
        async def get_object_info(request):
            # CF-ACCEL-BEGIN
            try:
                if _cf_accel is not None:
                    _cf_hit = _cf_accel.try_get()
                    if _cf_hit is not None:
                        return web.Response(body=_cf_hit, content_type="application/json")
            except Exception:
                logging.error("[CF-ACCEL] 命中检查失败，已回退原生逻辑")
                logging.error(traceback.format_exc())
            _cf_t0 = time.time()
            # CF-ACCEL-END
            self.asset_manager.ensure_scan_started()
            with folder_paths.cache_helper:
                out = {}
                for x in nodes.NODE_CLASS_MAPPINGS:
                    try:
                        out[x] = node_info(x)
                    except Exception:
                        logging.error(f"[ERROR] An error occurred while retrieving information for the '{x}' node.")
                        logging.error(traceback.format_exc())
                _cf_resp = web.json_response(out)
                # CF-ACCEL-BEGIN
                try:
                    if _cf_accel is not None:
                        _cf_accel.put(
                            _cf_resp.body, len(out), (time.time() - _cf_t0) * 1000
                        )
                except Exception:
                    logging.error("[CF-ACCEL] 写入缓存失败，本次请求不受影响")
                    logging.error(traceback.format_exc())
                # CF-ACCEL-END
                return _cf_resp
'''


def _backup_file(src: str, tag: str) -> str:
    """把 ComfyUI 原文件备份到工具目录 backups/，返回备份路径（失败返回空串）。"""
    try:
        d = os.path.join(CURRENT_DIR, "backups")
        os.makedirs(d, exist_ok=True)
        dst = os.path.join(d, f"{tag}.{time.strftime('%Y%m%d_%H%M%S')}.bak")
        shutil.copy2(src, dst)
        return dst
    except Exception:
        return ""


def deploy_accel(custom_nodes_dir, base_url=""):
    """把加速层部署到 ComfyUI（幂等）：装模块、换中间件、给 server.py 注入钩子。

    只在本机 ComfyUI 上生效，不联网、不动模型与插件；
    server.py 注入前会做语法校验，校验不过就放弃修改，绝不写坏原文件。
    """
    d = _runtime_dirs(custom_nodes_dir)
    root = d["root"]
    logs = []

    if not os.path.isdir(root):
        return "❌ 找不到 ComfyUI 根目录，请检查「插件目录」是否填对。"

    patch_mod = os.path.join(ACCEL_PATCH_DIR, "object_info_cache.py")
    patch_mw = os.path.join(ACCEL_PATCH_DIR, "cache_middleware.py")
    if not (os.path.isfile(patch_mod) and os.path.isfile(patch_mw)):
        return (
            "❌ 缺少补丁源文件，请确认工具目录下有 `accel\\object_info_cache.py` "
            "与 `accel\\cache_middleware.py`（从 GitHub 完整拉取即可）。"
        )

    # 1) 加速模块
    try:
        shutil.copy2(patch_mod, os.path.join(root, "object_info_cache.py"))
        logs.append("✅ `object_info_cache.py` 已部署到 ComfyUI 根目录")
    except Exception as exc:
        return f"❌ 复制 object_info_cache.py 失败：{exc}"

    # 2) 中间件（先备份再覆盖）
    mw_dst = os.path.join(root, "middleware", "cache_middleware.py")
    mw_bak = _backup_file(mw_dst, "cache_middleware") if os.path.isfile(mw_dst) else ""
    try:
        if not os.path.isdir(os.path.dirname(mw_dst)):
            return "❌ ComfyUI 缺少 middleware 目录，版本可能过旧，请手动处理。"
        shutil.copy2(patch_mw, mw_dst)
        logs.append(
            "✅ `middleware/cache_middleware.py` 已替换"
            + (f"（原文件备份：`{mw_bak}`）" if mw_bak else "")
        )
    except Exception as exc:
        return "\n".join(logs + [f"❌ 替换 cache_middleware.py 失败：{exc}"])

    # 3) server.py 注入
    srv = os.path.join(root, "server.py")
    try:
        with open(srv, "r", encoding="utf-8", newline="") as f:
            raw = f.read()
    except Exception as exc:
        return "\n".join(logs + [f"❌ 读取 server.py 失败：{exc}"])

    # ComfyUI 的 server.py 多为 CRLF，模板是 LF；统一成 LF 做匹配，写回时再还原
    had_crlf = "\r\n" in raw
    src = raw.replace("\r\n", "\n")

    if "CF-ACCEL-BEGIN" in src and "_cf_accel" in src:
        logs.append("⏭ `server.py` 已有加速钩子，跳过注入")
    else:
        if _SERVER_HANDLER_OLD not in src or _SERVER_IMPORT_OLD not in src:
            logs.append(
                "❌ `server.py` 结构与预期不一致（ComfyUI 版本差异），**未做任何修改**。\n\n"
                "可先把 ComfyUI 恢复到官方版本，或在 issue 里反馈 server.py 版本号。"
            )
            logs.append(ensure_runtime_bridge(custom_nodes_dir))
            return "\n\n".join(logs)

        new_src = src.replace(_SERVER_IMPORT_OLD, _SERVER_IMPORT_NEW, 1)
        new_src = new_src.replace(_SERVER_HANDLER_OLD, _SERVER_HANDLER_NEW, 1)
        if had_crlf:
            new_src = new_src.replace("\n", "\r\n")

        tmp = srv + ".cf_accel_tmp"
        try:
            with open(tmp, "w", encoding="utf-8", newline="") as f:
                f.write(new_src)
            import py_compile

            py_compile.compile(tmp, doraise=True)
        except Exception as exc:
            try:
                os.remove(tmp)
            except Exception:
                pass
            logs.append(f"❌ 注入后语法校验失败，已放弃修改：{exc}")
            logs.append(ensure_runtime_bridge(custom_nodes_dir))
            return "\n\n".join(logs)

        srv_bak = _backup_file(srv, "server")
        try:
            os.replace(tmp, srv)
        except Exception as exc:
            try:
                os.remove(tmp)
            except Exception:
                pass
            logs.append(f"❌ 写回 server.py 失败：{exc}")
            logs.append(ensure_runtime_bridge(custom_nodes_dir))
            return "\n\n".join(logs)

        logs.append(
            "✅ `server.py` 已注入加速钩子"
            + (f"（原文件备份：`{srv_bak}`）" if srv_bak else "")
        )

    logs.append(ensure_runtime_bridge(custom_nodes_dir))
    logs.append("**✅ 部署完成，请重启 ComfyUI 后生效。** 刷新页面第一次仍会算一遍，之后命中缓存。")
    return "\n\n".join(logs)


def _accel_paths(custom_nodes_dir: str) -> dict:
    """由插件目录反推 ComfyUI 根目录，以及加速层相关的几个文件位置。

    顺带确保 runtime 目录与 ComfyUI 衔接就绪（幂等，已就绪时只做一次 isdir）。
    """
    ensure_runtime_bridge(custom_nodes_dir)
    d = _runtime_dirs(custom_nodes_dir)
    target = d["bridge"] if os.path.isdir(d["bridge"]) else d["user"]
    return {
        "root": d["root"],
        "runtime": target,
        "real": d["real"],
        "bridge": d["bridge"],
        "flag": os.path.join(target, ACCEL_FLAG_NAME),
        "data": os.path.join(target, "cf_object_info_cache.bin"),
        "meta": os.path.join(target, "cf_object_info_cache.meta.json"),
        "module": os.path.join(d["root"], "object_info_cache.py"),
        "server": os.path.join(d["root"], "server.py"),
    }


def _read_accel_flag(path: str) -> dict:
    cfg = {"enabled": False, "ttl": 300, "bust": 0}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if isinstance(raw, dict):
            cfg["enabled"] = bool(raw.get("enabled", False))
            cfg["ttl"] = int(raw.get("ttl", 300))
            cfg["bust"] = int(raw.get("bust", 0))
    except Exception:
        pass
    return cfg


def _write_accel_flag(path: str, cfg: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _accel_fetch_json(url: str, timeout: float = 3.0):
    import urllib.request

    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def accel_probe(custom_nodes_dir, base_url, ttl):
    """探测加速层安装情况、开关状态、缓存有效期与命中次数。"""
    p = _accel_paths(custom_nodes_dir)
    if not os.path.isdir(p["root"]):
        return "❌ 找不到 ComfyUI 根目录，请检查「插件目录」是否填对。"

    module_ok = os.path.isfile(p["module"])
    inject_ok = False
    try:
        with open(p["server"], "r", encoding="utf-8", errors="ignore") as f:
            inject_ok = "CF-ACCEL-BEGIN" in f.read()
    except Exception:
        pass

    cfg = _read_accel_flag(p["flag"])
    base = (base_url or "").strip().rstrip("/")

    try:
        with open(_static_flag_path(custom_nodes_dir), "r", encoding="utf-8") as f:
            static_on = bool(json.load(f).get("enabled", True))
    except FileNotFoundError:
        static_on = True
    except Exception:
        static_on = True

    try:
        bridge_ok = (
            os.path.isdir(p["bridge"])
            and os.path.realpath(p["bridge"]).lower()
            == os.path.realpath(p["real"]).lower()
        )
    except Exception:
        bridge_ok = False

    rows = [
        ("ComfyUI 根目录", f"`{p['root']}`"),
        ("运行时文件目录", f"`{p['real']}`"),
        (
            "ComfyUI 衔接",
            "✅ user\\cf_runtime → runtime"
            if bridge_ok
            else "⚠️ 未衔接（读写回落到 user 目录）",
        ),
        ("档一 静态资源缓存", "🟢 已开启" if static_on else "⚪ 已关闭"),
        ("加速模块 object_info_cache.py", "✅ 已安装" if module_ok else "❌ 缺失"),
        ("server.py 注入", "✅ 已注入" if inject_ok else "❌ 未注入"),
        ("档二 节点列表缓存", "🟢 **已开启**" if cfg["enabled"] else "⚪ 已关闭"),
        ("缓存有效期", f"{cfg['ttl']} 秒" if cfg["ttl"] else "永不过期"),
        ("作废计数 bust", str(cfg["bust"])),
    ]

    st = None
    try:
        st = _accel_fetch_json(base + "/object_info_cache/status")
        rows.append(("ComfyUI 服务", f"✅ 在线（{base}）"))
    except Exception:
        rows.append(("ComfyUI 服务", f"❌ 连不上（{base}）"))
        rows.append(("缓存详情", "需 ComfyUI 在线才能读取，启动后再点探测"))

    if st and st.get("installed"):
        if st.get("cache_exists"):
            size_text = fmt_size(int(st.get("cache_size", 0) or 0))
            fresh_text = "✅ 有效" if st.get("fresh") else "⚠️ 已过期或已作废"
            rows.append(("缓存文件", f"存在，{size_text}"))
            rows.append(("生成于", f"{float(st.get('age', 0)):.0f} 秒前（{fresh_text}）"))
            rows.append(("缓存节点数", str(st.get("node_count", 0))))
            rows.append(("上次构建耗时", f"{float(st.get('build_ms', 0)) / 1000:.2f} 秒"))
        else:
            rows.append(("缓存文件", "暂无（开启后第一次请求会自动生成）"))
        rows.append(("命中 / 未命中", f"{st.get('hits', 0)} / {st.get('misses', 0)} 次"))

    md = ["| 项目 | 状态 |", "| --- | --- |"]
    md += [f"| {k} | {v} |" for k, v in rows]
    md.append("")

    if module_ok and inject_ok and cfg["enabled"]:
        md.append("**✅ 加速已就绪。** 缓存有效时，刷新 ComfyUI 页面会瞬间拿到节点列表。")
    elif module_ok and inject_ok:
        md.append("**⚪ 加速层已装好，当前是关闭状态。** 点「⚡ 开加速」即可生效，无需重启。")
    else:
        md.append(
            "**⚠️ 加速层未安装，或已被 ComfyUI 更新覆盖。** 点上方「📦 部署/修复加速层」，"
            "会自动装模块、替换中间件并给 `server.py` 注入钩子（幂等，可重复点）。"
        )
    return "\n".join(md)


def accel_toggle(custom_nodes_dir, base_url, ttl, on: bool):
    """开 / 关加速：只改开关文件，ComfyUI 下一个请求就按新状态走。"""
    p = _accel_paths(custom_nodes_dir)
    cfg = _read_accel_flag(p["flag"])
    cfg["enabled"] = bool(on)
    try:
        cfg["ttl"] = max(0, int(float(ttl)))
    except Exception:
        pass
    _write_accel_flag(p["flag"], cfg)
    head = (
        "⚡ 已开启加速（立即生效，无需重启 ComfyUI）"
        if on
        else "⏸ 已关闭加速，ComfyUI 回到默认行为"
    )
    return head + "\n\n" + accel_probe(custom_nodes_dir, base_url, ttl)


def accel_clear(custom_nodes_dir, base_url, ttl):
    """作废缓存：bust 加一 + 删掉缓存文件，下次请求必然重算。"""
    p = _accel_paths(custom_nodes_dir)
    cfg = _read_accel_flag(p["flag"])
    cfg["bust"] = int(cfg.get("bust", 0)) + 1
    _write_accel_flag(p["flag"], cfg)

    removed = 0
    for key in ("data", "meta"):
        try:
            if os.path.exists(p[key]):
                os.remove(p[key])
                removed += 1
        except Exception:
            pass

    head = f"🧹 已作废缓存（bust={cfg['bust']}，删除 {removed} 个文件），下次请求会重新计算。"
    return head + "\n\n" + accel_probe(custom_nodes_dir, base_url, ttl)


def accel_warm(custom_nodes_dir, base_url, ttl):
    """先开加速，再主动请求一次 /object_info，把缓存算出来（会阻塞几十秒）。"""
    import urllib.request

    p = _accel_paths(custom_nodes_dir)
    cfg = _read_accel_flag(p["flag"])
    cfg["enabled"] = True
    try:
        cfg["ttl"] = max(0, int(float(ttl)))
    except Exception:
        pass
    _write_accel_flag(p["flag"], cfg)

    base = (base_url or "").strip().rstrip("/")
    t0 = time.time()
    try:
        with urllib.request.urlopen(base + "/object_info", timeout=900) as resp:
            size = len(resp.read())
        cost = time.time() - t0
        head = (
            f"🔥 预热完成：耗时 {cost:.1f} 秒，响应 {fmt_size(size)}。\n\n"
            "缓存已生成，现在刷新 ComfyUI 页面应当秒开。"
        )
    except Exception as exc:
        head = f"❌ 预热失败：{exc}"
    return head + "\n\n" + accel_probe(custom_nodes_dir, base_url, ttl)


def _static_flag_path(custom_nodes_dir: str) -> str:
    p = _accel_paths(custom_nodes_dir)
    return os.path.join(os.path.dirname(p["flag"]), "cf_static_cache.json")


def _disabled_list_path(custom_nodes_dir: str) -> str:
    p = _accel_paths(custom_nodes_dir)
    return os.path.join(os.path.dirname(p["flag"]), "cf_disabled_packages.json")


def static_probe(custom_nodes_dir):
    path = _static_flag_path(custom_nodes_dir)
    try:
        with open(path, "r", encoding="utf-8") as f:
            enabled = bool(json.load(f).get("enabled", True))
        state = "🟢 已开启" if enabled else "⚪ 已关闭"
        return f"**档一（静态资源缓存）**：{state}\n\n开关文件：`{path}`"
    except FileNotFoundError:
        return f"**档一（静态资源缓存）**：🟢 已开启（默认）\n\n开关文件：`{path}`"
    except Exception as exc:
        return f"**档一（静态资源缓存）**：读取失败 {exc}"


def static_toggle(custom_nodes_dir, on: bool):
    """档一：让浏览器缓存插件前端 JS/CSS。只改开关文件，中间件下次请求即生效。"""
    path = _static_flag_path(custom_nodes_dir)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(
                {"enabled": bool(on), "max_age": 86400}, f, ensure_ascii=False, indent=2
            )
        os.replace(tmp, path)
    except Exception as exc:
        return f"❌ 写入开关失败：{exc}"

    head = (
        "⚡ 档一已开启（即时生效，无需重启）"
        if on
        else "⏸ 档一已关闭，回到 ComfyUI 原生 no-store（即时生效）"
    )
    return head + "\n\n" + static_probe(custom_nodes_dir)


def pkg_status(custom_nodes_dir):
    d = os.path.abspath((custom_nodes_dir or "").rstrip("\\/"))
    if not os.path.isdir(d):
        return "❌ 插件目录不存在"
    dis = []
    active = 0
    try:
        for name in sorted(os.listdir(d)):
            full = os.path.join(d, name)
            if not os.path.isdir(full) or name.startswith("."):
                continue
            if name.endswith(".disabled"):
                dis.append(name[:-9])
            else:
                active += 1
    except Exception as exc:
        return f"❌ 读取失败：{exc}"

    md = [
        f"**插件目录**：`{d}`",
        f"**在用**：{active} 个　**已停用**：{len(dis)} 个",
    ]
    if dis:
        md.append("")
        md.append("已停用清单（最多显示 30 个）：")
        md.append("")
        md += [f"- `{n}`" for n in dis[:30]]
        if len(dis) > 30:
            md.append(f"- … 其余 {len(dis) - 30} 个")
        md.append("")
        md.append("*这些变动需要重启 ComfyUI 才生效。*")
    return "\n".join(md)


def pkg_restore(custom_nodes_dir):
    """把当前所有 xxx.disabled 改回原名，并把清单留存以便日后一键重停。"""
    d = os.path.abspath((custom_nodes_dir or "").rstrip("\\/"))
    if not os.path.isdir(d):
        return "❌ 插件目录不存在"

    dis = [
        n
        for n in sorted(os.listdir(d))
        if n.endswith(".disabled") and os.path.isdir(os.path.join(d, n))
    ]
    if dis:
        try:
            with open(_disabled_list_path(d), "w", encoding="utf-8") as f:
                json.dump([n[:-9] for n in dis], f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    ok = 0
    failed = []
    for name in dis:
        src = os.path.join(d, name)
        dst = os.path.join(d, name[:-9])
        if os.path.exists(dst):
            failed.append(name[:-9])
            continue
        try:
            os.rename(src, dst)
            ok += 1
        except Exception:
            failed.append(name[:-9])

    head = f"↩️ 已恢复 {ok} 个插件"
    if failed:
        head += f"，{len(failed)} 个跳过（目标已存在或被占用）"
    head += "。**需重启 ComfyUI 生效。**"
    return head + "\n\n" + pkg_status(d)


def pkg_redisable(custom_nodes_dir):
    """按上次留下的清单重新停用。"""
    d = os.path.abspath((custom_nodes_dir or "").rstrip("\\/"))
    if not os.path.isdir(d):
        return "❌ 插件目录不存在"

    try:
        with open(_disabled_list_path(d), "r", encoding="utf-8") as f:
            names = [str(n) for n in json.load(f)]
    except Exception:
        return (
            "❌ 还没有「上次停用清单」。\n\n"
            "先手动停用一次，或在「恢复全部停用插件」时它会自动记录清单。"
        )

    ok = 0
    missing = []
    for name in names:
        src = os.path.join(d, name)
        dst = src + ".disabled"
        if not os.path.isdir(src):
            missing.append(name)
            continue
        if os.path.exists(dst):
            continue
        try:
            os.rename(src, dst)
            ok += 1
        except Exception:
            missing.append(name)

    head = f"🚫 已停用 {ok} 个插件（清单共 {len(names)} 个）"
    if missing:
        head += f"，{len(missing)} 个未找到或已停用"
    head += "。**需重启 ComfyUI 生效。**"
    return head + "\n\n" + pkg_status(d)


def accel_brief(custom_nodes_dir, base_url=""):
    """档二面板内的即时状态条：一行说清开没开、有效期、缓存有没有、命中几次。"""
    p = _accel_paths(custom_nodes_dir)
    cfg = _read_accel_flag(p["flag"])
    parts = [
        "🟢 档二已开启" if cfg["enabled"] else "⚪ 档二已关闭",
        f"TTL {cfg['ttl']} 秒" if cfg["ttl"] else "永不过期",
    ]

    base = (base_url or "").strip().rstrip("/")
    st = None
    if base:
        try:
            st = _accel_fetch_json(base + "/object_info_cache/status", timeout=2.5)
        except Exception:
            st = None

    if st and st.get("installed"):
        if st.get("cache_exists"):
            size_text = fmt_size(int(st.get("cache_size", 0) or 0))
            fresh = "有效" if st.get("fresh") else "已过期"
            age = float(st.get("age", 0) or 0)
            parts.append(f"缓存 {size_text}（{fresh}，{age:.0f} 秒前）")
            parts.append(f"命中 {st.get('hits', 0)} / 未命中 {st.get('misses', 0)}")
        else:
            parts.append("缓存尚未生成（刷新一次 ComfyUI 网页就会生成）")
    elif base:
        parts.append("ComfyUI 未运行，读不到缓存详情")
    return "**" + "　·　".join(parts) + "**"


def accel_on_ui(d, u, t):
    return accel_toggle(d, u, t, True), accel_brief(d, u)


def accel_off_ui(d, u, t):
    return accel_toggle(d, u, t, False), accel_brief(d, u)


def accel_warm_ui(d, u, t):
    return accel_warm(d, u, t), accel_brief(d, u)


def accel_clear_ui(d, u, t):
    return accel_clear(d, u, t), accel_brief(d, u)


def accel_full_load(custom_nodes_dir, base_url, ttl):
    """页面打开时一次性把四块状态都刷出来。"""
    return (
        accel_probe(custom_nodes_dir, base_url, ttl),
        static_probe(custom_nodes_dir),
        pkg_status(custom_nodes_dir),
        accel_brief(custom_nodes_dir, base_url),
    )


# ---------------------- 界面构建 ----------------------
CURRENT_PORT = load_saved_port()
CFG = load_saved_config()

with gr.Blocks(title="CF-Dep-Manager") as demo:
    gr.Markdown("## CF-Dep-Manager 依赖管理器")

    with gr.Tabs():
        # ==================== Tab 1: 依赖管理 ====================
        with gr.Tab("📦 依赖管理"):
            # 顶部配置栏与折叠端口管理
            with gr.Row():
                python_path = gr.Textbox(label="Python 目录", value=CFG["python_dir"], scale=4)
                custom_nodes_path = gr.Textbox(label="插件目录", value=CFG["custom_nodes"], scale=4)
                refresh_btn = gr.Button("刷新全部", scale=1, variant="primary")

            with gr.Accordion("⚙️ 服务与端口设置", open=False):
                with gr.Row():
                    port_input = gr.Number(
                        label="服务端口号 (Port)",
                        value=CURRENT_PORT,
                        precision=0,
                        scale=2
                    )
                    save_port_btn = gr.Button("保存新端口并同步更新 bat", variant="secondary", scale=2)
                port_sync_result = gr.Markdown("")

            with gr.Row():
                # 左列
                with gr.Column(scale=2):
                    pip_output = gr.Textbox(label="系统依赖列表 (pip list)", lines=14, interactive=False)
                    with gr.Row():
                        export_btn = gr.Button("导出为 TXT")
                    export_file = gr.File(visible=False)

                    gr.Markdown("#### 插件 requirements 文件详情")
                    with gr.Row():
                        req_file_select = gr.Dropdown(
                            label="选择文件",
                            choices=[],
                            filterable=True,
                            allow_custom_value=True,
                            scale=3
                        )
                        scan_req_btn = gr.Button("重新扫描", scale=1)
            
                    plugin_git_link = gr.Markdown("")
                    req_content = gr.Textbox(label="文件内容", lines=10, interactive=False)

                    gr.Markdown("#### 插件 GitHub 仓库一览")
                    git_stats = gr.Markdown("")
                    plugin_search = gr.Textbox(label="搜索插件名称", placeholder="输入关键词过滤，如：layerstyle")
                    all_git_links = gr.Markdown("", height=400)

                # 右列
                with gr.Column(scale=1):
                    gr.Markdown("#### 依赖搜索与操作")
                    pkg_select = gr.Dropdown(
                        label="选择/搜索依赖包",
                        choices=[],
                        filterable=True,
                        allow_custom_value=True
                    )
                    pkg_version = gr.Textbox(label="当前已安装版本", interactive=False)

                    with gr.Row():
                        no_deps_check = gr.Checkbox(label="不安装依赖 (--no-deps)", value=False, scale=2)
                        install_btn = gr.Button("安装", variant="primary", scale=1)
                        uninstall_btn = gr.Button("卸载", variant="stop", scale=1)

                    exec_log = gr.Textbox(label="执行日志", lines=4, interactive=False)

                    gr.Markdown("#### 插件反向查询")
                    plugin_file_select = gr.Dropdown(
                        label="包含该依赖的插件",
                        choices=[],
                        filterable=True,
                        allow_custom_value=True
                    )


        # ==================== Tab: 加载加速 ====================
        with gr.Tab("🚀 加载加速"):
            gr.Markdown(
                "### 🚀 ComfyUI 加载加速（两档独立开关）\n"
                "| 档位 | 加速对象 | 是否需重启 | 副作用 |\n"
                "| --- | --- | --- | --- |\n"
                "| **① 静态资源缓存** | 插件前端 JS/CSS 的重复下载 | ❌ 免重启 | 改插件 JS 后要 Ctrl+F5 |\n"
                "| **② 节点列表缓存** | `/object_info`（本机单次约 30 秒） | ❌ 免重启 | 新模型最多延迟 TTL 秒出现 |\n"
                "| 附：插件停用 | 少加载闲置插件的节点 | ✅ **需重启** | 被停用插件的节点从菜单消失 |\n"
            )
            with gr.Row():
                accel_nodes_path = gr.Textbox(
                    label="插件目录", value=CFG["custom_nodes"], scale=4
                )
                accel_url = gr.Textbox(
                    label="ComfyUI 地址", value=CFG["comfy_url"], scale=3
                )
            with gr.Row():
                accel_probe_btn = gr.Button("🔍 探测全部状态", variant="primary")
                accel_deploy_btn = gr.Button("📦 部署/修复加速层", variant="secondary")
            accel_md = gr.Markdown(
                "点「🔍 探测全部状态」查看当前情况。\n\n"
                "换电脑、或 ComfyUI 更新后加速失效时，点「📦 部署/修复加速层」即可"
                "（会装模块、替换中间件、给 server.py 注入钩子，幂等可重复执行）。"
            )

            with gr.Accordion("① 静态资源缓存（免重启，即时生效）", open=True):
                gr.Markdown(
                    "让浏览器缓存各插件的前端 JS/CSS（24 小时）。关闭即回到 ComfyUI 原生的 "
                    "`no-store` 行为。"
                )
                with gr.Row():
                    static_on_btn = gr.Button("⚡ 开启档一")
                    static_off_btn = gr.Button("⏸ 关闭档一")
                static_md = gr.Markdown("")

            with gr.Accordion("② 节点列表缓存（免重启，即时生效）", open=True):
                gr.Markdown(
                    "把 `/object_info` 的结果存下来复用。开启后第一次请求仍需算一遍"
                    "（本机约 30 秒），之后刷新页面直接返回缓存。"
                )
                with gr.Row():
                    accel_ttl = gr.Number(
                        label="缓存有效期（秒，0 = 永不过期）",
                        value=300,
                        precision=0,
                        scale=2,
                    )
                with gr.Row():
                    accel_on_btn = gr.Button("⚡ 开启档二")
                    accel_off_btn = gr.Button("⏸ 关闭档二")
                    accel_warm_btn = gr.Button("🔥 预热缓存", variant="primary")
                    accel_clear_btn = gr.Button("🧹 清缓存")
                accel2_md = gr.Markdown("**⚪ 档二状态**　·　正在读取…")

            with gr.Accordion("附：闲置插件停用（需重启 ComfyUI）", open=False):
                gr.Markdown(
                    "按清单把插件目录改名为 `xxx.disabled`，ComfyUI 启动时就会跳过它们。"
                    "这档**会让对应节点从菜单消失**，所以单独放在这里，不混进上面两档。"
                )
                with gr.Row():
                    pkg_scan_btn = gr.Button("🔍 统计停用情况")
                    pkg_restore_btn = gr.Button("↩️ 恢复全部停用插件")
                    pkg_redisable_btn = gr.Button("🚫 重新停用（按上次清单）")
                pkg_md = gr.Markdown("")

        # ==================== Tab 2: 临时文件清理 ====================
        with gr.Tab("🗑️ 临时文件清理"):
            gr.Markdown(
                "### 🗑️ ComfyUI 临时文件查看与清理\n"
                "自动读取秋叶（绘世）启动器 `.launcher/preference.json` 中的自定义参数，"
                "按 `--temp-directory` 定位 ComfyUI 真正的临时目录，支持查看占用、打开目录与一键清理。"
            )
            with gr.Row():
                temp_py_path = gr.Textbox(label="Python 目录", value=CFG["python_dir"], scale=4)
                temp_nodes_path = gr.Textbox(
                    label="插件目录（用于推导 ComfyUI 主目录）",
                    value=CFG["custom_nodes"],
                    scale=4
                )
                temp_scan_btn = gr.Button("🔍 检测并扫描", variant="primary", scale=1)

            with gr.Row():
                temp_open_btn = gr.Button("📂 打开临时文件夹", scale=1)
                temp_open_out_btn = gr.Button("📂 打开输出目录（只读）", scale=1)
            temp_open_msg = gr.Markdown("")

            temp_head = gr.Markdown("点击「检测并扫描」开始。")
            with gr.Row():
                with gr.Column(scale=1):
                    temp_cat = gr.Markdown("")
                with gr.Column(scale=1):
                    temp_top = gr.Markdown("")
            temp_other = gr.Markdown("")

            gr.Markdown("#### 🧹 清理临时目录")
            with gr.Row():
                temp_keep_hours = gr.Number(
                    label="保留最近 N 小时内的文件（0 = 全部清理）",
                    value=0,
                    precision=0,
                    scale=2
                )
                temp_to_trash = gr.Checkbox(label="删除到回收站（推荐，可恢复）", value=True, scale=2)
            with gr.Row():
                temp_confirm = gr.Checkbox(label="我确认要清理该临时目录", value=False, scale=2)
                temp_allow_inside = gr.Checkbox(
                    label="允许清理工作目录内的 temp（默认禁止）",
                    value=False,
                    scale=2
                )
                temp_clean_btn = gr.Button("🧹 立即清理", variant="stop", scale=1)
            temp_clean_log = gr.Markdown("")

            with gr.Accordion("🖥️ C 盘占用排查（ComfyUI 会不会在 C 盘留垃圾）", open=False):
                cdisk_btn = gr.Button("🔍 扫描 C 盘常见缓存与临时位置", variant="secondary")
                cdisk_md = gr.Markdown("")

            temp_ctx_state = gr.State({})

    # 状态存储
    pkg_dict_state = gr.State({})
    file_content_state = gr.State({})
    all_git_plugins_state = gr.State([])

    # ---------------------- 事件绑定 ----------------------

    # 保存端口事件
    save_port_btn.click(
        fn=save_and_sync_port,
        inputs=[port_input],
        outputs=[port_sync_result]
    )

    def refresh_all(py_dir, custom_dir):
        try:
            pip_text, pkg_dict, pkg_list = get_pip_list(py_dir)
        except Exception as e:
            pip_text = f"[error] 获取系统依赖失败：{e}"
            pkg_dict = {}
            pkg_list = []

        try:
            req_files, content_map = scan_custom_requirements(custom_dir)
        except Exception as e:
            req_files = []
            content_map = {"[error]": f"扫描插件目录失败：{e}"}

        total, git_count, git_plugins = scan_all_plugin_git(custom_dir)
        stats_text = f"共 **{total}** 个插件，已关联 GitHub：**{git_count}** 个，未识别：**{total - git_count}** 个"
        links_md = build_git_links_md(git_plugins)

        return (
            pip_text,
            pkg_dict,
            gr.update(choices=pkg_list),
            gr.update(choices=req_files),
            content_map,
            "",
            stats_text,
            git_plugins,
            links_md
        )

    refresh_btn.click(
        fn=refresh_all,
        inputs=[python_path, custom_nodes_path],
        outputs=[
            pip_output,
            pkg_dict_state,
            pkg_select,
            req_file_select,
            file_content_state,
            req_content,
            git_stats,
            all_git_plugins_state,
            all_git_links
        ]
    )

    def filter_git_plugins(keyword, plugin_list):
        if not keyword.strip():
            return build_git_links_md(plugin_list)
        kw = keyword.strip().lower()
        filtered = [(n, u) for n, u in plugin_list if kw in n.lower()]
        return build_git_links_md(filtered)

    plugin_search.input(
        fn=filter_git_plugins,
        inputs=[plugin_search, all_git_plugins_state],
        outputs=[all_git_links]
    )

    def on_pkg_select(selected_pkg, pkg_dict, content_map):
        if isinstance(selected_pkg, list):
            selected_pkg = selected_pkg[0] if selected_pkg else ""
        if not selected_pkg:
            return "", gr.update(choices=[])
        
        ver = pkg_dict.get(selected_pkg.lower(), "未安装")
        plugin_choices = find_package_in_plugins(selected_pkg, content_map, ver)
        return ver, gr.update(choices=plugin_choices)

    pkg_select.change(
        fn=on_pkg_select,
        inputs=[pkg_select, pkg_dict_state, file_content_state],
        outputs=[pkg_version, plugin_file_select]
    )

    def on_plugin_file_select(selected_file, content_map):
        if isinstance(selected_file, list):
            selected_file = selected_file[0] if selected_file else ""
        if not selected_file:
            return ""
        return content_map.get(selected_file, "")

    plugin_file_select.change(
        fn=on_plugin_file_select,
        inputs=[plugin_file_select, file_content_state],
        outputs=[req_content]
    )

    def show_file_content(selected_file, custom_dir, content_map):
        if isinstance(selected_file, list):
            selected_file = selected_file[0] if selected_file else ""
        if not selected_file:
            return "", ""
        
        content = content_map.get(selected_file, "")
        git_url = get_plugin_git_url(custom_dir, selected_file)
        if git_url:
            link_md = f"**🔗 插件 GitHub 主页：[{git_url}]({git_url}){{target=_blank}}**"
        else:
            link_md = "*未检测到 Git 仓库地址*"
        return content, link_md

    req_file_select.change(
        fn=show_file_content,
        inputs=[req_file_select, custom_nodes_path, file_content_state],
        outputs=[req_content, plugin_git_link]
    )

    install_btn.click(
        fn=install_package,
        inputs=[python_path, pkg_select, no_deps_check],
        outputs=[exec_log]
    )

    uninstall_btn.click(
        fn=uninstall_package,
        inputs=[python_path, pkg_select],
        outputs=[exec_log]
    )

    def export_txt(pip_text):
        if not pip_text or not pip_text.strip():
            return gr.update(visible=False)
        save_path = "pip_list_export.txt"
        with open(save_path, "w", encoding="utf-8") as f:
            f.write(pip_text)
        return gr.update(value=save_path, visible=True)

    export_btn.click(fn=export_txt, inputs=[pip_output], outputs=[export_file])

    def rescan_plugins(custom_dir):
        try:
            req_files, content_map = scan_custom_requirements(custom_dir)
            total, git_count, git_plugins = scan_all_plugin_git(custom_dir)
            stats_text = f"共 **{total}** 个插件，已关联 GitHub：**{git_count}** 个，未识别：**{total - git_count}** 个"
            links_md = build_git_links_md(git_plugins)
        except Exception as e:
            req_files = []
            content_map = {"[error]": f"扫描失败：{e}"}
            stats_text = "扫描失败"
            git_plugins = []
            links_md = ""
        return gr.update(choices=req_files), content_map, stats_text, git_plugins, links_md

    scan_req_btn.click(
        fn=rescan_plugins,
        inputs=[custom_nodes_path],
        outputs=[req_file_select, file_content_state, git_stats, all_git_plugins_state, all_git_links]
    )

    # ---------------------- 临时文件清理事件 ----------------------
    temp_scan_btn.click(
        fn=refresh_temp_panel,
        inputs=[temp_py_path, temp_nodes_path],
        outputs=[temp_head, temp_cat, temp_top, temp_other, temp_ctx_state]
    )

    temp_open_btn.click(
        fn=open_temp_folder,
        inputs=[temp_ctx_state],
        outputs=[temp_open_msg]
    )

    temp_open_out_btn.click(
        fn=open_output_folder,
        inputs=[temp_ctx_state],
        outputs=[temp_open_msg]
    )

    def do_clean(ctx, keep_hours, to_trash, confirmed, allow_in_workdir, py_dir, nodes_dir):
        try:
            report = clean_temp_dir(ctx, keep_hours, to_trash, confirmed, allow_in_workdir)
        except Exception as e:
            report = f"❌ 清理过程出错：{e}"

        try:
            new_ctx = resolve_comfy_context(py_dir, nodes_dir)
            head, cat, top, other = _render_temp_panel(new_ctx)
        except Exception:
            new_ctx, head, cat, top, other = ctx, gr.update(), gr.update(), gr.update(), gr.update()
        return report, head, cat, top, other, new_ctx

    temp_clean_btn.click(
        fn=do_clean,
        inputs=[temp_ctx_state, temp_keep_hours, temp_to_trash, temp_confirm, temp_allow_inside,
                temp_py_path, temp_nodes_path],
        outputs=[temp_clean_log, temp_head, temp_cat, temp_top, temp_other, temp_ctx_state]
    )

    cdisk_btn.click(
        fn=scan_c_disk,
        inputs=[temp_py_path, temp_nodes_path],
        outputs=[cdisk_md]
    )

    # ---------------------- 加载加速事件（新增块，不改动上面任何原有绑定） ----------------------
    accel_probe_btn.click(
        fn=accel_probe,
        inputs=[accel_nodes_path, accel_url, accel_ttl],
        outputs=[accel_md]
    )
    accel_deploy_btn.click(
        fn=deploy_accel,
        inputs=[accel_nodes_path, accel_url],
        outputs=[accel_md]
    )
    static_on_btn.click(
        fn=lambda d: static_toggle(d, True),
        inputs=[accel_nodes_path],
        outputs=[static_md]
    )
    static_off_btn.click(
        fn=lambda d: static_toggle(d, False),
        inputs=[accel_nodes_path],
        outputs=[static_md]
    )
    accel_on_btn.click(
        fn=accel_on_ui,
        inputs=[accel_nodes_path, accel_url, accel_ttl],
        outputs=[accel_md, accel2_md]
    )
    accel_off_btn.click(
        fn=accel_off_ui,
        inputs=[accel_nodes_path, accel_url, accel_ttl],
        outputs=[accel_md, accel2_md]
    )
    accel_warm_btn.click(
        fn=accel_warm_ui,
        inputs=[accel_nodes_path, accel_url, accel_ttl],
        outputs=[accel_md, accel2_md]
    )
    accel_clear_btn.click(
        fn=accel_clear_ui,
        inputs=[accel_nodes_path, accel_url, accel_ttl],
        outputs=[accel_md, accel2_md]
    )
    pkg_scan_btn.click(
        fn=pkg_status,
        inputs=[accel_nodes_path],
        outputs=[pkg_md]
    )
    pkg_restore_btn.click(
        fn=pkg_restore,
        inputs=[accel_nodes_path],
        outputs=[pkg_md]
    )
    pkg_redisable_btn.click(
        fn=pkg_redisable,
        inputs=[accel_nodes_path],
        outputs=[pkg_md]
    )
    # 打开工具时刷新加速页三块状态（与原有的临时目录自动扫描互不影响）
    demo.load(
        fn=accel_full_load,
        inputs=[accel_nodes_path, accel_url, accel_ttl],
        outputs=[accel_md, static_md, pkg_md, accel2_md]
    )

    # ---------------------- 路径记忆（换电脑只需填一次） ----------------------
    # 离开输入框时把路径写进本地 cdm_config.json（已被 .gitignore 排除）
    python_path.blur(
        fn=lambda v: update_config(python_dir=v), inputs=[python_path], outputs=None
    )
    custom_nodes_path.blur(
        fn=lambda v: update_config(custom_nodes=v), inputs=[custom_nodes_path], outputs=None
    )
    accel_nodes_path.blur(
        fn=lambda v: update_config(custom_nodes=v), inputs=[accel_nodes_path], outputs=None
    )
    accel_url.blur(
        fn=lambda v: update_config(comfy_url=v), inputs=[accel_url], outputs=None
    )

    # 依赖管理页的路径修改后，同步到临时文件页（单向同步）
    python_path.change(fn=lambda v: v, inputs=[python_path], outputs=[temp_py_path])
    custom_nodes_path.change(fn=lambda v: v, inputs=[custom_nodes_path], outputs=[temp_nodes_path])

    # 打开页面时自动扫描一次临时目录
    demo.load(
        fn=refresh_temp_panel,
        inputs=[temp_py_path, temp_nodes_path],
        outputs=[temp_head, temp_cat, temp_top, temp_other, temp_ctx_state]
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="CF-Dep-Manager")
    parser.add_argument("--port", type=int, default=CURRENT_PORT, help="Server port")
    args = parser.parse_args()

    actual_port = args.port
    print(f"[*] CF-Dep-Manager 正在启动，端口: {actual_port}")

    demo.launch(
        server_name="127.0.0.1",
        server_port=actual_port,
        inbrowser=True
    )