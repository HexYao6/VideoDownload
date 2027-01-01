"""B 站扫码登录。

流程：

1. ``GET /x/passport-login/web/qrcode/generate`` 申请二维码，拿到二维码内容与 qrcode_key
2. 把内容渲染成二维码图片给用户扫
3. 轮询 ``GET /x/passport-login/web/qrcode/poll?qrcode_key=...``
   - ``86101`` 未扫码
   - ``86090`` 已扫码，等待手机确认
   - ``86038`` 二维码已过期
   - ``0``    登录成功
4. 成功后从响应里取出登录态 cookie，写成 Netscape 格式的 ``cookies.txt``，
   之后下载就会自动带上登录态（可解锁大会员画质）。
"""

from __future__ import annotations

import threading
import time
import uuid
from pathlib import Path

import qrcode
from curl_cffi import requests
from qrcode.image.svg import SvgFragmentImage

import appconfig

GENERATE_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
POLL_URL = "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
NAV_URL = "https://api.bilibili.com/x/web-interface/nav"

# 接口返回的状态码
STATUS_SUCCESS = 0
STATUS_WAIT = 86101  # 未扫码
STATUS_SCANNED = 86090  # 已扫码，等待确认
STATUS_EXPIRED = 86038  # 二维码已过期

STATUS_TEXT = {
    STATUS_WAIT: "等待扫码",
    STATUS_SCANNED: "已扫码，请在手机上确认",
    STATUS_EXPIRED: "二维码已过期，请刷新",
    STATUS_SUCCESS: "登录成功",
}

# cookie 归属域名
COOKIE_DOMAIN = ".bilibili.com"

# 写进 cookies.txt 的 cookie（登录态的关键是 SESSDATA）
KEEP_COOKIES = (
    "SESSDATA",
    "bili_jct",
    "DedeUserID",
    "DedeUserID__ckMd5",
    "sid",
    "buvid3",
    "buvid4",
    "b_nut",
    "b_lsid",
    "bili_ticket",
    "CURRENT_FN_VAL",
    "CURRENT_QUALITY",
)

# 登录会话的存活时间（秒），超时后清理
SESSION_TTL = 300


class LoginSession:
    """一次扫码登录的会话。"""

    def __init__(self) -> None:
        self.session_id = uuid.uuid4().hex[:12]
        self.qrcode_key = ""
        self.created_at = time.time()
        self.last_used = time.time()
        self.client = requests.Session(impersonate="chrome")

    def expired(self) -> bool:
        return time.time() - self.last_used > SESSION_TTL


class LoginManager:
    """管理所有进行中的扫码登录会话。"""

    def __init__(self) -> None:
        self._sessions: dict[str, LoginSession] = {}
        self._lock = threading.Lock()

    def _prune(self) -> None:
        now = time.time()
        with self._lock:
            stale = [sid for sid, s in self._sessions.items() if now - s.last_used > SESSION_TTL]
            for sid in stale:
                self._sessions.pop(sid, None)

    def create(self) -> tuple[LoginSession, str, str]:
        """申请一个新的二维码，返回 (会话, 二维码内容, qrcode_key)。"""
        self._prune()
        login = LoginSession()
        resp = login.client.get(GENERATE_URL, timeout=30)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != STATUS_SUCCESS:
            raise RuntimeError(payload.get("message") or "获取二维码失败")

        data = payload.get("data") or {}
        login.qrcode_key = data.get("qrcode_key", "")
        if not login.qrcode_key:
            raise RuntimeError("接口未返回 qrcode_key")

        with self._lock:
            self._sessions[login.session_id] = login
        return login, data.get("url", ""), login.qrcode_key

    def get(self, session_id: str) -> LoginSession | None:
        with self._lock:
            login = self._sessions.get(session_id)
        if login is not None:
            login.last_used = time.time()
        return login

    def drop(self, session_id: str) -> None:
        with self._lock:
            self._sessions.pop(session_id, None)


manager = LoginManager()


def render_qrcode_svg(content: str) -> str:
    """把链接渲染成 SVG 二维码（不需要 Pillow）。"""
    img = qrcode.make(
        content,
        image_factory=SvgFragmentImage,
        box_size=8,
        border=2,
    )
    svg = img.to_string()
    return svg.decode("utf-8") if isinstance(svg, bytes) else str(svg)


def _cookies_from_response(resp) -> dict:
    """从响应里尽量完整地取出 cookie。

    依次尝试：curl 的 cookie jar → Set-Cookie 响应头 → data.url 里的查询参数。
    """
    found: dict[str, str] = {}

    # 1. curl cookie jar
    jar = getattr(resp, "cookies", None)
    if jar is not None:
        try:
            found.update({k: v for k, v in jar.items() if v})
        except (AttributeError, TypeError):
            pass

    # 2. Set-Cookie 响应头
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            raw_list = headers.get_list("set-cookie")
        except AttributeError:
            raw_list = []
            raw = headers.get("set-cookie", "")
            raw_list = [part for part in raw.split(",") if "=" in part]
        for raw in raw_list:
            pair = raw.split(";", 1)[0].strip()
            if "=" in pair:
                name, _, value = pair.partition("=")
                if name.strip() and value.strip():
                    found.setdefault(name.strip(), value.strip())

    return found


def _cookies_from_data_url(url: str) -> dict:
    """登录成功时 data.url 里也会带上 cookie 参数，这里作为兜底。"""
    from urllib.parse import parse_qsl, urlparse

    if not url:
        return {}
    query = urlparse(url).query
    return {k: v for k, v in parse_qsl(query, keep_blank_values=False) if v}


def poll_qrcode(login: LoginSession) -> tuple[int, str, dict]:
    """轮询一次登录状态。

    返回 (状态码, 提示文案, cookie 字典)；登录成功时 cookie 字典非空。
    """
    resp = login.client.get(
        POLL_URL,
        params={"qrcode_key": login.qrcode_key},
        timeout=30,
    )
    resp.raise_for_status()
    payload = resp.json()
    data = payload.get("data") or {}
    code = data.get("code")
    message = data.get("message") or STATUS_TEXT.get(code, "")

    if code != STATUS_SUCCESS:
        return code, message, {}

    cookies = _cookies_from_response(resp)
    for name, value in _cookies_from_data_url(data.get("url", "")).items():
        cookies.setdefault(name, value)

    # 只保留需要的 cookie
    kept = {k: v for k, v in cookies.items() if k in KEEP_COOKIES and v}
    return code, message, kept


def write_cookie_file(cookies: dict, path: Path | None = None) -> Path:
    """把 cookie 写成 Netscape 格式的 cookies.txt。"""
    target = Path(path or appconfig.cookie_file())
    target.parent.mkdir(parents=True, exist_ok=True)

    expiry = int(time.time()) + 60 * 60 * 24 * 180
    lines = [
        "# Netscape HTTP Cookie File",
        "# 由 VideoDownload WebUI 扫码登录生成",
        "",
    ]
    for name, value in cookies.items():
        if not value:
            continue
        lines.append(f"{COOKIE_DOMAIN}\tTRUE\t/\tTRUE\t{expiry}\t{name}\t{value}")

    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        target.chmod(0o600)
    except OSError:
        pass
    return target


def read_cookie_file(path: Path | None = None) -> dict:
    """读取 cookies.txt，返回 {name: value}。"""
    target = Path(path or appconfig.cookie_file())
    if not target.is_file():
        return {}
    cookies: dict[str, str] = {}
    for line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7:
            cookies[parts[5]] = parts[6]
    return cookies


def login_status(path: Path | None = None) -> dict:
    """检查当前是否已登录，并尝试取回用户名。"""
    cookies = read_cookie_file(path)
    if not cookies.get("SESSDATA"):
        return {
            "loggedIn": False, "username": "", "hasCookie": bool(cookies),
            "avatar": None,
        }

    result = {"loggedIn": True, "username": "", "hasCookie": True, "avatar": None}
    try:
        resp = requests.get(
            NAV_URL,
            cookies=cookies,
            headers={"Referer": "https://www.bilibili.com/"},
            impersonate="chrome",
            timeout=30,
        )
        payload = resp.json()
        data = payload.get("data") or {}
        if data.get("isLogin"):
            result["username"] = data.get("uname") or ""
            face = str(data.get("face") or "").strip()
            if face:
                # 缓存头像到本地，避免每次打开页面都要回源 B 站
                avatar_path = appconfig.cache_dir() / "login_avatar.jpg"
                if _refresh_login_avatar(face, avatar_path, data.get("mid")):
                    result["avatar"] = "/api/login/avatar"
        else:
            # 登录态可能已失效
            result["loggedIn"] = False
    except Exception:
        # 接口不通不代表未登录，保守地认为已登录
        pass
    return result


def _refresh_login_avatar(face: str, avatar_path: Path, mid=None) -> bool:
    """下载登录用户头像到缓存目录（face URL 变化或文件缺失时才重新下载）。"""
    meta_path = avatar_path.with_suffix(".meta.txt")
    key = f"{mid or ''}\n{face}"
    try:
        if (
            avatar_path.is_file()
            and avatar_path.stat().st_size > 0
            and meta_path.is_file()
            and meta_path.read_text(encoding="utf-8") == key
        ):
            return True
        resp = requests.get(
            face,
            impersonate="chrome",
            headers={"Referer": "https://www.bilibili.com/"},
            timeout=30,
        )
        resp.raise_for_status()
        avatar_path.parent.mkdir(parents=True, exist_ok=True)
        avatar_path.write_bytes(resp.content)
        meta_path.write_text(key, encoding="utf-8")
        return True
    except Exception:
        return avatar_path.is_file()


def logout(path: Path | None = None) -> bool:
    """清除本地登录态。"""
    target = Path(path or appconfig.cookie_file())
    for cached in (
        appconfig.cache_dir() / "login_avatar.jpg",
        appconfig.cache_dir() / "login_avatar.meta.txt",
    ):
        cached.unlink(missing_ok=True)
    if target.is_file():
        target.unlink()
        return True
    return False
