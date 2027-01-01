"""下载库索引：扫描 downloads/<平台>/<up主>/，构建 平台 → up主 → 视频 的索引。

数据全部来自落盘的文件（up.json / videos.json），因此 WebUI 展示的内容与
命令行下载的结果始终一致，不存在额外索引文件需要维护。

旧版本的目录结构是 downloads/<up主>/（没有平台层），首次启动时会自动迁移到
downloads/bilibili/<up主>/。
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import aiofiles

import appconfig
from Bilibili.main import _normalize_duration, _normalize_fps

# 视频文件扩展名（按优先级排列，取第一个命中的）
VIDEO_EXTS = (".mp4", ".webm", ".mkv", ".flv", ".mov", ".m4v", ".ts")
# 图片扩展名
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")

# 旧结构（无平台层）默认归属的平台
LEGACY_PLATFORM = "bilibili"

UP_INFO_FILE_NAME = "up.json"
VIDEO_INFO_FILE_NAME = "videos.json"
AVATAR_FILE_NAME = "avatar.jpg"


@dataclass(slots=True)
class VideoItem:
    """一条视频记录。"""

    bvid: str
    title: str
    description: str = ""
    cover: str | None = None
    duration: int | None = None
    updated_at: str = ""
    has_video: bool = False
    has_cover: bool = False
    quality: str = ""
    resolution: str = ""
    codec: str = ""
    fps: float | None = None
    source_status: str = ""

    def to_dict(self) -> dict:
        return {
            "bvid": self.bvid,
            "title": self.title,
            "description": self.description,
            "cover": self.cover,
            "duration": self.duration,
            "updatedAt": self.updated_at,
            "hasVideo": self.has_video,
            "hasCover": self.has_cover,
            "quality": self.quality,
            "resolution": self.resolution,
            "codec": self.codec,
            "fps": self.fps,
            "sourceStatus": self.source_status,
        }


@dataclass(slots=True)
class UploaderItem:
    """一个 up 主及其视频列表。"""

    name: str
    uid: str = ""
    platform: str = LEGACY_PLATFORM
    avatar: str | None = None
    videos: list[VideoItem] = field(default_factory=list)

    @property
    def poster(self) -> str | None:
        """用最新一条视频的封面作为 up 主卡片封面。"""
        for video in self.videos:
            if video.has_cover:
                return video.cover
        return None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "uid": self.uid,
            "platform": self.platform,
            "hasAvatar": bool(self.avatar),
            "avatar": self.avatar,
            "videoCount": len(self.videos),
            "poster": self.poster,
            "videos": [v.to_dict() for v in self.videos],
        }


async def _read_json(path: Path) -> dict:
    """异步读取 json 文件，不存在或损坏时返回空字典。"""
    if not path.is_file():
        return {}
    try:
        async with aiofiles.open(path, "r", encoding="utf-8") as f:
            raw = await f.read()
        data = json.loads(raw)
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def download_root(download_dir: str | Path | None = None) -> Path:
    """解析下载根目录；不传时读取当前配置（支持 WebUI 修改后即时生效）。"""
    return Path(download_dir) if download_dir else appconfig.download_dir()


def platform_ids() -> list[str]:
    """配置里声明的平台 id 列表。"""
    return [str(p.get("id")) for p in appconfig.platforms() if p.get("id")]


def platform_root(platform: str, download_dir: str | Path | None = None) -> Path:
    """某平台的下载目录：<download.dir>/<platform>。"""
    return download_root(download_dir) / platform


def _is_trash_dir(folder: Path) -> bool:
    """回收站目录（万一被配置到下载目录内部）不参与扫描。"""
    try:
        return folder.resolve() == appconfig.trash_dir().resolve()
    except OSError:
        return False


def iter_up_folders(download_dir: str | Path | None = None):
    """遍历所有平台下的 up 主目录，产出 (platform, folder)。

    同时兼容尚未迁移的旧结构（downloads/<up主>/ 直接放 up.json），按 B站处理。
    """
    root = download_root(download_dir)
    if not root.is_dir():
        return
    pids = set(platform_ids())
    for entry in sorted(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or _is_trash_dir(entry):
            continue
        if entry.name in pids:
            for folder in sorted(entry.iterdir()):
                if folder.is_dir() and not folder.name.startswith("."):
                    yield entry.name, folder
        elif (entry / UP_INFO_FILE_NAME).is_file() or (entry / VIDEO_INFO_FILE_NAME).is_file():
            # 旧结构：downloads/<up主>/
            yield LEGACY_PLATFORM, entry


def migrate_legacy_layout(download_dir: str | Path | None = None) -> int:
    """把旧结构 downloads/<up主>/ 迁移到 downloads/bilibili/<up主>/。

    返回迁移的 up 主目录数量。幂等，可重复调用。
    """
    root = download_root(download_dir)
    if not root.is_dir():
        return 0
    pids = set(platform_ids())
    target_root = root / LEGACY_PLATFORM
    moved = 0
    for entry in list(root.iterdir()):
        if not entry.is_dir() or entry.name.startswith(".") or _is_trash_dir(entry):
            continue
        if entry.name in pids:
            continue
        if not ((entry / UP_INFO_FILE_NAME).is_file() or (entry / VIDEO_INFO_FILE_NAME).is_file()):
            continue
        target_root.mkdir(parents=True, exist_ok=True)
        dest = target_root / entry.name
        if dest.exists():
            dest = target_root / f"{entry.name}-legacy-{int(entry.stat().st_mtime)}"
        shutil.move(str(entry), str(dest))
        # 在 up.json 里记录平台，便于后续按平台筛选
        up_path = dest / UP_INFO_FILE_NAME
        if up_path.is_file():
            try:
                info = json.loads(up_path.read_text(encoding="utf-8"))
                if isinstance(info, dict):
                    info.setdefault("平台", LEGACY_PLATFORM)
                    up_path.write_text(
                        json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
            except (OSError, ValueError):
                pass
        moved += 1
    return moved


def _pick_video_file(folder: Path, bvid: str) -> Path | None:
    """在 up 主目录下找到该 BV 号对应的视频文件。"""
    for ext in VIDEO_EXTS:
        candidate = folder / f"{bvid}{ext}"
        if candidate.is_file():
            return candidate
    # 兜底：匹配任意非图片、非 json 的同名文件
    for path in sorted(folder.glob(f"{bvid}.*")):
        suffix = path.suffix.lower()
        if suffix in IMAGE_EXTS or suffix == ".json" or suffix == ".part":
            continue
        if path.is_file():
            return path
    return None


def _pick_cover_file(folder: Path, bvid: str, declared: str | None) -> Path | None:
    """确定封面文件：优先用 videos.json 里记录的，否则按 BV 号在目录里找。"""
    if declared:
        candidate = folder / declared
        if candidate.is_file():
            return candidate
    for ext in IMAGE_EXTS:
        candidate = folder / f"{bvid}{ext}"
        if candidate.is_file():
            return candidate
    return None


def _pick_avatar_file(folder: Path, declared: str | None) -> Path | None:
    """确定 up 主头像文件。"""
    if declared:
        candidate = folder / declared
        if candidate.is_file():
            return candidate
    candidate = folder / AVATAR_FILE_NAME
    return candidate if candidate.is_file() else None


def _build_video(folder: Path, bvid: str, record: dict) -> VideoItem:
    """把 videos.json 中的一条记录与磁盘上的文件对应起来。"""
    record = record if isinstance(record, dict) else {}
    video_path = _pick_video_file(folder, bvid)
    cover_path = _pick_cover_file(folder, bvid, record.get("视频封面"))

    title = (record.get("视频名称") or "").strip() or bvid
    description = (record.get("视频简介") or "").strip()
    duration = _normalize_duration(record.get("视频时长"))

    return VideoItem(
        bvid=bvid,
        title=title,
        description=description,
        cover=cover_path.name if cover_path else None,
        duration=duration,
        updated_at=(record.get("视频下载与更新时间") or ""),
        has_video=video_path is not None,
        has_cover=cover_path is not None,
        quality=(record.get("视频清晰度") or "").strip(),
        resolution=(record.get("视频分辨率") or "").strip(),
        codec=(record.get("视频编码") or "").strip(),
        fps=_normalize_fps(record.get("视频帧率")),
        source_status=(record.get("原视频状态") or "").strip(),
    )


async def _build_uploader(platform: str, folder: Path) -> UploaderItem:
    """读取一个 up 主目录，构造 UploaderItem。"""
    up_info = await _read_json(folder / UP_INFO_FILE_NAME)
    videos_raw = await _read_json(folder / VIDEO_INFO_FILE_NAME)

    # 磁盘上存在但尚未写进 videos.json 的视频也要能展示出来
    bvids = set(videos_raw)
    for path in folder.iterdir():
        if path.is_file() and path.stem.startswith("BV") and path.suffix.lower() in VIDEO_EXTS:
            bvids.add(path.stem)

    videos = [_build_video(folder, bvid, videos_raw.get(bvid, {})) for bvid in bvids]
    # 最新更新的排在前面
    videos.sort(key=lambda v: v.updated_at, reverse=True)

    name = (up_info.get("up主名称") or "").strip() or folder.name
    avatar = _pick_avatar_file(folder, up_info.get("up主头像"))
    return UploaderItem(
        name=name,
        uid=str(up_info.get("up主uid") or ""),
        platform=platform,
        avatar=avatar.name if avatar else None,
        videos=videos,
    )


async def load_library(
    download_dir: str | Path | None = None,
    platform: str | None = None,
) -> list[UploaderItem]:
    """扫描下载目录，返回 up主列表（按视频数量倒序）。

    platform 不为空时只返回该平台的 up 主。
    """
    uploaders: list[UploaderItem] = []
    for plat, folder in iter_up_folders(download_dir):
        if platform and plat != platform:
            continue
        uploaders.append(await _build_uploader(plat, folder))

    uploaders.sort(key=lambda u: (len(u.videos), u.name), reverse=True)
    return uploaders


async def find_uploader(
    name: str,
    platform: str | None = None,
    download_dir: str | Path | None = None,
) -> UploaderItem | None:
    """按名称查找 up 主（可按平台限定）。"""
    for uploader in await load_library(download_dir):
        if platform and uploader.platform != platform:
            continue
        if uploader.name == name or uploader.uid == name:
            return uploader
    return None


def find_avatar_file(
    platform: str,
    name: str,
    download_dir: str | Path | None = None,
) -> Path | None:
    """按平台 + up 主名称找本地头像文件。"""
    for plat, folder in iter_up_folders(download_dir):
        if plat != platform:
            continue
        try:
            up_info = json.loads((folder / UP_INFO_FILE_NAME).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            up_info = {}
        up_name = (up_info.get("up主名称") or "").strip() or folder.name
        if up_name != name and folder.name != name:
            continue
        avatar = _pick_avatar_file(folder, up_info.get("up主头像"))
        if avatar:
            return avatar
    return None


async def find_video(
    bvid: str,
    download_dir: str | Path | None = None,
) -> tuple[UploaderItem, VideoItem] | None:
    """按 BV 号定位视频，返回 (up主, 视频)；找不到时返回 None。"""
    for uploader in await load_library(download_dir):
        for video in uploader.videos:
            if video.bvid == bvid:
                return uploader, video
    return None


def find_media_file(
    bvid: str, *, video: bool, download_dir: str | Path | None = None,
) -> Path | None:
    """在下载目录中定位某个 BV 号对应的视频文件或封面图片。

    播放/封面请求会频繁到达，这里直接按目录查找，不构建完整索引。
    """
    for _platform, folder in iter_up_folders(download_dir):
        if video:
            found = _pick_video_file(folder, bvid)
        else:
            found = _pick_cover_file(folder, bvid, None)
        if found is not None:
            return found
    return None
