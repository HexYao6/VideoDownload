"""从用户输入的文本中提取 BV 号，并解析 B 站短链接（b23.tv 等）。

支持：

- 直接粘贴 BV 号（可多个，空格/逗号/换行分隔）
- 粘贴视频链接（`bilibili.com/video/BV...`、手机链接、带分享文案的整段文本）
- 粘贴 `b23.tv` / `bili2233.cn` 短链，服务端跟随跳转后提取 BV

只对白名单内的短链域名发请求，避免被用来请求任意地址。
"""

from __future__ import annotations

import re

from curl_cffi import requests

# BV 号：BV + 10 位字母数字，前后不能再接字母数字，避免截取出错
BVID_RE = re.compile(r"(?<![0-9A-Za-z])BV[0-9A-Za-z]{10}(?![0-9A-Za-z])")

# 短链域名白名单
SHORT_LINK_HOSTS = {"b23.tv", "www.b23.tv", "bili2233.cn", "www.bili2233.cn"}
SHORT_LINK_RE = re.compile(
    r"https?://(?:www\.)?(?:b23\.tv|bili2233\.cn)/[0-9A-Za-z]+"
)

# 最多解析的短链数量，防止一次提交过多触发外部请求
MAX_SHORT_LINKS = 10


def extract_bvids(text: str) -> list[str]:
    """从文本中提取 BV 号，去重并保持出现顺序。"""
    seen: set[str] = set()
    result: list[str] = []
    for match in BVID_RE.findall(text or ""):
        if match not in seen:
            seen.add(match)
            result.append(match)
    return result


def extract_short_links(text: str) -> list[str]:
    """从文本中提取短链接，去重并保持顺序。"""
    seen: set[str] = set()
    links: list[str] = []
    for match in SHORT_LINK_RE.findall(text or ""):
        if match not in seen:
            seen.add(match)
            links.append(match)
    return links


def resolve_short_link(url: str, timeout: int = 15) -> str | None:
    """解析短链接，返回跳转后的 BV 号；失败返回 None。

    只允许对白名单域名发请求，并且限制跳转次数。
    """
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return None
        if (parsed.hostname or "").lower() not in SHORT_LINK_HOSTS:
            return None

        resp = requests.get(
            url,
            impersonate="chrome",
            allow_redirects=True,
            max_redirects=5,
            timeout=timeout,
        )
        final_url = str(getattr(resp, "url", "") or "")
        found = extract_bvids(final_url)
        return found[0] if found else None
    except Exception:
        return None


def parse_input(text: str) -> dict:
    """解析输入文本，返回 `{items: [{bvid}], unresolved: [{url, error}]}`。"""
    bvids = extract_bvids(text)
    seen = set(bvids)
    unresolved: list[dict] = []

    for url in extract_short_links(text)[:MAX_SHORT_LINKS]:
        # 短链里本身带 BV 的情况已经通过正则提取到了
        inline = extract_bvids(url)
        if inline:
            continue
        bvid = resolve_short_link(url)
        if bvid:
            if bvid not in seen:
                seen.add(bvid)
                bvids.append(bvid)
        else:
            unresolved.append({"url": url, "error": "短链接解析失败或未找到视频"})

    return {
        "items": [{"bvid": bvid} for bvid in bvids],
        "unresolved": unresolved,
    }
