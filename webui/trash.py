"""回收站：视频软删除、恢复、彻底删除与过期自动清理。

目录结构：

    trash/
    └── <trash_id>/
        ├── meta.json      # 原 up主、videos.json 记录快照、文件列表、删除时间、大小
        ├── BVxxxx.mp4
        └── BVxxxx.jpg

删除只是把文件移动到回收站，并同步从 videos.json / up.json 中移除该视频；
恢复时把文件移回原 up主目录并回写两个 json。保留天数为 0 时不做自动清理。
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

import appconfig
from Bilibili.main import TIME_FORMAT
from webui.library import (
    IMAGE_EXTS,
    LEGACY_PLATFORM,
    VIDEO_EXTS,
    download_root,
    iter_up_folders,
    platform_root,
)

UP_INFO_FILE_NAME = "up.json"
VIDEO_INFO_FILE_NAME = "videos.json"
META_FILE_NAME = "meta.json"

_TRASH_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,64}$")
_BVID_RE = re.compile(r"^BV[0-9A-Za-z]+$")

_lock = threading.RLock()


class TrashError(Exception):
    """回收站操作失败的基类。"""


class NotFoundError(TrashError):
    """目标不存在。"""


class ConflictError(TrashError):
    """目标已存在（恢复冲突）。"""


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _trash_root() -> Path:
    return appconfig.trash_dir()


def _safe_trash_dir(trash_id: str) -> Path:
    if not _TRASH_ID_RE.fullmatch(str(trash_id or "")):
        raise NotFoundError("回收站条目不存在")
    item_dir = _trash_root() / trash_id
    root = _trash_root()
    try:
        if item_dir.resolve().parent != root.resolve():
            raise NotFoundError("回收站条目不存在")
    except OSError:
        raise NotFoundError("回收站条目不存在")
    return item_dir


def _is_trash_dir(folder: Path) -> bool:
    try:
        return folder.resolve() == appconfig.trash_dir().resolve()
    except OSError:
        return False


def _find_in_library(bvid: str) -> tuple[str, Path, dict, dict] | None:
    """在下载库中查找 bvid，返回 (平台, up主目录, videos记录, up信息)。"""
    for platform, folder in iter_up_folders():
        videos = _read_json(folder / VIDEO_INFO_FILE_NAME)
        has_files = any(p.is_file() and p.stem == bvid for p in folder.iterdir())
        if bvid in videos or has_files:
            return platform, folder, videos, _read_json(folder / UP_INFO_FILE_NAME)
    return None


def _existing_files(folder: Path, bvid: str, record: dict) -> list[Path]:
    """收集属于该视频的所有文件（视频、封面等）。"""
    names: set[str] = set()
    for path in folder.iterdir():
        if path.is_file() and path.name.startswith(f"{bvid}."):
            names.add(path.name)
    cover = str(record.get("视频封面") or "").strip()
    if cover and (folder / cover).is_file():
        names.add(cover)
    return [folder / name for name in sorted(names)]


def _sync_library_after_delete(folder: Path, bvid: str) -> None:
    """从 videos.json / up.json 移除该 BV；up主目录空了就删除目录。"""
    videos_path = folder / VIDEO_INFO_FILE_NAME
    videos = _read_json(videos_path)
    if bvid in videos:
        videos.pop(bvid, None)
        if videos:
            _write_json(videos_path, {k: videos[k] for k in sorted(videos)})
        else:
            videos_path.unlink(missing_ok=True)

    up_path = folder / UP_INFO_FILE_NAME
    up_info = _read_json(up_path)
    if up_info:
        bvs = [b for b in (up_info.get("视频BV号列表") or []) if b != bvid]
        up_info["视频BV号列表"] = sorted(set(bvs))
        _write_json(up_path, up_info)

    # 目录里只剩 json（或什么都没了）就整个删掉；有其它文件时保留
    try:
        remaining = [
            p for p in folder.iterdir()
            if p.name not in (VIDEO_INFO_FILE_NAME, UP_INFO_FILE_NAME)
        ]
    except OSError:
        remaining = []
    if not remaining:
        shutil.rmtree(folder, ignore_errors=True)


def _new_trash_id() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


def delete_video(bvid: str) -> dict:
    """把视频移动到回收站（软删除），返回回收站条目信息。"""
    if not _BVID_RE.fullmatch(str(bvid or "")):
        raise NotFoundError("视频不存在")

    with _lock:
        found = _find_in_library(bvid)
        if found is None:
            raise NotFoundError("视频不存在")

        platform, folder, videos, up_info = found
        record = videos.get(bvid) if isinstance(videos.get(bvid), dict) else {}
        files = _existing_files(folder, bvid, record)
        if not files and not record:
            raise NotFoundError("视频不存在")

        trash_root = _trash_root()
        trash_root.mkdir(parents=True, exist_ok=True)
        trash_id = _new_trash_id()
        while (trash_root / trash_id).exists():
            trash_id = _new_trash_id()
        item_dir = trash_root / trash_id
        item_dir.mkdir(parents=True)

        size = sum(p.stat().st_size for p in files if p.is_file())
        moved: list[Path] = []
        try:
            for src in files:
                dst = item_dir / src.name
                shutil.move(str(src), str(dst))
                moved.append(dst)
        except Exception:
            # 移动失败时尽量回滚
            for dst in moved:
                try:
                    shutil.move(str(dst), str(folder / dst.name))
                except OSError:
                    pass
            shutil.rmtree(item_dir, ignore_errors=True)
            raise

        meta = {
            "id": trash_id,
            "bvid": bvid,
            "platform": platform,
            "uploader": (up_info.get("up主名称") or "").strip() or folder.name,
            "uploaderUid": str(up_info.get("up主uid") or ""),
            "folder": folder.name,
            "upInfo": up_info,
            "record": record,
            "files": [p.name for p in moved],
            "deletedAt": datetime.now().strftime(TIME_FORMAT),
            "deletedTimestamp": time.time(),
            "size": size,
        }
        _write_json(item_dir / META_FILE_NAME, meta)

        try:
            _sync_library_after_delete(folder, bvid)
        except Exception:
            # 元数据已安全落入回收站，这里失败也不回滚文件，避免误删
            raise

        return _meta_to_dict(meta)


def _meta_to_dict(meta: dict) -> dict:
    files = meta.get("files") or []
    record = meta.get("record") if isinstance(meta.get("record"), dict) else {}
    has_video = any(Path(f).suffix.lower() in VIDEO_EXTS for f in files)
    has_cover = any(Path(f).suffix.lower() in IMAGE_EXTS for f in files)
    return {
        "id": meta.get("id") or "",
        "bvid": meta.get("bvid") or "",
        "platform": meta.get("platform") or LEGACY_PLATFORM,
        "title": (record.get("视频名称") or "").strip() or meta.get("bvid") or "",
        "uploader": meta.get("uploader") or "",
        "uploaderUid": str(meta.get("uploaderUid") or ""),
        "deletedAt": meta.get("deletedAt") or "",
        "size": int(meta.get("size") or 0),
        "hasVideo": has_video,
        "hasCover": has_cover,
        "quality": (record.get("视频清晰度") or "").strip(),
    }


def list_trash() -> list[dict]:
    """列出回收站条目（按删除时间倒序）。"""
    root = _trash_root()
    if not root.is_dir():
        return []
    items: list[dict] = []
    for folder in root.iterdir():
        if not folder.is_dir() or not _TRASH_ID_RE.fullmatch(folder.name):
            continue
        meta = _read_json(folder / META_FILE_NAME)
        if not meta:
            continue
        meta.setdefault("id", folder.name)
        items.append((float(meta.get("deletedTimestamp") or 0), _meta_to_dict(meta)))
    items.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in items]


def restore_video(trash_id: str) -> dict:
    """把回收站条目恢复到下载库。"""
    with _lock:
        item_dir = _safe_trash_dir(trash_id)
        meta = _read_json(item_dir / META_FILE_NAME)
        if not item_dir.is_dir() or not meta:
            raise NotFoundError("回收站条目不存在")

        bvid = str(meta.get("bvid") or "")
        if not _BVID_RE.fullmatch(bvid):
            raise TrashError("回收站元数据损坏")

        # 目标视频库中已存在同 BV 时拒绝恢复，避免覆盖已有数据
        if _find_in_library(bvid) is not None:
            raise ConflictError("视频库中已存在该视频，无法恢复")

        folder_name = str(meta.get("folder") or "").strip()
        if not folder_name or folder_name in (".", "..") or Path(folder_name).name != folder_name:
            folder_name = str(meta.get("uploader") or "unknown").strip() or "unknown"
            folder_name = folder_name.replace("/", "_").replace("\\", "_")

        # 旧回收站条目没有 platform 字段，按 B站恢复；恢复后按新结构落到平台目录
        platform = str(meta.get("platform") or LEGACY_PLATFORM)
        target_dir = platform_root(platform) / folder_name
        files = [name for name in (meta.get("files") or []) if Path(name).name == name]
        for name in files:
            if (target_dir / name).exists():
                raise ConflictError(f"目标目录已存在同名文件：{name}")

        target_dir.mkdir(parents=True, exist_ok=True)
        moved: list[Path] = []
        try:
            for name in files:
                src = item_dir / name
                if not src.is_file():
                    continue
                shutil.move(str(src), str(target_dir / name))
                moved.append(target_dir / name)
        except Exception:
            for dst in moved:
                try:
                    shutil.move(str(dst), str(item_dir / dst.name))
                except OSError:
                    pass
            raise

        # 回写 videos.json
        record = meta.get("record") if isinstance(meta.get("record"), dict) else {}
        videos_path = target_dir / VIDEO_INFO_FILE_NAME
        videos = _read_json(videos_path)
        videos[bvid] = record
        _write_json(videos_path, {k: videos[k] for k in sorted(videos)})

        # 回写 up.json
        up_path = target_dir / UP_INFO_FILE_NAME
        up_info = _read_json(up_path)
        old_up = meta.get("upInfo") if isinstance(meta.get("upInfo"), dict) else {}
        if old_up:
            up_info = {**old_up, **up_info}
        if meta.get("uploader"):
            up_info["up主名称"] = meta.get("uploader")
        if meta.get("uploaderUid"):
            up_info["up主uid"] = meta.get("uploaderUid")
        up_info.setdefault("平台", platform)
        bvs = set(up_info.get("视频BV号列表") or [])
        bvs.add(bvid)
        up_info["视频BV号列表"] = sorted(bvs)
        _write_json(up_path, up_info)

        shutil.rmtree(item_dir, ignore_errors=True)
        return {"ok": True, "bvid": bvid, "id": trash_id, "uploader": meta.get("uploader")}


def _purge_unlocked(trash_id: str) -> None:
    item_dir = _safe_trash_dir(trash_id)
    if not item_dir.is_dir():
        raise NotFoundError("回收站条目不存在")
    shutil.rmtree(item_dir)


def purge_trash(trash_id: str) -> None:
    """彻底删除某个回收站条目。"""
    with _lock:
        _purge_unlocked(trash_id)


def empty_trash() -> int:
    """清空回收站，返回删除的条目数。"""
    with _lock:
        root = _trash_root()
        if not root.is_dir():
            return 0
        count = 0
        for folder in list(root.iterdir()):
            if folder.is_dir() and _TRASH_ID_RE.fullmatch(folder.name):
                shutil.rmtree(folder, ignore_errors=True)
                count += 1
        return count


def purge_expired() -> int:
    """按配置的保留天数清理过期回收站条目，返回清理数量。"""
    days = appconfig.trash_retention_days()
    if days <= 0:
        return 0
    cutoff = time.time() - days * 86400
    with _lock:
        root = _trash_root()
        if not root.is_dir():
            return 0
        purged = 0
        for folder in list(root.iterdir()):
            if not folder.is_dir() or not _TRASH_ID_RE.fullmatch(folder.name):
                continue
            meta = _read_json(folder / META_FILE_NAME)
            deleted_at = meta.get("deletedTimestamp")
            try:
                deleted_at = float(deleted_at)
            except (TypeError, ValueError):
                continue
            if deleted_at <= cutoff:
                shutil.rmtree(folder, ignore_errors=True)
                purged += 1
        return purged


def trash_cover_path(trash_id: str) -> Path | None:
    """找到回收站条目的封面文件路径。"""
    try:
        item_dir = _safe_trash_dir(trash_id)
    except NotFoundError:
        return None
    if not item_dir.is_dir():
        return None
    meta = _read_json(item_dir / META_FILE_NAME)
    files = meta.get("files") or []
    for name in files:
        if Path(name).name == name and Path(name).suffix.lower() in IMAGE_EXTS:
            candidate = item_dir / name
            if candidate.is_file():
                return candidate
    return None
