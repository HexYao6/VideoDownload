"""WebUI 的 Starlette 应用。

路由分两类：
- 页面：/、/u/{up主}、/v/{BV号}、/download 都返回同一个前端外壳，由前端做路由；
- 接口：/api/** 提供 JSON 数据，/media/** 提供视频与封面文件。
"""

from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import appconfig
from Bilibili.main import SourceUnavailableError, mark_source_unavailable
from webui import formats as formats_mod
from webui import trash
from webui.auth import TokenAuthMiddleware
from webui.extract import extract_bvids, parse_input
from webui.library import (
    find_avatar_file,
    find_uploader,
    find_video,
    load_library,
    migrate_legacy_layout,
)
from webui.login import (
    STATUS_EXPIRED,
    STATUS_SUCCESS,
    login_status,
    logout,
    manager as login_manager,
    poll_qrcode,
    render_qrcode_svg,
    write_cookie_file,
)
from webui.tasks import TaskManager, run_task

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"

# 下载任务管理器
manager = TaskManager()

_BVID_RE = re.compile(r"^BV[0-9A-Za-z]{10}$")
_FORMAT_ID_RE = re.compile(r"^[0-9A-Za-z_.-]{1,32}$")
# 目前只有 B站接了下载与头像抓取
IMPLEMENTED_PLATFORMS = {"bilibili"}


@asynccontextmanager
async def lifespan(app):
    """启动时立即清理一次过期回收站，之后每小时清理一次。"""
    # 兼容旧结构：downloads/<up主>/ → downloads/bilibili/<up主>/
    await run_in_threadpool(migrate_legacy_layout)

    async def cleaner():
        while True:
            try:
                await run_in_threadpool(trash.purge_expired)
            except Exception:
                pass
            await asyncio.sleep(3600)

    task = asyncio.create_task(cleaner())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


def _shell() -> HTMLResponse:
    """返回前端外壳页面。"""
    return HTMLResponse(INDEX_HTML.read_text(encoding="utf-8"))


async def page_index(request):
    """up主列表页。"""
    return _shell()


async def page_uploader(request):
    """up主详情页（视频列表）。"""
    return _shell()


async def page_video(request):
    """视频播放页。"""
    return _shell()


async def page_download(request):
    """下载页。"""
    return _shell()


async def page_login(request):
    """扫码登录页。"""
    return _shell()


async def page_trash(request):
    """回收站页。"""
    return _shell()


async def page_settings(request):
    """设置页。"""
    return _shell()


async def page_platform(request):
    """平台视频库页。"""
    return _shell()


async def page_platform_uploader(request):
    """平台下的 up 主详情页。"""
    return _shell()


async def api_login_qrcode(request):
    """申请一个登录二维码。"""
    try:
        login, content, qrcode_key = await run_in_threadpool(login_manager.create)
    except Exception as exc:
        return JSONResponse({"error": f"获取二维码失败：{exc}"}, status_code=502)

    svg = await run_in_threadpool(render_qrcode_svg, content)
    return JSONResponse(
        {
            "sessionId": login.session_id,
            "qrcodeKey": qrcode_key,
            "svg": svg,
        }
    )


async def api_login_poll(request):
    """轮询扫码登录状态。"""
    session_id = request.query_params.get("session", "")
    login = login_manager.get(session_id)
    if login is None:
        return JSONResponse({"error": "登录会话不存在或已过期，请刷新二维码"}, status_code=404)

    try:
        code, message, cookies = await run_in_threadpool(poll_qrcode, login)
    except Exception as exc:
        return JSONResponse({"error": f"查询登录状态失败：{exc}"}, status_code=502)

    payload = {
        "code": code,
        "message": message,
        "loggedIn": False,
        "username": "",
    }

    if code == STATUS_SUCCESS:
        if not cookies.get("SESSDATA"):
            payload["error"] = "登录成功但没有拿到 SESSDATA，请重试"
            return JSONResponse(payload)
        path = await run_in_threadpool(write_cookie_file, cookies)
        payload["loggedIn"] = True
        payload["cookieFile"] = str(path)
        # 再取一次用户名
        status = await run_in_threadpool(login_status)
        payload["username"] = status.get("username", "")
        login_manager.drop(session_id)
    elif code == STATUS_EXPIRED:
        login_manager.drop(session_id)

    return JSONResponse(payload)


async def api_login_status(request):
    """查询当前登录状态。"""
    status = await run_in_threadpool(login_status)
    return JSONResponse(status)


async def api_login_logout(request):
    """清除本地登录态。"""
    removed = await run_in_threadpool(logout)
    return JSONResponse({"ok": True, "removed": removed})


async def api_library(request):
    """整个下载库的索引。"""
    platform = request.query_params.get("platform") or None
    uploaders = await load_library(platform=platform)
    return JSONResponse({"uploaders": [u.to_dict() for u in uploaders]})


async def api_platforms(request):
    """平台大类列表（来自 config.json 的 platforms.list）。"""
    items = []
    for item in appconfig.platforms():
        items.append(
            {
                **item,
                "implemented": item.get("id") in IMPLEMENTED_PLATFORMS,
            }
        )
    return JSONResponse({"platforms": items})


async def api_uploader(request):
    """单个 up 主的详情。"""
    name = request.path_params["name"]
    platform = request.query_params.get("platform") or None
    uploader = await find_uploader(name, platform=platform)
    if uploader is None:
        return JSONResponse({"error": "未找到该 up 主"}, status_code=404)
    return JSONResponse(uploader.to_dict())


async def api_video(request):
    """单个视频的详情（含所属 up 主）。"""
    bvid = request.path_params["bvid"]
    found = await find_video(bvid)
    if not found:
        return JSONResponse({"error": "未找到该视频"}, status_code=404)
    uploader, video = found
    payload = video.to_dict()
    payload["uploader"] = {
        "name": uploader.name,
        "uid": uploader.uid,
        "platform": uploader.platform,
        "hasAvatar": bool(uploader.avatar),
    }
    return JSONResponse(payload)


async def media_video(request):
    """视频文件（支持 Range 请求，可拖动进度条）。"""
    bvid = request.path_params["bvid"]
    path = await _find_media(bvid, video=True)
    if path is None:
        return JSONResponse({"error": "未找到视频文件"}, status_code=404)
    return FileResponse(path, media_type="video/mp4")


async def media_cover(request):
    """视频封面图片。"""
    bvid = request.path_params["bvid"]
    path = await _find_media(bvid, video=False)
    if path is None:
        return JSONResponse({"error": "未找到封面"}, status_code=404)
    return FileResponse(path, media_type="image/jpeg")


async def media_avatar_up(request):
    """up 主头像（本地缓存的 avatar.jpg）。"""
    platform = request.path_params["platform"]
    name = request.path_params["name"]
    path = await run_in_threadpool(find_avatar_file, platform, name)
    if path is None:
        return JSONResponse({"error": "未找到头像"}, status_code=404)
    return FileResponse(path, media_type="image/jpeg")


async def api_login_avatar(request):
    """当前登录用户的头像（本地缓存）。"""
    path = appconfig.cache_dir() / "login_avatar.jpg"
    if not path.is_file():
        return JSONResponse({"error": "未找到头像"}, status_code=404)
    return FileResponse(path, media_type="image/jpeg")


async def _find_media(bvid: str, *, video: bool) -> Path | None:
    """在下载目录中定位视频或封面文件。"""
    from webui.library import find_media_file

    return find_media_file(bvid, video=video)


async def api_download_start(request):
    """提交下载任务，支持多个 BV 号与按视频选择清晰度。"""
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)

    entries: list[tuple[str, str | None, str, str, str]] = []
    invalid: list[str] = []
    seen: set[str] = set()

    def add_entry(
        source: str, format_id: str | None, quality: str,
        title: str = "", uploader: str = "",
    ) -> None:
        if not source:
            return
        found = extract_bvids(source)
        bvid = found[0] if found else (source if _BVID_RE.fullmatch(source) else "")
        if not bvid:
            invalid.append(source)
            return
        if bvid in seen:
            return
        seen.add(bvid)
        entries.append((bvid, format_id, quality, title, uploader))

    raw_items = payload.get("items") if isinstance(payload, dict) else None
    if isinstance(raw_items, list) and raw_items:
        for entry in raw_items:
            if isinstance(entry, dict):
                source = str(entry.get("bvid") or entry.get("text") or entry.get("url") or "").strip()
                format_id = str(entry.get("formatId") or entry.get("format_id") or "").strip() or None
                quality = str(entry.get("quality") or "").strip()[:40]
                title = str(entry.get("title") or "").strip()[:200]
                uploader = str(entry.get("uploader") or "").strip()[:100]
            else:
                source = str(entry or "").strip()
                format_id = None
                quality = ""
                title = ""
                uploader = ""
            if format_id is not None and not _FORMAT_ID_RE.fullmatch(format_id):
                return JSONResponse({"error": f"无效的清晰度格式 ID：{format_id}"}, status_code=400)
            add_entry(source, format_id, quality, title, uploader)
    else:
        # 兼容旧写法：{"bvid": ...} 或 {"bvids": [...]}
        raw = payload.get("bvids") if isinstance(payload, dict) else None
        if raw is None:
            raw = [payload.get("bvid")] if isinstance(payload, dict) else []
        if not isinstance(raw, list):
            raw = [raw]
        for item in raw:
            add_entry(str(item or "").strip(), None, "")

    if not entries:
        if invalid:
            return JSONResponse(
                {"error": f"未找到有效的 BV 号（无效：{', '.join(invalid[:5])}）"},
                status_code=400,
            )
        return JSONResponse({"error": "请输入 BV 号或视频链接"}, status_code=400)

    semaphore = manager._get_semaphore()
    tasks = []
    for bvid, format_id, quality, title, uploader in entries:
        task = manager.start(
            bvid, format_id=format_id, quality_label=quality,
            title=title, uploader=uploader,
        )
        asyncio.create_task(run_task(task, semaphore))
        tasks.append(task)

    return JSONResponse({"tasks": [t.to_dict() for t in tasks], "invalid": invalid})


async def api_delete_video(request):
    """把视频移到回收站。"""
    bvid = request.path_params["bvid"]
    if manager.has_active(bvid):
        return JSONResponse({"error": "该视频正在下载中，请等待完成后再删除"}, status_code=409)
    try:
        item = await run_in_threadpool(trash.delete_video, bvid)
    except trash.NotFoundError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except trash.TrashError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, "trash": item})


async def api_parse(request):
    """从文本/链接中解析 BV 号（含 b23.tv 短链）。"""
    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)

    text = str(payload.get("text") or "").strip() if isinstance(payload, dict) else ""
    if not text:
        return JSONResponse({"error": "请输入 BV 号或视频链接"}, status_code=400)

    result = await run_in_threadpool(parse_input, text)
    if not result["items"] and not result["unresolved"]:
        return JSONResponse({"error": "未识别到 BV 号或视频链接"}, status_code=400)
    return JSONResponse(result)


async def api_formats(request):
    """查询某个视频的可用清晰度。"""
    bvid = request.path_params["bvid"]
    if not _BVID_RE.fullmatch(bvid):
        return JSONResponse({"error": "无效的 BV 号"}, status_code=400)
    force = request.query_params.get("force") in ("1", "true", "yes")
    try:
        data = await run_in_threadpool(formats_mod.query_formats, bvid, force)
    except SourceUnavailableError as exc:
        # 按需检测到原视频已失效：给本地库打标，并让前端直接提示
        await run_in_threadpool(mark_source_unavailable, bvid, exc.kind, str(exc))
        return JSONResponse(
            {
                "bvid": bvid,
                "error": str(exc),
                "sourceUnavailable": True,
                "kind": exc.kind,
            },
            status_code=200,
        )
    except Exception as exc:
        return JSONResponse({"error": f"查询清晰度失败：{exc}"}, status_code=502)
    return JSONResponse(data)


async def api_trash_list(request):
    """列出回收站条目（顺带清理过期条目）。"""
    await run_in_threadpool(trash.purge_expired)
    items = await run_in_threadpool(trash.list_trash)
    return JSONResponse(
        {
            "items": items,
            "totalSize": sum(int(i.get("size") or 0) for i in items),
            "retentionDays": appconfig.trash_retention_days(),
        }
    )


async def api_trash_restore(request):
    """恢复回收站中的视频。"""
    trash_id = request.path_params["trash_id"]
    try:
        result = await run_in_threadpool(trash.restore_video, trash_id)
    except trash.NotFoundError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    except trash.ConflictError as exc:
        return JSONResponse({"error": str(exc)}, status_code=409)
    except trash.TrashError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(result)


async def api_trash_purge(request):
    """彻底删除某个回收站条目。"""
    trash_id = request.path_params["trash_id"]
    try:
        await run_in_threadpool(trash.purge_trash, trash_id)
    except trash.NotFoundError as exc:
        return JSONResponse({"error": str(exc)}, status_code=404)
    return JSONResponse({"ok": True})


async def api_trash_empty(request):
    """清空回收站。"""
    removed = await run_in_threadpool(trash.empty_trash)
    return JSONResponse({"ok": True, "removed": removed})


async def media_trash_cover(request):
    """回收站条目里的封面图片。"""
    path = await run_in_threadpool(trash.trash_cover_path, request.path_params["trash_id"])
    if path is None:
        return JSONResponse({"error": "未找到封面"}, status_code=404)
    return FileResponse(path, media_type="image/jpeg")


async def api_config(request):
    """读取或保存常规配置。"""
    if request.method == "GET":
        return JSONResponse({"config": appconfig.load_file_config()})

    try:
        payload = await request.json()
    except (json.JSONDecodeError, ValueError):
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)

    updates = payload.get("config") if isinstance(payload, dict) and isinstance(payload.get("config"), dict) else payload
    try:
        saved = appconfig.save_config(updates)
    except appconfig.ConfigError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)

    formats_mod.clear_cache()
    await run_in_threadpool(trash.purge_expired)
    return JSONResponse({"config": saved})


async def api_downloads(request):
    """列出全部下载任务（用于页面恢复与多任务并行展示）。"""
    return JSONResponse({"tasks": [t.to_dict() for t in manager.list()]})


async def api_download_status(request):
    """查询单个下载任务的状态与进度。"""
    task_id = request.path_params["task_id"]
    task = manager.get(task_id)
    if task is None:
        return JSONResponse({"error": "任务不存在或已过期"}, status_code=404)
    return JSONResponse(task.to_dict())


def create_app() -> Starlette:
    """构造 Starlette 应用。"""
    routes = [
        Route("/", page_index),
        Route("/p/{platform}", page_platform),
        Route("/p/{platform}/u/{name}", page_platform_uploader),
        Route("/u/{name}", page_uploader),
        Route("/v/{bvid}", page_video),
        Route("/download", page_download),
        Route("/login", page_login),
        Route("/trash", page_trash),
        Route("/settings", page_settings),
        Route("/api/library", api_library),
        Route("/api/platforms", api_platforms),
        Route("/api/uploaders/{name}", api_uploader),
        Route("/api/videos/{bvid}", api_video),
        Route("/api/videos/{bvid}", api_delete_video, methods=["DELETE"]),
        Route("/api/parse", api_parse, methods=["POST"]),
        Route("/api/formats/{bvid}", api_formats),
        Route("/api/trash", api_trash_list),
        Route("/api/trash", api_trash_empty, methods=["DELETE"]),
        Route("/api/trash/{trash_id}/restore", api_trash_restore, methods=["POST"]),
        Route("/api/trash/{trash_id}", api_trash_purge, methods=["DELETE"]),
        Route("/api/config", api_config, methods=["GET", "POST"]),
        Route("/api/download", api_download_start, methods=["POST"]),
        Route("/api/downloads", api_downloads),
        Route("/api/download/{task_id}", api_download_status),
        Route("/api/login/qrcode", api_login_qrcode),
        Route("/api/login/poll", api_login_poll),
        Route("/api/login/status", api_login_status),
        Route("/api/login/avatar", api_login_avatar),
        Route("/api/login/logout", api_login_logout, methods=["POST"]),
        Route("/media/video/{bvid}", media_video),
        Route("/media/cover/{bvid}", media_cover),
        Route("/media/avatar/up/{platform}/{name}", media_avatar_up),
        Route("/media/trash/{trash_id}/cover", media_trash_cover),
        Mount("/static", StaticFiles(directory=STATIC_DIR), name="static"),
    ]
    return Starlette(
        routes=routes,
        middleware=[Middleware(TokenAuthMiddleware)],
        lifespan=lifespan,
    )


app = create_app()
