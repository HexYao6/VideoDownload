"""
基于 yt-dlp 的 B 站（bilibili）视频下载。
入参为 B 站视频的 BV 号，下载保存地址（目录）通过单独变量定义并提供默认值。
每个视频按 up 主名称单独建立文件夹，同时下载视频封面，并在该文件夹下写入两个 json：
- up.json     ：up 主基本信息（名称、uid）及其视频 BV 号列表（增量、去重、按 BV 号排序）
- videos.json ：以 BV 号为 key 的视频明细（增量、覆盖、按 BV 号排序）
"""

import json
import re
import shutil
import subprocess
import time
import uuid
from datetime import datetime
from pathlib import Path

import yt_dlp
from curl_cffi import requests
from yt_dlp.networking.impersonate import ImpersonateTarget
from yt_dlp.utils import sanitize_filename

import appconfig

# ==================== 可配置变量 ====================
# 视频下载保存地址（目录）：config.json 的 download.dir 下的 bilibili 平台目录
PLATFORM_ID = "bilibili"
DOWNLOAD_DIR_PATH = str(appconfig.platform_dir(PLATFORM_ID))

# B 站视频 URL 前缀，最终 URL 形如 https://www.bilibili.com/video/BVxxxxxxxxx
BILIBILI_URL_PREFIX = "https://www.bilibili.com/video/"

# up 主基本信息文件名称
UP_INFO_FILE_NAME = "up.json"

# 视频基本信息文件名称（以 BV 号为 key 汇总多条记录）
VIDEO_INFO_FILE_NAME = "videos.json"

# 封面默认图片格式（无法从封面 URL 解析出扩展名时使用）
DEFAULT_THUMBNAIL_EXT = "jpg"

# 允许识别为封面的图片扩展名
IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "gif", "bmp")

# 下载/更新时间格式
TIME_FORMAT = "%Y-%m-%d %H:%M:%S"

# Cookie 文件路径（用于解锁大会员画质），由 config.json 的 cookie.file 决定
COOKIE_FILE_PATH = str(appconfig.cookie_file())

# 请求 User-Agent
# B 站风控会针对 yt-dlp 默认 UA（Firefox）挂起连接不放包，表现为读取超时，
# 必须伪装成浏览器 UA 才能正常取到页面与接口数据
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# 网络读写超时（秒）：B 站风控链路时快时慢，yt-dlp 默认 20s 容易超时
SOCKET_TIMEOUT = 60

# 浏览器指纹伪装目标
# B 站风控会校验 TLS/HTTP2 指纹，只改 User-Agent 仍会被限流甚至挂起连接，
# 需要用 curl_cffi 完整模拟浏览器握手才能稳定拿到页面与接口数据
IMPERSONATE_NAME = "chrome"
IMPERSONATE_TARGET = ImpersonateTarget.from_str(IMPERSONATE_NAME)

# 单次请求的重试次数与重试间隔基数（秒）
MAX_RETRIES = 3
RETRY_BACKOFF = 3

# 整体提取的重试次数
# B 站风控叠加链路不稳定，单次提取成功率偏低，这里对整个提取过程重试
MAX_ATTEMPTS = 5

# 重新下载时旧文件的暂存目录名（放在下载根目录下，以点开头，不会被库扫描）
STAGING_DIR_NAME = ".staging"


class SourceUnavailableError(RuntimeError):
    """B 站原视频已失效（已删除、仅登录可见等）。

    这类错误是确定性的，重试没有意义，也不应该覆盖本地已有的文件。
    """

    def __init__(self, message: str, kind: str = "deleted") -> None:
        super().__init__(message)
        self.kind = kind


# 命中这些片段说明是"原视频没了"，而不是网络问题，不应重试
UNAVAILABLE_MARKERS = (
    ("may be deleted", "deleted"),
    ("unable to extract initial state", "deleted"),
    ("稿件不可见", "deleted"),
    ("稿件不存在", "deleted"),
    ("视频不存在", "deleted"),
    ("该视频不存在", "deleted"),
    ("啥都木有", "deleted"),
    ("has been deleted", "deleted"),
    # 不存在的 BV（或 B 站返回的页面里没有 videoData）会让 yt-dlp 抛 KeyError('bvid')
    ("keyerror('bvid')", "deleted"),
    ('keyerror("bvid")', "deleted"),
    ("only available for registered users", "login"),
    ("仅登录", "login"),
)


# ====================================================


def _pick_thumbnail(info: dict) -> tuple[str, str]:
    """从 yt-dlp 的 info 中挑选分辨率最高的封面，返回 (封面URL, 扩展名)。"""
    thumbnails = info.get("thumbnails") or []
    if thumbnails:
        url = thumbnails[-1].get("url") or info.get("thumbnail")
    else:
        url = info.get("thumbnail")

    if not url:
        raise RuntimeError("未获取到视频封面地址。")

    # 从 URL 解析图片扩展名，解析失败则使用默认格式
    ext = DEFAULT_THUMBNAIL_EXT
    last_seg = url.split("?")[0].split("/")[-1]
    if "." in last_seg:
        candidate = last_seg.rsplit(".", 1)[-1].lower()
        if candidate in IMAGE_EXTS:
            ext = candidate
    return url, ext


def _download_thumbnail(thumb_url: str, save_path: Path) -> None:
    """下载封面到指定路径（B 站图片 CDN 需带 Referer，否则可能 403）。

    CDN 链路时快时慢且偶发断连，这里带指数退避重试。
    """
    headers = {
        "Referer": "https://www.bilibili.com/",
    }
    last_error: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            resp = requests.get(
                thumb_url,
                headers=headers,
                impersonate=IMPERSONATE_NAME,
                timeout=SOCKET_TIMEOUT,
            )
            resp.raise_for_status()
            save_path.write_bytes(resp.content)
            return
        except Exception as exc:
            last_error = exc
            print(f"⚠️ 封面下载失败（第 {attempt}/{MAX_RETRIES} 次）: {exc}")
            if attempt < MAX_RETRIES:
                time.sleep(RETRY_BACKOFF * attempt)
    raise RuntimeError(f"封面下载失败: {thumb_url}") from last_error


def _load_json(path: Path, default):
    """读取 json 文件，不存在或解析失败时返回给定的默认值。"""
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        print(f"⚠️ 已有的 {path.name} 解析失败，将重建该文件。")
        return default


def _merge_video_records(videos_path: Path, bvid: str, new_record: dict) -> dict:
    """视频明细增量合并（以 BV号 为 key）：新记录覆盖同 key 旧记录，
    按 BV号 升序排序后整体覆盖写回，结构为 { BV号: {视频明细} }。"""
    data = _load_json(videos_path, {})
    records = data if isinstance(data, dict) else {}

    # 新记录覆盖同 BV号 的旧记录（更新时间等字段）
    records[bvid] = new_record

    # 按 BV号 升序排序，保证文件整体有序
    result = {k: records[k] for k in sorted(records)}
    videos_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return result


def _update_up_info(up_path: Path, uploader: str, uploader_id: str, bvid: str) -> dict:
    """更新 up 主基本信息：合并视频 BV 号列表，去重并按升序排序后覆盖写回。"""
    data = _load_json(up_path, {})
    up_info = data if isinstance(data, dict) else {}

    bvs = set(up_info.get("视频BV号列表", []))
    bvs.add(bvid)

    up_info["up主名称"] = uploader
    up_info["up主uid"] = uploader_id
    up_info["平台"] = PLATFORM_ID
    up_info["视频BV号列表"] = sorted(bvs)

    up_path.write_text(
        json.dumps(up_info, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return up_info


def fetch_uploader_avatar(uid: str) -> bytes | None:
    """从 B 站 card 接口取 up 主头像图片的二进制内容；失败返回 None。"""
    if not uid:
        return None
    try:
        resp = requests.get(
            "https://api.bilibili.com/x/web-interface/card",
            params={"mid": uid},
            impersonate=IMPERSONATE_NAME,
            headers={"Referer": "https://www.bilibili.com/"},
            timeout=SOCKET_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
        card = ((payload.get("data") or {}).get("card") or {})
        face = str(card.get("face") or "").strip()
        if not face:
            return None
        img = requests.get(
            face,
            impersonate=IMPERSONATE_NAME,
            headers={"Referer": "https://www.bilibili.com/"},
            timeout=SOCKET_TIMEOUT,
        )
        img.raise_for_status()
        content = img.content
        return content if content else None
    except Exception:
        return None


def ensure_uploader_avatar(uploader_dir: Path, uid: str, force: bool = False) -> bool:
    """确保 up 主头像已缓存到本地 avatar.jpg；返回是否成功拿到头像。"""
    if not uid:
        return False
    avatar_path = uploader_dir / "avatar.jpg"
    if avatar_path.is_file() and avatar_path.stat().st_size > 0 and not force:
        # 超过 7 天才刷新
        if time.time() - avatar_path.stat().st_mtime < 7 * 86400:
            return True
    data = fetch_uploader_avatar(uid)
    if not data:
        return avatar_path.is_file()
    avatar_path.write_bytes(data)
    up_path = uploader_dir / UP_INFO_FILE_NAME
    up_info = _load_json(up_path, {})
    if isinstance(up_info, dict):
        up_info["up主头像"] = avatar_path.name
        up_info["头像更新时间"] = datetime.now().strftime(TIME_FORMAT)
        up_info.setdefault("平台", PLATFORM_ID)
        up_path.write_text(
            json.dumps(up_info, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return True


def _apply_cookie_opts(ydl_opts: dict, cookie) -> None:
    """按传入的 cookie 参数决定 yt-dlp 的认证方式（就地修改 ydl_opts）。

    - None / 空串: 回退使用全局 COOKIE_FILE_PATH（非空且文件存在时注入 cookiefile）；
    - str: 视为 Netscape cookies.txt 文件路径，注入 cookiefile；
    - tuple/list: 视为浏览器 Cookie 来源 (浏览器名, profile, keyring, container)，
      注入 cookiesfrombrowser，用于直接从已登录浏览器读取登录态。
    """
    if isinstance(cookie, (tuple, list)):
        browser_spec = tuple(cookie)
        ydl_opts["cookiesfrombrowser"] = browser_spec
        print(f"🍪 使用浏览器 Cookie: {browser_spec}")
        return

    default_cookie = str(appconfig.cookie_file())
    path = cookie if (isinstance(cookie, str) and cookie) else default_cookie
    if path and Path(path).exists():
        ydl_opts["cookiefile"] = path
        print(f"🍪 使用 Cookie 文件: {path}")
    else:
        print("⚠️ 未提供有效 Cookie，未登录状态下无法下载 1080P60 等大会员画质。")


def _check_ffmpeg() -> Path | None:
    """解析 ffmpeg 可执行文件，缺失时给出明确的安装提示。

    优先使用项目内 tools/ffmpeg 目录下的 ffmpeg（见 config.json），
    其次才是系统 PATH 里的。
    """
    ffmpeg = appconfig.ffmpeg_path()
    if ffmpeg is None:
        raise RuntimeError(
            "未找到 ffmpeg：当前格式 bestvideo+bestaudio 需要 ffmpeg 合并音视频流。\n"
            f"请把 ffmpeg 放到 {appconfig.ffmpeg_dir()}/ 下，"
            "或安装到系统（apt-get install ffmpeg / brew install ffmpeg），"
            '也可以在 config.json 里指定 ffmpeg.path，'
            '或改用单一格式（format="best"）。'
        )
    return ffmpeg


def _normalize_codec(value) -> str:
    """把 yt-dlp 的原始编码串归一化成常见名称。

    例如 av01.0.08M.08.0.110.01.01.01.0 → AV1，avc1.640028 → H.264。
    """
    codec = str(value or "").strip().lower()
    if not codec or codec == "none":
        return ""
    for prefix, name in (
        ("av01", "AV1"),
        ("avc1", "H.264"),
        ("avc3", "H.264"),
        ("hev1", "H.265"),
        ("hvc1", "H.265"),
        ("vp09", "VP9"),
        ("vp9", "VP9"),
        ("vp08", "VP8"),
        ("vp8", "VP8"),
        ("h263", "H.263"),
        ("mp4v", "MPEG-4"),
    ):
        if codec.startswith(prefix):
            return name
    return codec


def _quality_label(height: int | None, fps: float | None = None) -> str:
    """把分辨率高度换算成常见清晰度标签，如 1080P60、4K。"""
    if not height or height <= 0:
        return ""
    if height >= 2160:
        label = "4K"
    elif height >= 1440:
        label = "2K"
    elif height >= 1080:
        label = "1080P"
    elif height >= 720:
        label = "720P"
    elif height >= 480:
        label = "480P"
    elif height >= 360:
        label = "360P"
    else:
        label = f"{height}P"
    # 高帧率版本补上帧率，如 1080P60
    if fps and fps >= 50:
        label += str(int(round(fps)))
    return label


def _classify_unavailable(message: str) -> str | None:
    """判断错误是否属于"原视频已失效"，返回失效类型（deleted / login）或 None。"""
    text = (message or "").lower()
    for marker, kind in UNAVAILABLE_MARKERS:
        if marker.lower() in text:
            return kind
    return None


def _extract_with_retry(ydl_opts: dict, video_url: str) -> dict:
    """带退避重试地提取并下载视频信息。

    B 站风控会主动挂起/重置连接（表现为读取超时、TLS 握手被杀、响应体截断），
    单次成功率不稳定，这里对整个提取过程重试；每次重建 YoutubeDL 实例，
    避免失败请求的内部状态（如 wbi 签名缓存）影响后续重试。

    但"原视频已失效"是确定性错误，重试没有意义，直接抛 SourceUnavailableError，
    由调用方决定如何提示（并且绝不能因此覆盖本地已有文件）。
    """
    last_error: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                return ydl.extract_info(video_url, download=True)
        except Exception as exc:
            last_error = exc
            detail = str(exc).splitlines()[0][:120] if str(exc) else exc
            # 选了不存在的清晰度（或当前账号不可用）时不必重试，直接给出明确提示
            if "Requested format is not available" in str(exc):
                raise RuntimeError(
                    "所选清晰度当前不可用（可能需要登录或大会员），"
                    "请重新查询可用清晰度后重试。"
                ) from exc
            kind = _classify_unavailable(str(exc))
            if kind is not None:
                if kind == "login":
                    raise SourceUnavailableError(
                        "原视频需要登录后才能访问（可能已设为仅登录可见），"
                        "请先在 WebUI 扫码登录后重试。",
                        kind=kind,
                    ) from exc
                raise SourceUnavailableError(
                    "原视频已在 B 站失效（可能已被删除或设为私密），"
                    "本地文件与记录已保留。",
                    kind=kind,
                ) from exc
            print(f"⚠️ 提取失败（第 {attempt}/{MAX_ATTEMPTS} 次）: {detail}")
            if attempt < MAX_ATTEMPTS:
                time.sleep(RETRY_BACKOFF * attempt * 2)
    raise RuntimeError(f"视频信息提取失败: {video_url}") from last_error


def _normalize_duration(value) -> int | None:
    """把时长统一成整数秒（yt-dlp 可能返回 float）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value)


def _normalize_fps(value) -> float | None:
    """把帧率统一成 float（yt-dlp 可能返回 int 或 str）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


# yt-dlp 下载时的中间产物（如 BVxxx.f100026.mp4、BVxxx.mp4.part）
_INTERMEDIATE_RE = re.compile(r"\.f[0-9A-Za-z_-]+\.[0-9A-Za-z0-9]+$")

# ffprobe 的编码名 → 项目里统一的名称
_PROBE_CODECS = {"h264": "H.264", "hevc": "H.265", "av1": "AV1", "vp9": "VP9", "vp8": "VP8"}


def _find_own_files(root: Path, bvid: str) -> tuple[list[Path], list[Path]]:
    """找出下载目录下属于该 BV 的 (最终视频文件, 中间文件)。"""
    finals: list[Path] = []
    temps: list[Path] = []
    if not root.is_dir():
        return finals, temps
    for folder in root.iterdir():
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        for path in sorted(folder.glob(f"{bvid}.*")):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix == ".json":
                continue
            if suffix in (".part", ".ytdl") or _INTERMEDIATE_RE.search(path.name):
                temps.append(path)
            else:
                finals.append(path)
    return finals, temps


class _VideoStash:
    """重新下载前把旧的视频文件暂存起来：成功则丢弃，失败则原样回滚。

    yt-dlp 遇到目标文件已存在会直接跳过下载（只报 "has already been downloaded"），
    导致\"换了清晰度但文件没变\"。把旧文件先移走可以让它真正重新下载。
    """

    def __init__(self, root: Path, bvid: str) -> None:
        self._root = root
        self._bvid = bvid
        self._dir = root / STAGING_DIR_NAME / f"{bvid}-{uuid.uuid4().hex[:8]}"
        self._moved: list[tuple[Path, Path]] = []

    def stash(self) -> None:
        """移走旧文件，并清掉上次残留的中间文件。"""
        finals, temps = _find_own_files(self._root, self._bvid)
        for path in temps:
            path.unlink(missing_ok=True)
        if not finals:
            return
        self._dir.mkdir(parents=True, exist_ok=True)
        for src in finals:
            dst = self._dir / f"{src.parent.name}__{src.name}"
            shutil.move(str(src), str(dst))
            self._moved.append((src, dst))

    def commit(self) -> None:
        """下载成功，丢弃旧文件。"""
        shutil.rmtree(self._dir, ignore_errors=True)
        self._moved.clear()

    def rollback(self) -> None:
        """下载失败，清掉新产生的半成品并把旧文件放回原位。"""
        # 旧文件都在暂存区里，因此下载根目录下当前属于该 BV 的文件都是本次新产生的
        finals, temps = _find_own_files(self._root, self._bvid)
        for path in [*finals, *temps]:
            path.unlink(missing_ok=True)
        if self._moved:
            for src, dst in self._moved:
                try:
                    src.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(dst), str(src))
                except OSError:
                    pass
            self._moved.clear()
        shutil.rmtree(self._dir, ignore_errors=True)


def _probe_video(path: Path) -> dict | None:
    """用 ffprobe 读取视频真实的分辨率、帧率与编码。

    以实测结果为准写库，避免出现"文件其实没换、记录却按请求的清晰度写了"这种
    静默不一致。ffprobe 不可用时返回 None，由调用方回退到 yt-dlp 的元数据。
    """
    probe: Path | None = None
    ffmpeg = appconfig.ffmpeg_path()
    if ffmpeg is not None:
        candidate = ffmpeg.with_name("ffprobe")
        if candidate.is_file():
            probe = candidate
    if probe is None:
        found = shutil.which("ffprobe")
        probe = Path(found) if found else None
    if probe is None:
        return None

    try:
        proc = subprocess.run(
            [
                str(probe), "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,r_frame_rate,codec_name",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=60, check=False,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout or "{}")
        stream = (data.get("streams") or [{}])[0]
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError):
        return None

    width, height = stream.get("width"), stream.get("height")
    if not width or not height:
        return None

    fps: float | None = None
    numerator, _, denominator = str(stream.get("r_frame_rate") or "").partition("/")
    try:
        num, den = float(numerator), float(denominator or 0)
        if den:
            fps = num / den
    except ValueError:
        fps = None

    return {
        "width": int(width),
        "height": int(height),
        "fps": fps,
        "codec": _PROBE_CODECS.get(str(stream.get("codec_name") or "").lower(), ""),
    }


def _mark_source_status(root: Path, bvid: str, status: str, detail: str = "") -> None:
    """在库记录上标记原视频状态，不删除任何文件、不动其它字段。"""
    label = {"deleted": "已删除", "login": "需登录"}.get(status, status)
    if not root.is_dir():
        return
    # 兼容两种结构：旧结构 downloads/<up主>/ 与新的 downloads/<平台>/<up主>/
    for videos_path in root.rglob(VIDEO_INFO_FILE_NAME):
        records = _load_json(videos_path, None)
        if not isinstance(records, dict) or bvid not in records:
            continue
        record = records[bvid]
        if not isinstance(record, dict):
            continue
        record["原视频状态"] = label
        record["原视频检查时间"] = datetime.now().strftime(TIME_FORMAT)
        if detail:
            record["原视频状态说明"] = detail
        videos_path.write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return


def mark_source_unavailable(
    bvid: str, kind: str = "deleted", detail: str = "",
    download_dir: str | Path | None = None,
) -> None:
    """对外暴露的失效标记入口（例如清晰度查询时发现原视频已失效）。"""
    root = Path(download_dir) if download_dir else appconfig.download_dir()
    if download_dir is None:
        # 先找各平台目录，再兜底旧结构根目录
        for p in appconfig.platforms():
            _mark_source_status(appconfig.platform_dir(p["id"]), bvid, kind, detail)
        _mark_source_status(root, bvid, kind, detail)
    else:
        _mark_source_status(root, bvid, kind, detail)


def _build_ydl_opts(
    outtmpl: str,
    cookie=None,
    progress_hook=None,
    format_selector: str | None = None,
) -> dict:
    """构造 yt-dlp 参数。"""
    ydl_opts = {
        "format": format_selector or "bestvideo+bestaudio/best",
        "outtmpl": outtmpl,
        "merge_output_format": "mp4",
        "noplaylist": True,
        # 伪装浏览器指纹 + UA，并放宽超时，绕开 B 站风控导致的限流与读取超时
        "impersonate": IMPERSONATE_TARGET,
        "user_agent": USER_AGENT,
        "socket_timeout": SOCKET_TIMEOUT,
        "retries": MAX_RETRIES,
    }

    # 指定项目内的 ffmpeg（tools/ffmpeg），避免依赖系统是否安装
    ffmpeg = appconfig.ffmpeg_path()
    if ffmpeg is not None:
        ydl_opts["ffmpeg_location"] = str(ffmpeg.parent)

    if progress_hook is not None:
        ydl_opts["progress_hooks"] = [progress_hook]

    # 根据可选参数自由切换 Cookie 来源（文件 / 浏览器 / 默认）
    _apply_cookie_opts(ydl_opts, cookie)
    return ydl_opts


def fetch_video_info(bvid: str, cookie=None) -> dict:
    """只获取视频信息（不下载文件），用于回填简介等元数据。"""
    if not bvid or not bvid.startswith("BV"):
        raise ValueError(f"无效的 B 站 BV 号: {bvid}")

    ydl_opts = _build_ydl_opts(outtmpl=f"{bvid}.%(ext)s", cookie=cookie)
    ydl_opts["skip_download"] = True
    return _extract_with_retry(ydl_opts, f"{BILIBILI_URL_PREFIX}{bvid}")


def download_bilibili_video(
    bvid: str,
    download_dir: str | Path | None = None,
    cookie=None,
    progress_hook=None,
    format_id: str | None = None,
) -> str:
    """根据 BV 号使用 yt-dlp 下载 B 站视频。

    - 每个视频按 up 主名称单独建立一个文件夹；
    - 下载视频封面，命名为 BV号 + 图片格式（如 BVxxxx.jpg）；
    - 在该文件夹下写入两个 json：
        up.json     记录 up 主名称/uid 及视频 BV 号列表（增量、去重、有序）
        videos.json 以 BV 号为 key 记录每条视频明细（增量、覆盖、有序）

    参数:
        bvid: B 站视频的 BV 号（必填），例如 "BV1GJ411x7h7"。
        download_dir: 视频保存地址（目录），默认使用 config.json 的 download.dir。
        cookie: Cookie 来源（可选），用于解锁大会员画质。可传：
                None（默认，回退使用 COOKIE_FILE_PATH）、cookies.txt 文件路径(str)、
                或浏览器来源元组，如 ("chrome",) / ("edge", "Default", None, None)。
        progress_hook: 下载进度回调（可选），yt-dlp 每次状态变化都会调用，
                参数是一个包含 downloaded_bytes / total_bytes / status 等字段的字典。
        format_id: 指定要下载的清晰度对应的 yt-dlp format_id（来自清晰度查询接口）；
                  None 表示使用最高可用清晰度。指定后若该清晰度不可用会直接报错，
                  不会静默降级。

    返回:
        该 up 主文件夹的路径。
    """
    if not bvid:
        raise ValueError("BV 号为必填项，不能为空。")

    # 校验 BV 号基本格式（BV + 数字/字母，不强制长度）
    if not bvid.startswith("BV"):
        raise ValueError(f"无效的 B 站 BV 号: {bvid}")

    if download_dir is None:
        download_dir = appconfig.platform_dir(PLATFORM_ID)

    # 格式选择器只允许安全的 format_id 字符，防止拼接 yt-dlp 格式串时注入
    format_selector = None
    if format_id:
        if not re.fullmatch(r"[0-9A-Za-z_.-]{1,32}", str(format_id)):
            raise ValueError(f"无效的清晰度格式 ID: {format_id}")
        # 指定清晰度 + 最佳音轨；若音轨缺失则回退到该视频格式本身
        format_selector = f"{format_id}+bestaudio/{format_id}"

    _check_ffmpeg()

    video_url = f"{BILIBILI_URL_PREFIX}{bvid}"
    root = Path(download_dir)

    # 输出模板：以 up 主名称作为子文件夹，视频文件以 BV 号命名
    outtmpl = str(root / "%(uploader)s" / f"{bvid}.%(ext)s")

    ydl_opts = _build_ydl_opts(
        outtmpl,
        cookie=cookie,
        progress_hook=progress_hook,
        format_selector=format_selector,
    )

    print(f"🔗 待下载视频 URL: {video_url}")

    # 重新下载同一个 BV 时，先把旧文件挪到暂存目录：
    # 否则 yt-dlp 看到目标文件已存在会直接跳过下载，导致"换了清晰度却没换文件"，
    # 而元数据却会被写成新选择的清晰度。
    stash = _VideoStash(root, bvid)
    stash.stash()
    try:
        info = _extract_with_retry(ydl_opts, video_url)
    except SourceUnavailableError as exc:
        # 原视频已失效：本地旧文件保持原样，只在库记录里打上标记
        stash.rollback()
        _mark_source_status(root, bvid, exc.kind, str(exc))
        raise
    except BaseException:
        stash.rollback()
        raise

    uploader = info.get("uploader") or info.get("channel") or "unknown_uploader"
    uploader_id = info.get("uploader_id") or info.get("channel_id") or ""
    title = info.get("title", bvid)

    # up 主文件夹（与 %(uploader)s 使用同样的规则计算路径）
    uploader_dir = Path(download_dir) / sanitize_filename(uploader)
    videos_path = uploader_dir / VIDEO_INFO_FILE_NAME
    up_path = uploader_dir / UP_INFO_FILE_NAME

    print(f"👤 up主名称: {uploader} (uid: {uploader_id})")
    print(f"📹 视频标题: {title}")
    print(f"📂 up主文件夹: {uploader_dir}")

    # 下载完成后的收尾也可能失败（封面下载失败、写 json 失败等），
    # 任何一步失败都要回滚：清理新产生的文件、把暂存的旧文件放回原位、
    # 并恢复原来的 json。
    videos_backup = videos_path.read_bytes() if videos_path.is_file() else None
    up_backup = up_path.read_bytes() if up_path.is_file() else None

    def _restore_json():
        for path, content in ((videos_path, videos_backup), (up_path, up_backup)):
            if content is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(content)

    try:
        # 下载封面，文件名为 BV号 + 图片格式
        thumb_url, thumb_ext = _pick_thumbnail(info)
        cover_name = f"{bvid}.{thumb_ext}"
        cover_path = uploader_dir / cover_name
        _download_thumbnail(thumb_url, cover_path)
        print(f"🖼️ 封面下载完成: {cover_path}")

        # 定位实际下载的视频文件（合并后扩展名可能变化）
        video_files = [
            p for p in uploader_dir.glob(f"{bvid}.*")
            if p.suffix.lower().lstrip(".") not in IMAGE_EXTS
            and p.suffix.lower() not in (".json", ".part")
            and not _INTERMEDIATE_RE.search(p.name)
        ]
        video_file = video_files[0] if video_files else uploader_dir / f"{bvid}.mp4"

        # 分别写入两个 json：视频明细（videos.json，以BV号 为 key）+ up 主信息（up.json）
        # 清晰度以 ffprobe 实测文件为准；探测失败才回退到 yt-dlp 元数据
        probed = _probe_video(video_file) if video_file.is_file() else None
        if probed:
            width, height, fps, vcodec = (
                probed["width"], probed["height"], probed["fps"], probed["codec"],
            )
        else:
            width = info.get("width")
            height = info.get("height")
            fps = info.get("fps")
            vcodec = _normalize_codec(info.get("vcodec"))

        video_record = {
            "视频名称": title,
            "视频封面": cover_name,
            "视频简介": (info.get("description") or "").strip(),
            "视频时长": _normalize_duration(info.get("duration")),
            "视频清晰度": _quality_label(height, fps),
            "视频分辨率": f"{width}x{height}" if width and height else "",
            "视频编码": vcodec,
            "视频帧率": _normalize_fps(fps),
            "原视频状态": "正常",
            "原视频检查时间": datetime.now().strftime(TIME_FORMAT),
            "视频下载与更新时间": datetime.now().strftime(TIME_FORMAT),
        }
        records = _merge_video_records(videos_path, bvid, video_record)
        _update_up_info(up_path, uploader, uploader_id, bvid)
        ensure_uploader_avatar(uploader_dir, uploader_id)
    except BaseException:
        _restore_json()
        stash.rollback()
        raise

    # 新文件已就位，丢弃暂存的旧文件
    stash.commit()

    print(f"📝 已更新: {up_path} 与 {videos_path}（视频明细共 {len(records)} 条）")

    print(f"🎉 下载完成: {video_file}")
    return str(uploader_dir)


if __name__ == "__main__":
    BVS = [
        # "BV12YhW6dEXm",
        # "BV1uznn6fELX",
        # "BV1Syn16aErc",
        "BV1dfJk6hEjX"
    ]
    for bvid in BVS:
        download_bilibili_video(bvid)
    # 直接替换成你要下载的 B 站视频 BV 号
    # download_bilibili_video("BV12YhW6dEXm")
