"""查询视频可用清晰度。

通过 yt-dlp 拉取视频元数据，按 (分辨率, 帧率) 归并出可选清晰度，每个清晰度
选出最佳编码对应的 format_id。结果带内存缓存，cookie 文件变化（重新扫码登录）
后缓存自动失效。
"""

from __future__ import annotations

import threading
import time

import appconfig
from Bilibili.main import (
    _normalize_codec,
    _normalize_fps,
    _quality_label,
    fetch_video_info,
)

# 缓存有效期（秒）
CACHE_TTL = 600

# 同一清晰度下优先选择的编码（与 yt-dlp bestvideo 默认行为一致，优先 AV1）
CODEC_PREFERENCE = ("AV1", "H.265", "H.264", "VP9", "VP8", "MPEG-4")

_cache: dict[tuple, tuple[float, dict]] = {}
_lock = threading.Lock()


def _cookie_signature() -> tuple[str, int, int]:
    path = appconfig.cookie_file()
    try:
        stat = path.stat()
        return (str(path), stat.st_mtime_ns, stat.st_size)
    except OSError:
        return (str(path), 0, 0)


def _codec_rank(codec: str) -> int:
    try:
        return CODEC_PREFERENCE.index(codec)
    except ValueError:
        return len(CODEC_PREFERENCE)


def build_options(info: dict) -> list[dict]:
    """从 yt-dlp 的 info 中构造清晰度选项（按分辨率、帧率倒序）。"""
    groups: dict[tuple[int, int], dict] = {}

    for fmt in info.get("formats") or []:
        vcodec = fmt.get("vcodec")
        height = fmt.get("height")
        if not height or not fmt.get("format_id"):
            continue
        if not vcodec or vcodec == "none":
            continue
        fps = _normalize_fps(fmt.get("fps")) or 0.0
        codec = _normalize_codec(vcodec)
        key = (int(height), int(round(fps)))
        candidate = {
            "formatId": str(fmt["format_id"]),
            "label": _quality_label(int(height), fps),
            "width": fmt.get("width"),
            "height": int(height),
            "fps": fps or None,
            "codec": codec,
            "tbr": fmt.get("tbr"),
            "filesize": fmt.get("filesize") or fmt.get("filesize_approx"),
        }
        current = groups.get(key)
        if current is None:
            groups[key] = candidate
        else:
            new_rank = _codec_rank(codec)
            old_rank = _codec_rank(current.get("codec") or "")
            if new_rank < old_rank or (
                new_rank == old_rank
                and (candidate.get("tbr") or 0) > (current.get("tbr") or 0)
            ):
                groups[key] = candidate

    options = list(groups.values())
    options.sort(
        key=lambda o: (o.get("height") or 0, o.get("fps") or 0, -(o.get("tbr") or 0)),
        reverse=True,
    )
    return options


def query_formats(bvid: str, force: bool = False) -> dict:
    """查询某个 BV 号的可用清晰度（同步函数，调用方放到线程池里）。"""
    key = (bvid, _cookie_signature())
    now = time.time()
    if not force:
        with _lock:
            cached = _cache.get(key)
        if cached and now - cached[0] < CACHE_TTL:
            return cached[1]

    cookie_path = appconfig.cookie_file()
    cookie = str(cookie_path) if cookie_path.is_file() else None
    info = fetch_video_info(bvid, cookie=cookie)
    result = {
        "bvid": bvid,
        "title": info.get("title") or "",
        "uploader": info.get("uploader") or info.get("channel") or "",
        "duration": info.get("duration"),
        "formats": build_options(info),
    }
    with _lock:
        _cache[key] = (now, result)
    return result


def clear_cache() -> None:
    """清空清晰度缓存。"""
    with _lock:
        _cache.clear()
