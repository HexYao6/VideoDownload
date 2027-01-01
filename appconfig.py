"""常规配置。

配置来源（后者覆盖前者）：

1. 内置默认值（见 :data:`DEFAULTS`）
2. 项目根目录的 ``config.json``
3. 环境变量

所有路径都相对项目根目录解析，所以整个项目可以随意搬动。
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_FILE = PROJECT_ROOT / "config.json"
CACHE_DIR = PROJECT_ROOT / ".cache"

# 内置默认值
DEFAULTS: dict[str, Any] = {
    "ffmpeg": {
        # 存放 ffmpeg / ffprobe 可执行文件的目录
        "dir": "tools/ffmpeg",
        # 指定具体的 ffmpeg 可执行文件；留空则用上面的目录里的
        "path": "",
    },
    "download": {
        # 视频保存目录
        "dir": "downloads",
    },
    "cookie": {
        # Cookie 文件（Netscape 格式），留空则不注入
        "file": "cookies.txt",
    },
    "server": {
        # WebUI 监听地址与端口
        "host": "0.0.0.0",
        "port": 8000,
    },
    "trash": {
        # 回收站目录
        "dir": "trash",
        # 自动清理保留天数；0 表示关闭自动清理（只手动清理）
        "retention_days": 0,
    },
    "platforms": {
        # 视频库的平台大类，按顺序显示；enabled=false 的页签置灰不可点
        "list": [
            {"id": "bilibili", "name": "B站", "color": "#fb7299", "enabled": True},
            {"id": "douyin", "name": "抖音", "color": "#161823", "enabled": True},
            {"id": "youtube", "name": "YouTube", "color": "#ff0000", "enabled": True},
        ],
    },
}

# 环境变量覆盖：{(节, 键): 环境变量名}
ENV_OVERRIDES: dict[tuple[str, str], str] = {
    ("ffmpeg", "path"): "VIDEODOWNLOAD_FFMPEG_PATH",
    ("ffmpeg", "dir"): "VIDEODOWNLOAD_FFMPEG_DIR",
    ("download", "dir"): "VIDEODOWNLOAD_DOWNLOAD_DIR",
    ("cookie", "file"): "VIDEODOWNLOAD_COOKIE_FILE",
    ("server", "host"): "VIDEODOWNLOAD_HOST",
    ("server", "port"): "VIDEODOWNLOAD_PORT",
    ("trash", "dir"): "VIDEODOWNLOAD_TRASH_DIR",
    ("trash", "retention_days"): "VIDEODOWNLOAD_TRASH_RETENTION_DAYS",
}

# 允许通过 WebUI 修改的配置项及其类型
CONFIG_SCHEMA: dict[str, dict[str, type]] = {
    "ffmpeg": {"dir": str, "path": str},
    "download": {"dir": str},
    "cookie": {"file": str},
    "server": {"host": str, "port": int},
    "trash": {"dir": str, "retention_days": int},
    "platforms": {"list": list},
}

# 平台 id 只能是简单的路径安全字符
_PLATFORM_ID_RE = re.compile(r"^[a-z0-9_-]{1,24}$")


class ConfigError(ValueError):
    """配置校验失败。"""


def _deep_merge(base: dict, override: dict) -> dict:
    """递归合并两个字典，override 优先。"""
    # 先深拷贝，避免调用方修改返回结果时污染 DEFAULTS 里的嵌套字典
    merged = copy.deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_file_config() -> dict:
    """读取 config.json 合并内置默认值（不含环境变量覆盖）。"""
    config = _deep_merge(DEFAULTS, {})

    if CONFIG_FILE.is_file():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                config = _deep_merge(config, data)
        except (json.JSONDecodeError, OSError) as exc:
            print(f"⚠️ 配置文件解析失败（{CONFIG_FILE}）: {exc}")

    return config


def load_config() -> dict:
    """读取并合并全部配置（含环境变量覆盖）。"""
    config = load_file_config()

    for (section, key), env_name in ENV_OVERRIDES.items():
        value = os.environ.get(env_name)
        if value not in (None, ""):
            config.setdefault(section, {})[key] = value

    return config


def save_config(updates: dict) -> dict:
    """校验并保存配置到 config.json，返回保存后的文件配置。

    只接受 CONFIG_SCHEMA 中列出的配置项，未知配置项会抛出 ConfigError。
    """
    if not isinstance(updates, dict):
        raise ConfigError("配置格式不正确")

    # 先在原始文件内容上合并，避免把默认值全部写死进 config.json
    current: dict = {}
    if CONFIG_FILE.is_file():
        try:
            loaded = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                current = loaded
        except (json.JSONDecodeError, OSError) as exc:
            print(f"⚠️ 配置文件解析失败（{CONFIG_FILE}）: {exc}")

    cleaned: dict = {}
    for section, values in updates.items():
        if section not in CONFIG_SCHEMA:
            raise ConfigError(f"未知配置分组：{section}")
        if not isinstance(values, dict):
            raise ConfigError(f"配置分组 {section} 格式不正确")
        allowed = CONFIG_SCHEMA[section]
        for key, value in values.items():
            if key not in allowed:
                raise ConfigError(f"未知配置项：{section}.{key}")
            expected = allowed[key]
            if expected is int:
                if value in ("", None):
                    value = 0
                if isinstance(value, bool):
                    raise ConfigError(f"{section}.{key} 必须是整数")
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    raise ConfigError(f"{section}.{key} 必须是整数")
            elif expected is str:
                value = str(value or "").strip()
            elif expected is list:
                value = _clean_platform_list(value)
            cleaned.setdefault(section, {})[key] = value

    # 逐项校验
    for section, values in cleaned.items():
        for key, value in values.items():
            if key == "retention_days" and value < 0:
                raise ConfigError("回收站保留天数不能小于 0")
            if key == "port" and not (1 <= value <= 65535):
                raise ConfigError("端口必须在 1-65535 之间")
            if key in ("dir", "file", "host") and not value:
                raise ConfigError(f"{section}.{key} 不能为空")
            if key in ("dir", "file") and ".." in value:
                raise ConfigError(f"{section}.{key} 不能包含 ..")

    merged_raw = _deep_merge(current, cleaned)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    try:
        tmp.write_text(
            json.dumps(merged_raw, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(CONFIG_FILE)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)

    return load_file_config()


def _clean_platform_list(value) -> list[dict]:
    """校验并规范化平台列表。"""
    if not isinstance(value, list) or not value:
        raise ConfigError("platforms.list 必须是非空数组")
    result: list[dict] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise ConfigError("platforms.list 的每一项必须是对象")
        pid = str(item.get("id") or "").strip().lower()
        if not _PLATFORM_ID_RE.fullmatch(pid):
            raise ConfigError(
                f"平台 id 只能包含小写字母、数字、- 和 _（1-24 位）：{pid!r}"
            )
        if pid in seen:
            raise ConfigError(f"平台 id 不能重复：{pid}")
        seen.add(pid)
        name = str(item.get("name") or "").strip() or pid
        color = str(item.get("color") or "").strip()
        result.append(
            {
                "id": pid,
                "name": name,
                "color": color,
                "enabled": bool(item.get("enabled", True)),
            }
        )
    return result


def resolve_path(value: str | os.PathLike) -> Path:
    """把配置里的路径解析成绝对路径（相对路径按项目根目录）。"""
    path = Path(value).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def ffmpeg_dir() -> Path:
    """存放 ffmpeg 可执行文件的目录。"""
    return resolve_path(load_config()["ffmpeg"]["dir"])


def ffmpeg_path() -> Path | None:
    """解析实际使用的 ffmpeg 可执行文件。

    优先级：配置里指定的 path → 配置的 dir 目录下的 ffmpeg → 系统 PATH。
    找不到时返回 None（此时调用方应给出明确提示）。
    """
    config = load_config()["ffmpeg"]

    explicit = (config.get("path") or "").strip()
    if explicit:
        candidate = resolve_path(explicit)
        if candidate.is_file():
            return candidate
        print(f"⚠️ 配置指定的 ffmpeg 不存在: {candidate}")

    bundled = ffmpeg_dir() / "ffmpeg"
    if bundled.is_file():
        return bundled

    found = shutil.which("ffmpeg")
    return Path(found) if found else None


def download_dir() -> Path:
    """视频保存目录。"""
    return resolve_path(load_config()["download"]["dir"])


def platforms() -> list[dict]:
    """平台大类列表（已在配置校验中规范化）。"""
    value = load_config().get("platforms", {}).get("list")
    if isinstance(value, list) and value:
        return value
    return copy.deepcopy(DEFAULTS["platforms"]["list"])


def platform(id_: str) -> dict | None:
    """按 id 取平台配置；找不到返回 None。"""
    for item in platforms():
        if item.get("id") == id_:
            return item
    return None


def platform_dir(platform_id: str) -> Path:
    """某平台的视频保存目录：<download.dir>/<platform_id>。"""
    if not _PLATFORM_ID_RE.fullmatch(str(platform_id or "")):
        raise ValueError(f"无效的平台 id: {platform_id!r}")
    return download_dir() / platform_id


def cookie_file() -> Path:
    """Cookie 文件路径。"""
    return resolve_path(load_config()["cookie"]["file"])


def server_host() -> str:
    """WebUI 监听地址。"""
    return str(load_config()["server"]["host"])


def server_port() -> int:
    """WebUI 监听端口。"""
    try:
        return int(load_config()["server"]["port"])
    except (TypeError, ValueError):
        return 8000


def trash_dir() -> Path:
    """回收站目录。"""
    return resolve_path(load_config()["trash"]["dir"])


def trash_retention_days() -> int:
    """回收站自动清理保留天数；0 表示关闭。"""
    try:
        days = int(load_config()["trash"].get("retention_days", 0))
    except (TypeError, ValueError):
        return 0
    return max(0, days)


def cache_dir() -> Path:
    """小文件缓存目录（登录用户头像等，已被 .gitignore 忽略）。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR
