"""回填 videos.json 中缺失的元数据（视频简介、时长等）。

早期版本下载的视频只记录了名称与封面，WebUI 需要简介才能展示，
可以用本模块把已有下载补齐：

    uv run python -m webui.backfill
    uv run python -m webui.backfill --force   # 强制重新抓取全部元数据
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from Bilibili.main import (
    DOWNLOAD_DIR_PATH,
    _normalize_codec,
    _normalize_duration,
    _normalize_fps,
    _probe_video,
    _quality_label,
    fetch_video_info,
)

VIDEO_INFO_FILE_NAME = "videos.json"
# 这些字段都补齐后视为最新，无需重复请求接口
NEED_KEYS = ("视频简介", "视频清晰度")


def _read_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


def backfill(download_dir: str | Path | None = None, force: bool = False) -> int:
    """回填所有 up 主目录下缺失的元数据，返回更新的视频数量。"""
    root = Path(download_dir or DOWNLOAD_DIR_PATH)
    if not root.is_dir():
        print(f"下载目录不存在: {root}")
        return 0

    updated = 0
    for folder in sorted(root.iterdir()):
        if not folder.is_dir():
            continue
        videos_path = folder / VIDEO_INFO_FILE_NAME
        records = _read_json(videos_path)
        if not records:
            continue

        changed = False
        for bvid, record in list(records.items()):
            if not isinstance(record, dict):
                continue
            if not force and all(record.get(key) for key in NEED_KEYS):
                continue

            print(f"→ 回填 {folder.name}/{bvid} …")
            try:
                info = fetch_video_info(bvid)
            except Exception as exc:
                print(f"  ✗ 失败: {exc}")
                continue

            description = (info.get("description") or "").strip()
            duration = _normalize_duration(info.get("duration"))
            width, height = info.get("width"), info.get("height")
            fps = _normalize_fps(info.get("fps"))
            quality = _quality_label(height, fps)

            # 只补空字段，不覆盖已有内容
            if description and not record.get("视频简介"):
                record["视频简介"] = description
            if duration and not record.get("视频时长"):
                record["视频时长"] = duration
            if quality and not record.get("视频清晰度"):
                record["视频清晰度"] = quality
            if width and height and not record.get("视频分辨率"):
                record["视频分辨率"] = f"{width}x{height}"
            if info.get("vcodec"):
                # 归一化后直接覆盖，顺便修正早期写入的原始编码串
                record["视频编码"] = _normalize_codec(info.get("vcodec"))
            if fps and not record.get("视频帧率"):
                record["视频帧率"] = fps
            changed = True
            updated += 1

        if changed:
            videos_path.write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            print(f"  ✓ 已更新 {videos_path}")

    print(f"共回填 {updated} 个视频")
    return updated


def main() -> None:
    parser = argparse.ArgumentParser(description="回填 videos.json 中缺失的视频简介与时长")
    parser.add_argument("--dir", default=None, help="下载目录（默认使用项目内的 downloads）")
    parser.add_argument("--force", action="store_true", help="强制重新抓取全部元数据")
    parser.add_argument(
        "--probe-local",
        action="store_true",
        help="用 ffprobe 重新检测本地视频文件，修正 videos.json 中与实际文件不一致的清晰度信息",
    )
    args = parser.parse_args()
    if args.probe_local:
        probe_local(args.dir)
        return
    backfill(args.dir, force=args.force)


def probe_local(download_dir: str | Path | None = None) -> int:
    """用 ffprobe 检测本地视频文件，修正 videos.json 中与实际文件不一致的清晰度字段。

    早期版本在“文件已存在、下载被跳过”时会把记录写成新选择的清晰度，
    与实际文件不符，可用本方法按真实文件修正。
    """
    root = Path(download_dir or DOWNLOAD_DIR_PATH)
    if not root.is_dir():
        print(f"下载目录不存在: {root}")
        return 0

    fixed = 0
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        videos_path = folder / VIDEO_INFO_FILE_NAME
        records = _read_json(videos_path)
        if not records:
            continue
        changed = False
        for bvid, record in list(records.items()):
            if not isinstance(record, dict):
                continue
            video_file = folder / f"{bvid}.mp4"
            if not video_file.is_file():
                candidates = [
                    p for p in folder.glob(f"{bvid}.*")
                    if p.suffix.lower() in (".mp4", ".mkv", ".webm", ".flv", ".mov", ".m4v", ".ts")
                ]
                if not candidates:
                    continue
                video_file = candidates[0]

            probe = _probe_video(video_file)
            if not probe:
                continue
            new = {
                "视频清晰度": _quality_label(probe["height"], probe["fps"]),
                "视频分辨率": f"{probe['width']}x{probe['height']}",
                "视频编码": probe["codec"],
                "视频帧率": probe["fps"],
            }
            for key, value in new.items():
                if value in (None, ""):
                    continue
                if record.get(key) != value:
                    record[key] = value
                    changed = True
        if changed:
            videos_path.write_text(
                json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            fixed += 1
            print(f"  ✓ 已修正 {videos_path}")

    print(f"共检查修正 {fixed} 个 up主目录")
    return fixed


if __name__ == "__main__":
    main()
