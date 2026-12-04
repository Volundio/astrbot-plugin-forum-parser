from __future__ import annotations

import asyncio
import base64
import copy
import html
import json
import re
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import aiohttp
from astrbot.api import logger

from ..html_sanitizer import (
    MAX_CARD_INLINE_SINGLE_BYTES,
    MAX_FORWARD_SINGLE_IMAGE_BYTES,
    MiniNode,
    _fetch_image_as_data_uri,
    _file_to_data_uri_sync,
    _stream_single_image_to_scope,
    parse_html,
    process_post_html,
)
from ..io_guard import read_response_bounded
from ..models import (
    ForumLink,
    ForumLoginRequiredError,
    ForumParseError,
    ForumType,
    ParsedThread,
    ReactionItem,
    RelatedSubject,
    SubjectCharacterItem,
    SubjectInfoboxItem,
    SubjectMeta,
    SubjectTagItem,
)
from ..temp_manager import TempScope
from .base import DEFAULT_BROWSER_UA, BaseForumParser, parse_cookie_string

BGM_WEB_BASE = "https://bangumi.tv"
BGM_API_V0_BASE = "https://api.bgm.tv/v0"
BGM_NEXT_API_BASE = "https://next.bgm.tv/p1"
BGM_API_UA = (
    "Volundio/astrbot-plugin-forum-parser (https://github.com/Volundio/astrbot-plugin-forum-parser)"
)
BGM_SAME_SITE_HOSTS = {
    "bangumi.tv",
    "bgm.tv",
    "chii.in",
    "lain.bgm.tv",
}

BGM_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=14, connect=5, sock_connect=5, sock_read=9)
CHINA_TZ = timezone(timedelta(hours=8))

BG_IMAGE_URL_RE = re.compile(r"url\(['\"]?([^'\")]+)['\"]?\)", re.IGNORECASE)
DATA_LIKES_RE = re.compile(r"var\s+data_likes_list\s*=\s*(\{.*?\});", re.DOTALL)
SUBJECT_ID_RE = re.compile(r"/subject/(\d+)")
USER_ID_RE = re.compile(r"/user/([^/?#]+)")
BGM_SMILE_RE = re.compile(r"\(bgm(\d+)\)", re.IGNORECASE)
BGM_MUSUME_RE = re.compile(r"\(musume_(\d+)\)", re.IGNORECASE)
BGM_BLAKE_RE = re.compile(r"\(blake_(\d+)\)", re.IGNORECASE)
BGM_BMO_TEXT_RE = re.compile(r"\(bmo[A-Za-z0-9_:|=-]{1,200}\)")
BMO_SPAN_RE = re.compile(
    r'<span\b[^>]*\bclass="[^"]*\bbmo\b[^"]*"[^>]*\bdata-code="([^"]+)"[^>]*>(?:</span>)?',
    re.IGNORECASE,
)
BMO_SPAN_FALLBACK_RE = re.compile(
    r'<span\b[^>]*\bclass="[^"]*\bbmo\b[^"]*"[^>]*>.*?</span>',
    re.IGNORECASE | re.DOTALL,
)
BGM_CLASSIC_GIF_CODES = frozenset({11, 23})
BGM_BMO_JS_URL = f"{BGM_WEB_BASE}/js/lib/bmo/bmo.js"
BGM_BMO_MANIFEST_URL = f"{BGM_WEB_BASE}/js/lib/bmo/assets/manifest.local.json"

BGM_SUBJECT_TYPE_MAP: dict[int, tuple[str, str]] = {
    1: ("书籍", "读"),
    2: ("动画", "看"),
    3: ("音乐", "听"),
    4: ("游戏", "玩"),
    6: ("三次元", "看"),
}

SUBJECT_INFOBOX_PRIORITY_KEYS = (
    "别名",
    "话数",
    "集数",
    "卷数",
    "放送开始",
    "上映年度",
    "上映日期",
    "连载开始",
    "开始",
    "发售日",
    "发售日期",
    "发行日期",
    "出版日期",
    "播放结束",
    "结束",
    "播放电视台",
    "原作",
    "导演",
    "监督",
    "总导演",
    "系列构成",
    "脚本",
    "编剧",
    "人物设定",
    "角色设计",
    "作者",
    "作画",
    "插图",
    "音乐",
    "艺术家",
    "作曲",
    "动画制作",
    "制作",
    "开发",
    "发行",
    "出版社",
    "连载杂志",
    "游戏类型",
    "平台",
    "主演",
    "官方网站",
)

SUBJECT_RELATION_PRIORITY = {
    "前传": 0,
    "续集": 1,
    "主线故事": 2,
    "总集篇": 3,
    "番外篇": 4,
    "衍生": 5,
    "相同世界观": 6,
    "不同演绎": 7,
    "书籍": 8,
    "动画": 9,
    "游戏": 10,
    "三次元": 11,
    "原声集": 12,
    "片头曲": 13,
    "片尾曲": 14,
    "插入歌": 15,
    "角色歌": 16,
    "广播剧": 17,
}


def _bgm_rating_label(score: float, total: int) -> str:
    if total <= 0 or score <= 0:
        return ""
    if score >= 9.5:
        return "超神作"
    if score >= 8.5:
        return "神作"
    if score >= 7.5:
        return "力荐"
    if score >= 6.5:
        return "推荐"
    if score >= 5.5:
        return "不过不失"
    if score >= 4.5:
        return "较差"
    if score >= 3.5:
        return "很差"
    if score >= 2.5:
        return "不忍直视"
    return "惨不忍睹"


def _format_infobox_value(raw_val: Any) -> str:
    if isinstance(raw_val, str):
        val_str = re.sub(r"\s+", " ", raw_val).strip()
    elif isinstance(raw_val, list):
        sub_items: list[str] = []
        for entry in raw_val:
            if isinstance(entry, dict):
                k_part = re.sub(r"\s+", " ", str(entry.get("k") or "")).strip()
                v_part = re.sub(r"\s+", " ", str(entry.get("v") or "")).strip()
                if not v_part:
                    continue
                sub_items.append(f"{k_part}: {v_part}" if k_part else v_part)
            elif entry is not None:
                s = re.sub(r"\s+", " ", str(entry)).strip()
                if s:
                    sub_items.append(s)
        if not sub_items:
            return ""
        val_str = " / ".join(sub_items[:4])
        if len(sub_items) > 4:
            val_str = f"{val_str} 等{len(sub_items)}项"
    elif raw_val is not None:
        val_str = re.sub(r"\s+", " ", str(raw_val)).strip()
    else:
        return ""
    if len(val_str) > 110:
        return val_str[:110].rstrip() + "……"
    return val_str


def _extract_subject_infobox(
    raw_infobox: Any,
    *,
    name_cn: str,
    name_orig: str,
    max_items: int = 14,
) -> list[SubjectInfoboxItem]:
    if not isinstance(raw_infobox, list):
        return []
    prio_index = {k: i for i, k in enumerate(SUBJECT_INFOBOX_PRIORITY_KEYS)}
    parsed_rows: list[tuple[int, int, SubjectInfoboxItem]] = []
    seen_keys: set[str] = set()

    for idx, row in enumerate(raw_infobox):
        if not isinstance(row, dict):
            continue
        k = re.sub(r"\s+", " ", str(row.get("key") or "")).strip()
        if not k or k in seen_keys:
            continue
        if k in {"中文名", "简体中文名"} and str(row.get("value") or "").strip() in {
            name_cn,
            name_orig,
        }:
            continue
        v = _format_infobox_value(row.get("value"))
        if not v:
            continue
        seen_keys.add(k)
        rank = prio_index.get(k, 1000 + idx)
        parsed_rows.append((rank, idx, SubjectInfoboxItem(key=k, value=v)))

    parsed_rows.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in parsed_rows[:max_items]]


BGM_DATE_YMD_RE = re.compile(
    r"(?<!\d)(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?(?!\d)"
)
BGM_DATE_YM_RE = re.compile(r"^(\d{4})\s*[-/.年]\s*(\d{1,2})(?:\s*月|\b|$|[（(])")


def _normalize_bgm_date_str(raw: str) -> str:
    """将 Bangumi Wiki Infobox 或 API 中的日期文本规整为统一格式（优先 YYYY-MM-DD）。"""
    s = re.sub(r"\s+", " ", (raw or "").strip())
    if not s:
        return ""
    m_ymd = BGM_DATE_YMD_RE.search(s)
    if m_ymd:
        y, mo, d = int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y:04d}-{mo:02d}-{d:02d}"
    m_ym = BGM_DATE_YM_RE.match(s)
    if m_ym:
        y, mo = int(m_ym.group(1)), int(m_ym.group(2))
        if 1 <= mo <= 12:
            return f"{y:04d}-{mo:02d}"
    cleaned = re.sub(r"\s*[（(].*[）)]$", "", s).strip()
    return (cleaned or s)[:32]


def _find_infobox_date(raw_infobox: Any, keys: tuple[str, ...]) -> tuple[str, str]:
    """按优先级从原始 Infobox 列表中检索指定键的首个有效日期值。"""
    if not isinstance(raw_infobox, list):
        return "", ""
    key_map: dict[str, str] = {}
    for row in raw_infobox:
        if not isinstance(row, dict):
            continue
        k = re.sub(r"\s+", " ", str(row.get("key") or "")).strip()
        if not k or k in key_map:
            continue
        raw_val = row.get("value")
        candidate = ""
        if isinstance(raw_val, str):
            candidate = raw_val.strip()
        elif isinstance(raw_val, list):
            for entry in raw_val:
                if isinstance(entry, dict):
                    v_part = str(entry.get("v") or "").strip()
                    if v_part:
                        candidate = v_part
                        break
                elif entry is not None:
                    s_part = str(entry).strip()
                    if s_part:
                        candidate = s_part
                        break
        elif raw_val is not None:
            candidate = str(raw_val).strip()
        norm_val = _normalize_bgm_date_str(candidate)
        if norm_val:
            key_map[k] = norm_val

    for target_key in keys:
        if target_key in key_map:
            return target_key, key_map[target_key]
    return "", ""


def _resolve_subject_date_and_label(
    *,
    subj_type: int,
    platform_str: str,
    series: bool,
    api_date: str,
    raw_infobox: Any,
) -> tuple[str, str]:
    """根据条目分类、平台细分与 Infobox 字段解析最贴切的日期值与语义化标签。"""
    norm_api_date = _normalize_bgm_date_str(api_date)
    plat = (platform_str or "").strip()
    plat_upper = plat.upper()

    # 1 = 书籍：连载漫画/小说优先取 Infobox `开始` 作为“连载开始日”，单行本/画集等使用“发售日”/“出版日期”
    if subj_type == 1:
        _, serial_date = _find_infobox_date(
            raw_infobox, ("开始", "连载开始", "连载开始日", "开始连载")
        )
        if serial_date:
            return serial_date, "连载开始日"
        rel_key, rel_date = _find_infobox_date(
            raw_infobox, ("发售日", "发售日期", "出版日期", "发行日期")
        )
        if rel_key == "出版日期":
            return (norm_api_date or rel_date), "出版日期"
        if rel_key == "发行日期":
            return (norm_api_date or rel_date), "发行日期"
        if rel_date:
            return (norm_api_date or rel_date), "发售日"
        if series or plat == "漫画":
            return norm_api_date, "连载开始日"
        return norm_api_date, "发售日"

    # 2 = 动画：TV/WEB 为“首播日期”，剧场版/电影为“上映日期”，OVA/OAD 碟片为“发售日”
    if subj_type == 2:
        _, broadcast_date = _find_infobox_date(raw_infobox, ("放送开始", "首播", "首播日期"))
        _, movie_date = _find_infobox_date(raw_infobox, ("上映年度", "上映日期", "公映日期"))
        _, disc_date = _find_infobox_date(raw_infobox, ("发售日", "发售日期", "发行日期"))
        _, start_date = _find_infobox_date(raw_infobox, ("开始",))

        if "剧场版" in plat or "电影" in plat or (movie_date and not broadcast_date):
            return (norm_api_date or movie_date or start_date), "上映日期"
        if plat_upper in {"OVA", "OAD"} and not broadcast_date:
            return (norm_api_date or disc_date or start_date), "发售日"
        if not plat and disc_date and not broadcast_date and not movie_date:
            return (norm_api_date or disc_date), "发售日"
        return (
            norm_api_date or broadcast_date or start_date or movie_date or disc_date
        ), "首播日期"

    # 3 = 音乐：专辑/单曲统一采用“发售日期”（若仅标注“发行日期”则跟随）
    if subj_type == 3:
        rel_key, rel_date = _find_infobox_date(raw_infobox, ("发售日期", "发行日期", "发售日"))
        if rel_key == "发行日期":
            return (norm_api_date or rel_date), "发行日期"
        return (norm_api_date or rel_date), "发售日期"

    # 4 = 游戏：统一采用“发行日期”
    if subj_type == 4:
        _, rel_date = _find_infobox_date(raw_infobox, ("发行日期", "发售日期", "发售日"))
        return (norm_api_date or rel_date), "发行日期"

    # 6 = 三次元：电影/剧场版为“上映日期”，电视剧/日剧/欧美剧/综艺等为“首播日期”
    if subj_type == 6:
        _, movie_date = _find_infobox_date(raw_infobox, ("上映日期", "上映年度", "公映日期"))
        _, show_date = _find_infobox_date(raw_infobox, ("开始", "放送开始", "首播", "首播日期"))
        _, disc_date = _find_infobox_date(raw_infobox, ("发售日", "发售日期", "发行日期"))

        if "电影" in plat or "剧场版" in plat or "影院" in plat or (movie_date and not show_date):
            return (norm_api_date or movie_date or show_date), "上映日期"
        if disc_date and not show_date and not movie_date:
            return (norm_api_date or disc_date), "发售日"
        return (norm_api_date or show_date or movie_date), "首播日期"

    return norm_api_date, "日期"


BGM_KNOWN_BBCODE_TAGS = frozenset(
    {
        "b",
        "i",
        "u",
        "s",
        "mask",
        "color",
        "size",
        "align",
        "center",
        "left",
        "right",
        "url",
        "img",
        "quote",
        "code",
        "list",
    }
)


def _format_bgm_exc(exc: BaseException) -> str:
    msg = str(exc).strip()
    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return f"连接或读取超时 ({msg})" if msg else "连接或读取超时 (TimeoutError)"
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _format_ts_cn(ts: int | float | str | None) -> str:
    if ts is None or ts == "":
        return ""
    try:
        val = float(ts)
        if val > 1e11:
            val /= 1000.0
        if val <= 0:
            return ""
        return datetime.fromtimestamp(val, tz=CHINA_TZ).strftime("%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OSError):
        return str(ts)


def _resolve_bgm_url(raw: str) -> str:
    u = (raw or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return "https:" + u
    if u.startswith(("http://", "https://")):
        return u
    if u.startswith(("javascript:", "vbscript:", "data:", "file:", "mailto:")):
        return ""
    return urljoin(BGM_WEB_BASE + "/", u)


def _extract_bg_image_url(style_str: str) -> str:
    if not style_str:
        return ""
    m = BG_IMAGE_URL_RE.search(style_str)
    return _resolve_bgm_url(m.group(1)) if m else ""


def _split_floor_and_time(raw_meta: str) -> tuple[str, str]:
    """解析 `#1 - 2026-11-8 10:51` 为 `(floor, time)`。"""
    cleaned = re.sub(r"\s+", " ", (raw_meta or "").strip())
    if " - " in cleaned:
        fl, ts = cleaned.split(" - ", 1)
        return fl.strip(), ts.strip()
    return cleaned, ""


def _extract_leading_category(title: str) -> tuple[str, str]:
    m = re.match(r"^\[([^\[\]]{1,12})\]\s*(.+)$", (title or "").strip())
    if m:
        return m.group(1).strip(), m.group(2).strip()
    return "", (title or "").strip()


def _bgm_reaction_emoji_url(emoji_val: str) -> str:
    """根据 Bangumi data_likes_list 的 emoji 编号构造正确的贴贴表情地址（兼容零填充与分段目录）。"""
    e = (emoji_val or "").strip()
    if not e:
        return ""
    if e.isdigit():
        num = int(e)
        if 1 <= num <= 105:
            return f"{BGM_WEB_BASE}/img/smiles/tv/{num:02d}.gif"
        if 200 <= num <= 299:
            return f"{BGM_WEB_BASE}/img/smiles/tv_vs/bgm_{num}.png"
        if 500 <= num <= 599:
            return f"{BGM_WEB_BASE}/img/smiles/tv_500/bgm_{num}.gif"
    return f"{BGM_WEB_BASE}/img/smiles/tv/{e}.gif"


def _parse_likes_reactions(raw_html: str, post_id: str) -> tuple[int | None, list[ReactionItem]]:
    """从页面内联脚本 `var data_likes_list = ...` 提取指定楼层/日志的贴贴表态分布（兼容 dict 与 list）。"""
    if not raw_html or not post_id:
        return None, []
    m = DATA_LIKES_RE.search(raw_html)
    if not m:
        return None, []
    try:
        data = json.loads(m.group(1))
    except Exception:
        return None, []
    if not isinstance(data, dict):
        return None, []

    raw_target = data.get(str(post_id))
    if isinstance(raw_target, dict):
        raw_entries = list(raw_target.values())
    elif isinstance(raw_target, list):
        raw_entries = raw_target
    else:
        return None, []
    if not raw_entries:
        return None, []

    items: list[ReactionItem] = []
    total_cnt = 0
    for val in raw_entries:
        if not isinstance(val, dict):
            continue
        emoji = str(val.get("emoji") or "").strip()
        try:
            cnt = int(val.get("total") or 0)
        except (TypeError, ValueError):
            cnt = 0
        if cnt <= 0:
            continue
        total_cnt += cnt
        emoji_url = _bgm_reaction_emoji_url(emoji)
        items.append(
            ReactionItem(
                emoji_url=emoji_url,
                label=f"bgm{emoji}" if emoji else "👍",
                count=cnt,
            )
        )

    items.sort(key=lambda r: r.count, reverse=True)
    return (total_cnt if total_cnt > 0 else None), items[:10]


def _bgm_smile_url(code_num: int) -> str:
    """按 Bangumi 官方表情编号规则返回对应图标 URL（注意 bgm01~23 仅 11/23 为 .gif，其余为 .png）。"""
    if 1 <= code_num <= 23:
        ext = "gif" if code_num in BGM_CLASSIC_GIF_CODES else "png"
        return f"{BGM_WEB_BASE}/img/smiles/bgm/{code_num:02d}.{ext}"
    if 24 <= code_num <= 125:
        return f"{BGM_WEB_BASE}/img/smiles/tv/{code_num - 23:02d}.gif"
    if 200 <= code_num <= 299:
        return f"{BGM_WEB_BASE}/img/smiles/tv_vs/bgm_{code_num}.png"
    if 500 <= code_num <= 599:
        return f"{BGM_WEB_BASE}/img/smiles/tv_500/bgm_{code_num}.gif"
    return ""


def convert_bgm_bbcode_to_html(bbcode: str) -> str:
    """将 Bangumi (Chii BBCode) 文本安全转换为语义化 HTML（用于 next.bgm.tv API 兜底）。"""
    if not bbcode:
        return ""
    text = bbcode.replace("\r\n", "\n").replace("\r", "\n")

    # 预先保护 [code]...[/code] 与 [img]...[/img] 内容不被内部标签误切分
    protected_blocks: list[str] = []

    def _stash(fragment: str) -> str:
        idx = len(protected_blocks)
        protected_blocks.append(fragment)
        return f"\x00BGMPROT_{idx}\x00"

    text = re.sub(
        r"\[code\](.*?)\[/code\]",
        lambda m: _stash(f'<pre class="forum-code">{html.escape(m.group(1).strip())}</pre>'),
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )

    def _img_sub(m: re.Match[str]) -> str:
        raw_u = _resolve_bgm_url(m.group(1).strip())
        if not raw_u:
            return ""
        esc_u = html.escape(raw_u, quote=True)
        return _stash(f'<img class="forum-img" src="{esc_u}" alt="Bangumi图片" />')

    text = re.sub(r"\[img\](.*?)\[/img\]", _img_sub, text, flags=re.IGNORECASE | re.DOTALL)

    # 先进行 HTML 转义，防止 XSS 注入
    escaped = html.escape(text, quote=False)

    # 还原 `(bgmXXX)`、`(musume_XX)`、`(blake_XX)` 与 `(bmo...)` 表情为标准 HTML 节点
    def _smile_sub(m: re.Match[str]) -> str:
        num = int(m.group(1))
        su = _bgm_smile_url(num)
        if not su:
            return m.group(0)
        return _stash(
            f'<img src="{html.escape(su, quote=True)}" class="smile" '
            f'smileid="{num}" alt="(bgm{num})" />'
        )

    escaped = BGM_SMILE_RE.sub(_smile_sub, escaped)
    escaped = BGM_MUSUME_RE.sub(
        lambda m: _stash(
            f'<img src="https://lain.bgm.tv/img/smiles/musume/musume_{m.group(1)}.gif" '
            f'class="smile smile-dynamic" smileid="musume_{m.group(1)}" alt="(musume_{m.group(1)})" />'
        ),
        escaped,
    )
    escaped = BGM_BLAKE_RE.sub(
        lambda m: _stash(
            f'<img src="https://lain.bgm.tv/img/smiles/blake/blake_{m.group(1)}.gif" '
            f'class="smile smile-dynamic" smileid="blake_{m.group(1)}" alt="(blake_{m.group(1)})" />'
        ),
        escaped,
    )
    escaped = BGM_BMO_TEXT_RE.sub(
        lambda m: _stash(
            f'<span class="bmo" data-code="{html.escape(m.group(0), quote=True)}"></span>'
        ),
        escaped,
    )

    # 处理 [url=...]text[/url] 与 [url]link[/url]
    def _url_sub(m: re.Match[str]) -> str:
        href = _resolve_bgm_url(html.unescape((m.group(1) or m.group(2) or "").strip()))
        label = (m.group(2) or m.group(1) or "").strip()
        if not href:
            return label
        return f'<a href="{html.escape(href, quote=True)}">{label}</a>'

    escaped = re.sub(
        r"\[url=([^\]]+)\](.*?)\[/url\]|\[url\](.*?)\[/url\]",
        lambda m: (
            _url_sub(m)
            if m.group(1) is not None
            else (
                f'<a href="{html.escape(_resolve_bgm_url(html.unescape(m.group(3))), quote=True)}">'
                f"{m.group(3)}</a>"
                if _resolve_bgm_url(html.unescape(m.group(3)))
                else m.group(3)
            )
        ),
        escaped,
        flags=re.IGNORECASE | re.DOTALL,
    )

    # 简单成对标签多次迭代展开（由内向外）
    simple_rules = [
        (r"\[b\](.*?)\[/b\]", r"<strong>\1</strong>"),
        (r"\[i\](.*?)\[/i\]", r"<em>\1</em>"),
        (r"\[u\](.*?)\[/u\]", r"<u>\1</u>"),
        (r"\[s\](.*?)\[/s\]", r'<del class="forum-del">\1</del>'),
        (r"\[mask\](.*?)\[/mask\]", r'<span class="forum-spoiler">\1</span>'),
        (r"\[quote\](.*?)\[/quote\]", r'<div class="quote">\1</div>'),
        (r"\[center\](.*?)\[/center\]", r'<p style="text-align:center">\1</p>'),
        (r"\[right\](.*?)\[/right\]", r'<p style="text-align:right">\1</p>'),
        (r"\[left\](.*?)\[/left\]", r'<p style="text-align:left">\1</p>'),
        (r"\[align=(left|center|right)\](.*?)\[/align\]", r'<p style="text-align:\1">\2</p>'),
        (
            r"\[color=([#a-zA-Z0-9(),.\s]+)\](.*?)\[/color\]",
            r'<span style="color:\1">\2</span>',
        ),
        (r"\[size=(\d+(?:\.\d+)?)\](.*?)\[/size\]", r'<span style="font-size:\1px">\2</span>'),
    ]
    for _ in range(4):
        prev = escaped
        for pat, repl in simple_rules:
            escaped = re.sub(pat, repl, escaped, flags=re.IGNORECASE | re.DOTALL)
        if escaped == prev:
            break

    # 列表 [*] ...
    def _list_sub(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        items = [x.strip() for x in re.split(r"\[\*\]", inner) if x.strip()]
        if not items:
            return inner
        return "<ul>" + "".join(f"<li>{it}</li>" for it in items) + "</ul>"

    escaped = re.sub(r"\[list(?:=[^\]]*)?\](.*?)\[/list\]", _list_sub, escaped, flags=re.I | re.S)

    escaped = escaped.replace("\n", "<br />\n")

    for idx, frag in enumerate(protected_blocks):
        escaped = escaped.replace(f"\x00BGMPROT_{idx}\x00", frag)

    return escaped


class BangumiParser(BaseForumParser):
    """Bangumi 番组计划（bangumi.tv / bgm.tv / chii.in）小组话题与日志长评解析器。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        config: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(session, **kwargs)
        self.cfg: dict[str, Any] = dict(config or {})
        self._cached_bmo_js: str | None = None
        self._cached_bmo_manifest: dict[str, Any] | None = None
        self._bmo_png_cache: OrderedDict[str, str] = OrderedDict()

    def update_config(self, config: dict[str, Any] | None) -> None:
        self.cfg = dict(config or {})

    def _build_cookies(self) -> tuple[dict[str, str], bool]:
        raw_cookie = str(self.cfg.get("cookie") or "").strip()
        cookies = parse_cookie_string(raw_cookie) if raw_cookie else {}
        return cookies, bool(cookies)

    @property
    def _access_token(self) -> str:
        return str(self.cfg.get("access_token") or "").strip()

    async def _fetch_v0_api_json(
        self,
        path: str,
        *,
        use_token: bool = True,
    ) -> tuple[Any, int, str]:
        """调用 Bangumi 官方 API v0 (`https://api.bgm.tv/v0/...`)。"""
        url = f"{BGM_API_V0_BASE}/{path.lstrip('/')}"
        headers = {
            "User-Agent": BGM_API_UA,
            "Accept": "application/json",
        }
        token = self._access_token if use_token else ""
        if token:
            headers["Authorization"] = f"Bearer {token}"

        last_err = ""
        last_status = 0
        for attempt in range(2):
            req_headers = dict(headers)
            if attempt > 0:
                req_headers["Connection"] = "close"
            try:
                async with self.session.get(
                    url, headers=req_headers, timeout=BGM_REQUEST_TIMEOUT
                ) as resp:
                    last_status = resp.status
                    raw_bytes = await read_response_bounded(resp)
                    if resp.status == 200:
                        return json.loads(raw_bytes.decode("utf-8", errors="replace")), 200, ""
                    err_desc = f"HTTP {resp.status}"
                    try:
                        err_obj = json.loads(raw_bytes.decode("utf-8", errors="replace"))
                        if isinstance(err_obj, dict):
                            desc = str(
                                err_obj.get("description") or err_obj.get("title") or ""
                            ).strip()
                            if desc:
                                err_desc = f"HTTP {resp.status} ({desc})"
                    except Exception:
                        pass
                    last_err = err_desc
                    if (resp.status >= 500 or resp.status == 429) and attempt == 0:
                        continue
                    return None, resp.status, last_err
            except Exception as e:
                last_err = _format_bgm_exc(e)
                if attempt == 0:
                    continue
        return None, last_status, last_err

    async def _parse_subject_entry(
        self,
        tid: str,
        canonical_url: str,
        *,
        embed_images: bool,
        prefetch_data_uri: bool,
        enable_length_limit: bool,
        max_content_chars: int,
        temp_scope: TempScope | None,
        max_inline_single_bytes: int | None,
        max_download_single_bytes: int | None,
    ) -> ParsedThread:
        """通过 Bangumi 官方 API v0 获取并构建作品条目完整信息。"""
        has_token = bool(self._access_token)
        (
            (subj_data, status_main, err_main),
            (chars_data, _, _),
            (rels_data, _, _),
        ) = await asyncio.gather(
            self._fetch_v0_api_json(f"subjects/{tid}", use_token=True),
            self._fetch_v0_api_json(f"subjects/{tid}/characters", use_token=True),
            self._fetch_v0_api_json(f"subjects/{tid}/subjects", use_token=True),
        )

        # 若配置的 access_token 过期返回 401，自动无令牌重试一次以保障公开条目仍可正常解析
        if status_main == 401 and has_token:
            logger.warning("Bangumi API Access Token 返回 401 未授权，尝试以公开身份重取条目...")
            (
                (subj_data, status_main, err_main),
                (chars_data, _, _),
                (rels_data, _, _),
            ) = await asyncio.gather(
                self._fetch_v0_api_json(f"subjects/{tid}", use_token=False),
                self._fetch_v0_api_json(f"subjects/{tid}/characters", use_token=False),
                self._fetch_v0_api_json(f"subjects/{tid}/subjects", use_token=False),
            )
            if not isinstance(subj_data, dict):
                raise ForumLoginRequiredError(
                    "Bangumi API Access Token 无效或已过期，无法访问该受限条目，请在插件设置中更新 bangumi.access_token。"
                )

        if not isinstance(subj_data, dict):
            if status_main == 404:
                if not has_token:
                    raise ForumParseError(
                        f"未找到 Bangumi 条目 #{tid}（条目不存在，或属于 NSFW/受限条目需在插件设置中填写 bangumi.access_token）。"
                    )
                raise ForumParseError(
                    f"未找到 Bangumi 条目 #{tid}（条目不存在或当前令牌无权访问）。"
                )
            if status_main == 401:
                raise ForumLoginRequiredError(
                    "访问 Bangumi 条目需要有效令牌，请在插件设置中填写 bangumi.access_token。"
                )
            raise ForumParseError(f"获取 Bangumi 条目 #{tid} 失败：{err_main or '官方 API 无响应'}")

        try:
            subj_type = int(subj_data.get("type") or 2)
        except (TypeError, ValueError):
            subj_type = 2
        type_name, verb = BGM_SUBJECT_TYPE_MAP.get(subj_type, ("条目", "看"))
        platform_str = str(subj_data.get("platform") or "").strip()

        name_orig = html.unescape(str(subj_data.get("name") or "")).strip()
        name_cn = html.unescape(str(subj_data.get("name_cn") or "")).strip()
        display_title = name_cn or name_orig or f"Bangumi 条目 #{tid}"

        is_series = bool(subj_data.get("series"))
        air_date, date_label = _resolve_subject_date_and_label(
            subj_type=subj_type,
            platform_str=platform_str,
            series=is_series,
            api_date=str(subj_data.get("date") or ""),
            raw_infobox=subj_data.get("infobox"),
        )
        try:
            eps_val = int(subj_data.get("eps") or 0)
        except (TypeError, ValueError):
            eps_val = 0
        try:
            total_eps_val = int(subj_data.get("total_episodes") or 0)
        except (TypeError, ValueError):
            total_eps_val = 0
        try:
            volumes_val = int(subj_data.get("volumes") or 0)
        except (TypeError, ValueError):
            volumes_val = 0

        eff_eps = eps_val if eps_val > 0 else total_eps_val
        eps_parts: list[str] = []
        if volumes_val > 0:
            eps_parts.append(f"{volumes_val} 卷")
        if eff_eps > 0:
            unit = "曲" if subj_type == 3 else "话"
            eps_parts.append(f"{eff_eps} {unit}")
        eps_label = " · ".join(eps_parts)

        raw_summary = (
            str(subj_data.get("summary") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        )
        is_truncated = False
        if enable_length_limit and max_content_chars > 0 and len(raw_summary) > max_content_chars:
            raw_summary = raw_summary[:max_content_chars].rstrip() + "……"
            is_truncated = True

        # 评分与 10~1 分分布柱状图
        rating_obj = subj_data.get("rating") if isinstance(subj_data.get("rating"), dict) else {}
        try:
            rating_score = float(rating_obj.get("score") or 0.0)
        except (TypeError, ValueError):
            rating_score = 0.0
        try:
            rating_total = int(rating_obj.get("total") or 0)
        except (TypeError, ValueError):
            rating_total = 0
        try:
            rating_rank = int(rating_obj.get("rank") or 0)
        except (TypeError, ValueError):
            rating_rank = 0

        count_map = rating_obj.get("count") if isinstance(rating_obj.get("count"), dict) else {}
        score_counts = {
            s: max(0, int(count_map.get(str(s)) or count_map.get(s) or 0)) for s in range(1, 11)
        }
        max_bucket = max(score_counts.values(), default=0)
        rating_bars: list[tuple[int, int, float]] = []
        if rating_total > 0 and max_bucket > 0:
            for s in range(10, 0, -1):
                cnt = score_counts[s]
                pct = round((cnt / max_bucket) * 100.0, 1) if cnt > 0 else 0.0
                rating_bars.append((s, cnt, pct))

        # 收藏状态统计（按条目类型自适应 想看/想读/想听/想玩）
        col_obj = (
            subj_data.get("collection") if isinstance(subj_data.get("collection"), dict) else {}
        )
        col_defs = [
            (f"想{verb}", "wish"),
            (f"{verb}过", "collect"),
            (f"在{verb}", "doing"),
            ("搁置", "on_hold"),
            ("抛弃", "dropped"),
        ]
        collections: list[tuple[str, int]] = []
        total_collect_users = 0
        for label_cn, col_key in col_defs:
            try:
                c_val = int(col_obj.get(col_key) or 0)
            except (TypeError, ValueError):
                c_val = 0
            total_collect_users += c_val
            if c_val > 0:
                collections.append((label_cn, c_val))

        # 元标签 + 热门用户标签（去重保序）
        tags_list: list[SubjectTagItem] = []
        seen_tags: set[str] = set()
        for mt in subj_data.get("meta_tags") or []:
            mt_name = str(mt or "").strip()
            if mt_name and mt_name.lower() not in seen_tags:
                seen_tags.add(mt_name.lower())
                tags_list.append(SubjectTagItem(name=mt_name, count=0, is_meta=True))
        for ut in subj_data.get("tags") or []:
            if not isinstance(ut, dict):
                continue
            ut_name = str(ut.get("name") or "").strip()
            if not ut_name or ut_name.lower() in seen_tags:
                continue
            try:
                ut_cnt = int(ut.get("count") or 0)
            except (TypeError, ValueError):
                ut_cnt = 0
            seen_tags.add(ut_name.lower())
            tags_list.append(SubjectTagItem(name=ut_name, count=ut_cnt, is_meta=False))
            if len(tags_list) >= 16:
                break

        infobox_items = _extract_subject_infobox(
            subj_data.get("infobox"), name_cn=name_cn, name_orig=name_orig
        )

        # 主要角色与配音（主角优先，最多展示 6 名）
        characters: list[SubjectCharacterItem] = []
        if isinstance(chars_data, list):
            role_rank = {"主角": 0, "配角": 1}
            indexed_chars = [
                (role_rank.get(str(c.get("relation") or "").strip(), 2), idx, c)
                for idx, c in enumerate(chars_data)
                if isinstance(c, dict) and c.get("name")
            ]
            indexed_chars.sort(key=lambda x: (x[0], x[1]))
            for _, _, ch in indexed_chars[:6]:
                ch_imgs = ch.get("images") if isinstance(ch.get("images"), dict) else {}
                ch_av = _resolve_bgm_url(
                    str(ch_imgs.get("grid") or ch_imgs.get("small") or ch_imgs.get("medium") or "")
                )
                actors = ch.get("actors") if isinstance(ch.get("actors"), list) else []
                cv_name = ""
                if actors and isinstance(actors[0], dict):
                    cv_name = str(actors[0].get("name") or "").strip()
                characters.append(
                    SubjectCharacterItem(
                        character_id=str(ch.get("id") or ""),
                        name=str(ch.get("name") or "").strip(),
                        role=str(ch.get("relation") or "").strip(),
                        cv=cv_name,
                        avatar=ch_av,
                    )
                )

        # 关联作品条目（前传/续集/原作/衍生优先，最多展示 6 项）
        related_subjects: list[RelatedSubject] = []
        if isinstance(rels_data, list):
            indexed_rels = [
                (
                    SUBJECT_RELATION_PRIORITY.get(str(r.get("relation") or "").strip(), 99),
                    idx,
                    r,
                )
                for idx, r in enumerate(rels_data)
                if isinstance(r, dict) and (r.get("name_cn") or r.get("name"))
            ]
            indexed_rels.sort(key=lambda x: (x[0], x[1]))
            for _, _, rel in indexed_rels[:6]:
                r_imgs = rel.get("images") if isinstance(rel.get("images"), dict) else {}
                r_cov = _resolve_bgm_url(
                    str(r_imgs.get("common") or r_imgs.get("small") or r_imgs.get("medium") or "")
                )
                r_cn = html.unescape(str(rel.get("name_cn") or "")).strip()
                r_orig = html.unescape(str(rel.get("name") or "")).strip()
                r_title = r_cn or r_orig
                r_sub = r_orig if (r_cn and r_orig and r_orig != r_cn) else ""
                related_subjects.append(
                    RelatedSubject(
                        subject_id=str(rel.get("id") or ""),
                        title=r_title,
                        subtitle=r_sub,
                        cover=r_cov,
                        relation=str(rel.get("relation") or "").strip(),
                    )
                )

        # 海报封面与辅助缩略图预拉取（主封面支持 TempScope 单次落盘供合并转发原图复用）
        imgs_obj = subj_data.get("images") if isinstance(subj_data.get("images"), dict) else {}
        orig_cover_url = _resolve_bgm_url(
            str(imgs_obj.get("large") or imgs_obj.get("medium") or imgs_obj.get("common") or "")
        )
        card_cover_url = _resolve_bgm_url(
            str(imgs_obj.get("medium") or imgs_obj.get("common") or imgs_obj.get("large") or "")
        )
        post_image_urls = [orig_cover_url] if orig_cover_url else []
        pre_downloaded_files: dict[int, str] = {}
        inlined_cover = ""

        eff_inline_cap = (
            max_inline_single_bytes
            if (max_inline_single_bytes is not None and max_inline_single_bytes > 0)
            else MAX_CARD_INLINE_SINGLE_BYTES
        )
        eff_dl_cap = (
            max_download_single_bytes
            if (max_download_single_bytes is not None and max_download_single_bytes > 0)
            else MAX_FORWARD_SINGLE_IMAGE_BYTES
        )

        if embed_images and prefetch_data_uri:
            thumb_tasks: dict[str, asyncio.Task[str | None]] = {}

            def _sched_thumb(u: str, cap: int = 256 * 1024) -> None:
                if u and u.startswith("http") and u not in thumb_tasks:
                    thumb_tasks[u] = asyncio.create_task(
                        _fetch_image_as_data_uri(
                            self.session,
                            u,
                            referer=canonical_url,
                            same_site_hosts=BGM_SAME_SITE_HOSTS,
                            max_bytes=cap,
                        )
                    )

            for ch in characters:
                _sched_thumb(ch.avatar, cap=256 * 1024)
            for rs in related_subjects:
                _sched_thumb(rs.cover, cap=384 * 1024)

            if orig_cover_url and temp_scope is not None:
                fb_covers = (
                    [card_cover_url] if card_cover_url and card_cover_url != orig_cover_url else []
                )
                local_cov, cov_sz = await _stream_single_image_to_scope(
                    self.session,
                    orig_cover_url,
                    temp_scope,
                    referer=canonical_url,
                    cookies=None,
                    same_site_hosts=BGM_SAME_SITE_HOSTS,
                    max_bytes=max(eff_dl_cap, eff_inline_cap),
                    fallback_urls=fb_covers,
                )
                if local_cov is not None and cov_sz > 0:
                    pre_downloaded_files[0] = str(local_cov)
                    if cov_sz <= eff_inline_cap:
                        try:
                            inlined_cover = await asyncio.to_thread(
                                _file_to_data_uri_sync, local_cov
                            )
                        except Exception:
                            inlined_cover = ""
                    elif card_cover_url and card_cover_url != orig_cover_url:
                        inlined_cover = (
                            await _fetch_image_as_data_uri(
                                self.session,
                                card_cover_url,
                                referer=canonical_url,
                                same_site_hosts=BGM_SAME_SITE_HOSTS,
                                max_bytes=eff_inline_cap,
                            )
                            or ""
                        )
            elif card_cover_url:
                inlined_cover = (
                    await _fetch_image_as_data_uri(
                        self.session,
                        card_cover_url,
                        referer=canonical_url,
                        same_site_hosts=BGM_SAME_SITE_HOSTS,
                        max_bytes=eff_inline_cap,
                    )
                    or ""
                )

            if thumb_tasks:
                thumb_res = await asyncio.gather(*thumb_tasks.values(), return_exceptions=True)
                thumb_map = {
                    u: r
                    for u, r in zip(thumb_tasks.keys(), thumb_res, strict=True)
                    if isinstance(r, str) and r
                }
            else:
                thumb_map = {}

            for ch in characters:
                ch.avatar = thumb_map.get(ch.avatar, "")
            for rs in related_subjects:
                rs.cover = thumb_map.get(rs.cover, "")
        else:
            for ch in characters:
                ch.avatar = ""
            for rs in related_subjects:
                rs.cover = ""

        subject_meta = SubjectMeta(
            subject_type=subj_type,
            type_name=type_name,
            platform=platform_str,
            name_orig=name_orig,
            name_cn=name_cn,
            cover=inlined_cover,
            summary=raw_summary,
            air_date=air_date,
            date_label=date_label,
            eps_label=eps_label,
            nsfw=bool(subj_data.get("nsfw")),
            series=is_series,
            rating_score=rating_score,
            rating_label=_bgm_rating_label(rating_score, rating_total),
            rating_rank=rating_rank,
            rating_total=rating_total,
            rating_bars=rating_bars,
            collections=collections,
            tags=tags_list,
            infobox=infobox_items,
            characters=characters,
        )

        safe_summary_html = (
            "".join(
                f"<p>{html.escape(p.strip())}</p>" for p in raw_summary.split("\n") if p.strip()
            )
            if raw_summary
            else ""
        )

        return ParsedThread(
            forum=ForumType.BANGUMI,
            tid=str(subj_data.get("id") or tid),
            pid="",
            floor_label=f"{type_name}条目",
            is_main_post=True,
            is_thread_author=True,
            url=canonical_url,
            title=display_title,
            author=platform_str or type_name,
            forum_name=f"Bangumi {type_name}",
            category=type_name,
            created_at=air_date,
            views=total_collect_users if total_collect_users > 0 else None,
            replies=rating_total if rating_total > 0 else None,
            content_html=safe_summary_html,
            is_truncated=is_truncated,
            truncated_at_chars=len(raw_summary) if is_truncated else 0,
            post_image_urls=post_image_urls,
            sub_type="subject",
            related_subjects=related_subjects,
            pre_downloaded_files=pre_downloaded_files,
            has_uninlined_images=bool(
                embed_images and prefetch_data_uri and orig_cover_url and not inlined_cover
            ),
            subject_meta=subject_meta,
        )

    def get_media_auth_context(self) -> tuple[dict[str, str] | None, set[str]]:
        cookies, has_auth = self._build_cookies()
        return (cookies if has_auth else None), BGM_SAME_SITE_HOSTS

    async def _fetch_web_html(
        self, url: str, cookies: dict[str, str] | None
    ) -> tuple[str | None, str]:
        headers = {
            "User-Agent": DEFAULT_BROWSER_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": BGM_WEB_BASE + "/",
        }
        last_err = ""
        for attempt in range(2):
            req_headers = dict(headers)
            if attempt > 0:
                req_headers["Connection"] = "close"
            try:
                async with self.session.get(
                    url,
                    headers=req_headers,
                    cookies=cookies or None,
                    timeout=BGM_REQUEST_TIMEOUT,
                    allow_redirects=True,
                ) as resp:
                    if resp.status != 200:
                        last_err = f"HTTP {resp.status}"
                        if resp.status >= 500 and attempt == 0:
                            continue
                        return None, last_err
                    raw_bytes = await read_response_bounded(resp)
                    return raw_bytes.decode("utf-8", errors="replace"), ""
            except Exception as e:
                last_err = _format_bgm_exc(e)
                if attempt == 0:
                    continue
        logger.warning(f"Bangumi 网页请求失败 ({url}): {last_err}")
        return None, last_err

    async def _fetch_next_api_json(self, path: str) -> tuple[Any, str]:
        url = f"{BGM_NEXT_API_BASE}/{path.lstrip('/')}"
        headers = {
            "User-Agent": BGM_API_UA,
            "Accept": "application/json",
        }
        last_err = ""
        for attempt in range(2):
            req_headers = dict(headers)
            if attempt > 0:
                req_headers["Connection"] = "close"
            try:
                async with self.session.get(
                    url, headers=req_headers, timeout=BGM_REQUEST_TIMEOUT
                ) as resp:
                    if resp.status != 200:
                        last_err = f"HTTP {resp.status}"
                        if resp.status >= 500 and attempt == 0:
                            continue
                        return None, last_err
                    raw_bytes = await read_response_bounded(resp)
                    return json.loads(raw_bytes.decode("utf-8", errors="replace")), ""
            except Exception as e:
                last_err = _format_bgm_exc(e)
                if attempt == 0:
                    continue
        return None, last_err

    @staticmethod
    def _extract_notice_error(doc: MiniNode) -> str:
        notice = doc.find_first(id_exact="colunmNotice") or doc.find_first(id_exact="columnNotice")
        if notice is None:
            return ""
        text_el = notice.find_first(class_name="text")
        if text_el:
            return text_el.inner_text().strip()
        msg_el = notice.find_first(class_name="message")
        return msg_el.inner_text().strip() if msg_el else "页面无法访问"

    @staticmethod
    def _extract_reply_div(
        doc: MiniNode,
        post_div: MiniNode,
        *,
        op_uid: str,
    ) -> dict[str, Any]:
        """提取评论区主回复或楼中楼子回复的详细信息。"""
        post_pid = post_div.get_attr("id").removeprefix("post_").strip()
        is_sub = "sub_reply_bg" in post_div.classes

        re_info = post_div.find_first(class_name="re_info")
        small_el = re_info.find_first(tag="small") if re_info else None
        floor_txt, created_at = _split_floor_and_time(small_el.inner_text() if small_el else "")

        author = "匿名"
        author_id = ""
        inner = post_div.find_first(class_name="inner")
        if inner:
            author_a = inner.find_first(tag="a", class_name="l")
            if author_a:
                author = author_a.inner_text().strip() or author
                m_uid = USER_ID_RE.search(author_a.get_attr("href"))
                if m_uid:
                    author_id = m_uid.group(1)

        if not author_id:
            author_id = post_div.get_attr("data-item-user").strip()

        sign_el = post_div.find_first(class_name="sign")
        author_sign = sign_el.inner_text().strip() if sign_el else ""
        if author_sign.startswith("(") and author_sign.endswith(")"):
            author_sign = author_sign[1:-1].strip()

        avatar_url = ""
        av_span = post_div.find_first(class_name="avatarNeue")
        if av_span:
            avatar_url = _extract_bg_image_url(av_span.get_attr("style"))

        # 正文与子回复父楼引用上下文
        raw_html = ""
        if is_sub:
            cmt_div = post_div.find_first(class_name="cmt_sub_content")
            raw_html = "".join(c.to_html() for c in cmt_div.children) if cmt_div else ""

            # 查找所属父回复以还原语境
            parent_row = post_div.parent
            while parent_row is not None and "row_reply" not in parent_row.classes:
                parent_row = parent_row.parent
            if parent_row is not None:
                p_re_info = parent_row.find_first(class_name="re_info")
                p_small = p_re_info.find_first(tag="small") if p_re_info else None
                p_fl, _ = _split_floor_and_time(p_small.inner_text() if p_small else "")
                p_inner = parent_row.find_first(class_name="inner")
                p_author_a = p_inner.find_first(tag="a", class_name="l") if p_inner else None
                p_author = p_author_a.inner_text().strip() if p_author_a else "层主"
                p_msg_el = parent_row.find_first(class_name="message")
                p_snippet = re.sub(r"\s+", " ", p_msg_el.inner_text().strip()) if p_msg_el else ""
                if len(p_snippet) > 140:
                    p_snippet = p_snippet[:140] + "……"
                if p_snippet:
                    quote_hdr = (
                        f"@{html.escape(p_author)} ({html.escape(p_fl)})"
                        if p_fl
                        else f"@{html.escape(p_author)}"
                    )
                    raw_html = (
                        f'<div class="quote"><strong>{quote_hdr}：</strong>'
                        f"<br />{html.escape(p_snippet)}</div>{raw_html}"
                    )
        else:
            msg_el = post_div.find_first(class_name="message")
            raw_html = "".join(c.to_html() for c in msg_el.children) if msg_el else ""

        item_uid = post_div.get_attr("data-item-user").strip()
        is_thread_author = bool(op_uid and item_uid and op_uid == item_uid)
        fl_badge = floor_txt or f"PID #{post_pid}"
        if is_thread_author and fl_badge != "#1":
            floor_label = f"楼主 · {fl_badge}"
        else:
            floor_label = fl_badge

        return {
            "pid": post_pid,
            "floor_label": floor_label,
            "is_main_post": False,
            "is_thread_author": is_thread_author,
            "author": author,
            "author_id": author_id,
            "author_avatar": avatar_url,
            "author_sign": author_sign,
            "created_at": created_at,
            "raw_html": raw_html,
        }

    def _parse_topic_html(
        self,
        raw_html: str,
        *,
        sub_type: str,
        tid: str,
        target_pid: str,
    ) -> dict[str, Any]:
        doc = parse_html(raw_html)
        notice_err = self._extract_notice_error(doc)
        if notice_err:
            raise ForumParseError(notice_err)

        forum_name = ""
        group_icon = ""
        raw_title = ""
        related_subjects: list[RelatedSubject] = []

        if sub_type == "subject_topic":
            hdr_title = doc.find_first(tag="h1", class_name="title")
            if hdr_title:
                raw_title = hdr_title.inner_text().strip()
            subj_info = doc.find_first(id_exact="subject_inner_info")
            if subj_info:
                av_a = subj_info.find_first(tag="a", class_name="avatar")
                if av_a:
                    img = av_a.find_first(tag="img")
                    if img:
                        group_icon = _resolve_bgm_url(img.get_attr("src"))
                    m_sid = SUBJECT_ID_RE.search(av_a.get_attr("href"))
                    subj_id = m_sid.group(1) if m_sid else ""
                else:
                    subj_id = ""
                first_li_a = subj_info.find_first(tag="li")
                if first_li_a:
                    link_a = first_li_a.find_first(tag="a")
                    if link_a:
                        forum_name = link_a.inner_text().strip()
                if forum_name and subj_id:
                    related_subjects.append(
                        RelatedSubject(
                            subject_id=subj_id,
                            title=forum_name,
                            subtitle="",
                            cover=group_icon,
                        )
                    )
        else:
            page_hdr = doc.find_first(id_exact="pageHeader")
            h1 = page_hdr.find_first(tag="h1") if page_hdr else None
            if h1:
                grp_span = h1.find_first(tag="span")
                if grp_span:
                    grp_a = grp_span.find_first(tag="a", class_name="avatar")
                    if grp_a:
                        grp_img = grp_a.find_first(tag="img")
                        if grp_img:
                            group_icon = _resolve_bgm_url(grp_img.get_attr("src"))
                        forum_name = re.sub(r"\s+", " ", grp_a.inner_text()).strip()
                # 取 h1 中不属于顶部面包屑 span 的正文文本作为主标题
                title_parts = [
                    ch.inner_text() if not ch.is_text else ch.text
                    for ch in h1.children
                    if ch is not grp_span and (ch.is_text or ch.tag != "br")
                ]
                raw_title = re.sub(r"\s+", " ", "".join(title_parts)).strip()

        category, title = _extract_leading_category(raw_title or f"Bangumi 话题 #{tid}")

        post_topic = doc.find_first(class_name="postTopic")
        if post_topic is None:
            raise ForumParseError("未能从 Bangumi 页面提取到话题主楼内容")

        op_pid = post_topic.get_attr("id").removeprefix("post_").strip()
        op_uid = post_topic.get_attr("data-item-user").strip()

        cmt_list = doc.find_first(id_exact="comment_list")
        reply_divs = cmt_list.find_all(tag="div", id_prefix="post_") if cmt_list is not None else []
        replies_count = len(reply_divs)

        # 指定楼层匹配（若传入 #post_... 且不等于主楼 post_id）
        if target_pid and target_pid != op_pid:
            target_div = (
                cmt_list.find_first(tag="div", id_exact=f"post_{target_pid}")
                if cmt_list is not None
                else None
            )
            if target_div is None:
                raise ForumParseError(f"页面中未找到指定楼层 (#post_{target_pid})")
            rep = self._extract_reply_div(doc, target_div, op_uid=op_uid)
            score, reactions = _parse_likes_reactions(raw_html, target_pid)
            return {
                "tid": tid,
                "pid": rep["pid"],
                "floor_label": rep["floor_label"],
                "is_main_post": False,
                "is_thread_author": rep["is_thread_author"],
                "title": title,
                "category": category,
                "forum_name": forum_name
                or ("条目讨论" if sub_type == "subject_topic" else "小组讨论"),
                "group_icon": group_icon,
                "author": rep["author"],
                "author_id": rep["author_id"],
                "author_avatar": rep["author_avatar"],
                "author_sign": rep["author_sign"],
                "created_at": rep["created_at"],
                "reading_time": "",
                "replies": replies_count,
                "score": score,
                "reactions": reactions,
                "related_subjects": related_subjects,
                "raw_html": rep["raw_html"],
            }

        # 提取主楼
        re_info = post_topic.find_first(class_name="re_info")
        small_el = re_info.find_first(tag="small") if re_info else None
        floor_txt, created_at = _split_floor_and_time(small_el.inner_text() if small_el else "")

        author = "匿名"
        author_id = ""
        inner = post_topic.find_first(class_name="inner")
        if inner:
            author_a = inner.find_first(tag="a", class_name="l")
            if author_a:
                author = author_a.inner_text().strip() or author
                m_uid = USER_ID_RE.search(author_a.get_attr("href"))
                if m_uid:
                    author_id = m_uid.group(1)
        if not author_id:
            author_id = op_uid

        sign_el = post_topic.find_first(class_name="sign")
        author_sign = sign_el.inner_text().strip() if sign_el else ""
        if author_sign.startswith("(") and author_sign.endswith(")"):
            author_sign = author_sign[1:-1].strip()

        avatar_url = ""
        av_span = post_topic.find_first(class_name="avatarNeue")
        if av_span:
            avatar_url = _extract_bg_image_url(av_span.get_attr("style"))

        topic_content = post_topic.find_first(class_name="topic_content")
        content_html = "".join(c.to_html() for c in topic_content.children) if topic_content else ""
        score, reactions = _parse_likes_reactions(raw_html, op_pid)

        return {
            "tid": tid,
            "pid": op_pid,
            "floor_label": f"楼主 · {floor_txt}" if floor_txt else "楼主 · #1",
            "is_main_post": True,
            "is_thread_author": True,
            "title": title,
            "category": category,
            "forum_name": forum_name or ("条目讨论" if sub_type == "subject_topic" else "小组讨论"),
            "group_icon": group_icon,
            "author": author,
            "author_id": author_id,
            "author_avatar": avatar_url,
            "author_sign": author_sign,
            "created_at": created_at,
            "reading_time": "",
            "replies": replies_count,
            "score": score,
            "reactions": reactions,
            "related_subjects": related_subjects,
            "raw_html": content_html,
        }

    def _parse_blog_html(
        self,
        raw_html: str,
        *,
        tid: str,
        target_pid: str,
    ) -> dict[str, Any]:
        doc = parse_html(raw_html)
        notice_err = self._extract_notice_error(doc)
        if notice_err:
            raise ForumParseError(notice_err)

        entry = doc.find_first(id_exact="viewEntry")
        if entry is None:
            raise ForumParseError("未能从 Bangumi 页面提取到日志内容")

        h1_title = entry.find_first(tag="h1", class_name="title")
        raw_title = h1_title.inner_text().strip() if h1_title else f"Bangumi 日志 #{tid}"
        category, title = _extract_leading_category(raw_title)

        op_author = "匿名"
        op_uid = ""
        op_avatar = ""
        user_card = entry.find_first(class_name="user-card")
        if user_card:
            av_img = user_card.find_first(tag="img")
            if av_img:
                op_avatar = _resolve_bgm_url(av_img.get_attr("src"))
            title_box = user_card.find_first(class_name="title")
            if title_box:
                a_el = title_box.find_first(tag="a")
                if a_el:
                    op_author = a_el.inner_text().strip() or op_author
                    m_uid = USER_ID_RE.search(a_el.get_attr("href"))
                    if m_uid:
                        op_uid = m_uid.group(1)

        created_at = ""
        reading_time = ""
        time_div = entry.find_first(class_name="time")
        if time_div:
            raw_time = re.sub(r"\s+", " ", time_div.inner_text()).strip()
            parts = [p.strip() for p in raw_time.split("·") if p.strip()]
            if parts:
                created_at = parts[0]
            for p in parts[1:]:
                if "阅读" in p:
                    reading_time = p
                    break

        cmt_list = doc.find_first(id_exact="comment_list")
        reply_divs = cmt_list.find_all(tag="div", id_prefix="post_") if cmt_list is not None else []
        replies_count = len(reply_divs)

        # 解析关联作品条目卡片
        related_subjects: list[RelatedSubject] = []
        rel_box = doc.find_first(class_name="entry-related-subjects")
        if rel_box:
            for card in rel_box.find_all(class_name="subject-card")[:6]:
                cov_img = card.find_first(tag="img")
                cover = _resolve_bgm_url(cov_img.get_attr("src")) if cov_img else ""
                p_title = card.find_first(tag="p", class_name="title")
                t_a = p_title.find_first(tag="a") if p_title else None
                if not t_a:
                    continue
                m_sid = SUBJECT_ID_RE.search(t_a.get_attr("href"))
                sid = m_sid.group(1) if m_sid else ""
                s_title = re.sub(r"\s+", " ", t_a.inner_text()).strip()
                p_tip = card.find_first(tag="p", class_name="tip")
                s_sub = re.sub(r"\s+", " ", p_tip.inner_text()).strip() if p_tip else ""
                if s_title:
                    related_subjects.append(
                        RelatedSubject(subject_id=sid, title=s_title, subtitle=s_sub, cover=cover)
                    )

        # 若指定具体评论楼层 #post_...
        if target_pid:
            target_div = (
                cmt_list.find_first(tag="div", id_exact=f"post_{target_pid}")
                if cmt_list is not None
                else None
            )
            if target_div is None:
                raise ForumParseError(f"日志页面中未找到指定评论 (#post_{target_pid})")
            rep = self._extract_reply_div(doc, target_div, op_uid=op_uid)
            # 对评论中的“作者”再结合 op_author 二次核对
            if not rep["is_thread_author"] and rep["author"] == op_author:
                rep["is_thread_author"] = True
                if rep["floor_label"] and not rep["floor_label"].startswith("楼主"):
                    rep["floor_label"] = f"楼主 · {rep['floor_label']}"
            score, reactions = _parse_likes_reactions(raw_html, target_pid)
            return {
                "tid": tid,
                "pid": rep["pid"],
                "floor_label": rep["floor_label"],
                "is_main_post": False,
                "is_thread_author": rep["is_thread_author"],
                "title": title,
                "category": category,
                "forum_name": "日志 · 长评",
                "group_icon": "",
                "author": rep["author"],
                "author_id": rep["author_id"],
                "author_avatar": rep["author_avatar"],
                "author_sign": rep["author_sign"],
                "created_at": rep["created_at"],
                "reading_time": "",
                "replies": replies_count,
                "score": score,
                "reactions": reactions,
                "related_subjects": related_subjects,
                "raw_html": rep["raw_html"],
            }

        content_div = doc.find_first(id_exact="entry_content")
        content_html = "".join(c.to_html() for c in content_div.children) if content_div else ""
        score, reactions = _parse_likes_reactions(raw_html, tid)

        return {
            "tid": tid,
            "pid": "",
            "floor_label": "日志全文",
            "is_main_post": True,
            "is_thread_author": True,
            "title": title,
            "category": category,
            "forum_name": "日志 · 长评",
            "group_icon": "",
            "author": op_author,
            "author_id": op_uid,
            "author_avatar": op_avatar,
            "author_sign": "",
            "created_at": created_at,
            "reading_time": reading_time,
            "replies": replies_count,
            "score": score,
            "reactions": reactions,
            "related_subjects": related_subjects,
            "raw_html": content_html,
        }

    async def _fetch_via_next_api(
        self, sub_type: str, tid: str, target_pid: str
    ) -> dict[str, Any] | None:
        if sub_type == "group_topic":
            data, _ = await self._fetch_next_api_json(f"groups/-/topics/{tid}")
            if not isinstance(data, dict) or not data.get("title"):
                return None
            replies = data.get("replies") or []
            grp = data.get("group") or {}
            icon_obj = grp.get("icon") or {}
            group_icon = _resolve_bgm_url(icon_obj.get("medium") or icon_obj.get("large") or "")
            category, title = _extract_leading_category(str(data.get("title") or ""))

            target_post = replies[0] if replies else {}
            is_main = True
            floor_lbl = "楼主 · #1"
            if target_pid:
                found = next(
                    (
                        r
                        for r in replies
                        if isinstance(r, dict) and str(r.get("id") or "") == target_pid
                    ),
                    None,
                )
                if found is None:
                    return None
                target_post = found
                idx = replies.index(found) + 1
                is_main = idx == 1 and str(found.get("creatorID") or "") == str(
                    data.get("creatorID") or ""
                )
                floor_lbl = "楼主 · #1" if is_main else f"#{idx}"

            creator = target_post.get("creator") or {}
            creator_id = str(
                creator.get("username")
                or target_post.get("creatorID")
                or data.get("creatorID")
                or ""
            )
            av_obj = creator.get("avatar") or {}
            raw_bb = str(target_post.get("content") or "")
            raw_rep_cnt = data.get("replyCount")
            rep_cnt = (
                int(raw_rep_cnt)
                if isinstance(raw_rep_cnt, int | str) and str(raw_rep_cnt).isdigit()
                else None
            )
            return {
                "tid": tid,
                "pid": str(target_post.get("id") or target_pid),
                "floor_label": floor_lbl,
                "is_main_post": is_main,
                "is_thread_author": str(target_post.get("creatorID") or "")
                == str(data.get("creatorID") or ""),
                "title": title,
                "category": category,
                "forum_name": str(grp.get("title") or "小组讨论"),
                "group_icon": group_icon,
                "author": str(creator.get("nickname") or creator_id or "Bangumi 用户"),
                "author_id": creator_id,
                "author_avatar": _resolve_bgm_url(
                    av_obj.get("medium") or av_obj.get("large") or ""
                ),
                "author_sign": str(creator.get("sign") or ""),
                "created_at": _format_ts_cn(target_post.get("createdAt") or data.get("createdAt")),
                "reading_time": "",
                "replies": rep_cnt,
                "score": None,
                "reactions": [],
                "related_subjects": [],
                "raw_html": convert_bgm_bbcode_to_html(raw_bb),
            }

        if sub_type == "blog" and not target_pid:
            data, _ = await self._fetch_next_api_json(f"blogs/{tid}")
            if not isinstance(data, dict) or not data.get("title"):
                return None
            subj_list, _ = await self._fetch_next_api_json(f"blogs/{tid}/subjects")
            related_subjects: list[RelatedSubject] = []
            if isinstance(subj_list, list):
                for item in subj_list[:6]:
                    if not isinstance(item, dict):
                        continue
                    imgs = item.get("images") or {}
                    related_subjects.append(
                        RelatedSubject(
                            subject_id=str(item.get("id") or ""),
                            title=str(item.get("name") or item.get("nameCN") or ""),
                            subtitle=str(item.get("nameCN") or ""),
                            cover=_resolve_bgm_url(imgs.get("medium") or imgs.get("common") or ""),
                        )
                    )
            user_obj = data.get("user") or {}
            av_obj = user_obj.get("avatar") or {}
            category, title = _extract_leading_category(str(data.get("title") or ""))
            raw_blog_rep = data.get("replies")
            blog_rep_cnt = (
                int(raw_blog_rep)
                if isinstance(raw_blog_rep, int | str) and str(raw_blog_rep).isdigit()
                else None
            )
            return {
                "tid": tid,
                "pid": "",
                "floor_label": "日志全文",
                "is_main_post": True,
                "is_thread_author": True,
                "title": title,
                "category": category,
                "forum_name": "日志 · 长评",
                "group_icon": "",
                "author": str(
                    user_obj.get("nickname") or user_obj.get("username") or "Bangumi 用户"
                ),
                "author_id": str(user_obj.get("username") or user_obj.get("id") or ""),
                "author_avatar": _resolve_bgm_url(
                    av_obj.get("medium") or av_obj.get("large") or ""
                ),
                "author_sign": str(user_obj.get("sign") or ""),
                "created_at": _format_ts_cn(data.get("createdAt")),
                "reading_time": "",
                "replies": blog_rep_cnt,
                "score": None,
                "reactions": [],
                "related_subjects": related_subjects,
                "raw_html": convert_bgm_bbcode_to_html(str(data.get("content") or "")),
            }

        return None

    async def _inline_auxiliary_images(
        self,
        *,
        referer: str,
        cookies: dict[str, str] | None,
        author_avatar: str,
        group_icon: str,
        reactions: list[ReactionItem],
        related_subjects: list[RelatedSubject],
    ) -> tuple[str, str]:
        """并发预拉取头像、小组徽标、贴贴表情及关联作品封面为 Data URI，提升截图清晰度与加载成功率。"""
        url_tasks: dict[str, asyncio.Task[str | None]] = {}

        def _schedule(u: str, max_bytes: int = 512 * 1024) -> None:
            if u and u.startswith("http") and u not in url_tasks:
                url_tasks[u] = asyncio.create_task(
                    _fetch_image_as_data_uri(
                        self.session,
                        u,
                        referer=referer,
                        cookies=cookies,
                        same_site_hosts=BGM_SAME_SITE_HOSTS,
                        max_bytes=max_bytes,
                    )
                )

        _schedule(author_avatar)
        _schedule(group_icon)
        for rx in reactions[:10]:
            _schedule(rx.emoji_url, max_bytes=128 * 1024)
        for rs in related_subjects[:6]:
            _schedule(rs.cover)

        if not url_tasks:
            return "", ""

        resolved_map: dict[str, str] = {}
        results = await asyncio.gather(*url_tasks.values(), return_exceptions=True)
        for orig_u, res in zip(url_tasks.keys(), results, strict=True):
            if isinstance(res, str) and res:
                resolved_map[orig_u] = res

        for rx in reactions:
            if rx.emoji_url.startswith("http"):
                rx.emoji_url = resolved_map.get(rx.emoji_url, "")
        for rs in related_subjects:
            if rs.cover.startswith("http"):
                rs.cover = resolved_map.get(rs.cover, "")

        return (
            resolved_map.get(author_avatar, ""),
            resolved_map.get(group_icon, ""),
        )

    @staticmethod
    def _decode_bmo_needed_srcs(manifest: dict[str, Any], codes: list[str]) -> set[str]:
        """根据 bmo.js 的 versionOrder + compactReverse 规则，按需解析出 Bmoji 所需 PNG 路径。"""
        version_buckets: dict[int, list[tuple[str, str]]] = {}
        item_index: dict[str, str] = {}
        for cat_key, cat in manifest.items():
            if not isinstance(cat, dict) or not isinstance(cat.get("items"), list):
                continue
            cat_code = str(cat.get("id") or cat_key)
            for item in cat["items"]:
                if not isinstance(item, dict) or not item.get("id") or not item.get("src"):
                    continue
                item_id = str(item["id"])
                code_id = (
                    f"{cat_code}{item_id}"
                    if (cat_code and item_id.isdigit() and not item.get("custom"))
                    else item_id
                )
                src = str(item["src"])
                alias = str(item["alias"]) if item.get("alias") else ""
                item_index.setdefault(item_id, src)
                if code_id:
                    item_index.setdefault(code_id, src)
                if alias:
                    item_index.setdefault(alias, src)
                try:
                    ver = max(1, int(item.get("version") or 1))
                except (TypeError, ValueError):
                    ver = 1
                version_buckets.setdefault(ver, []).append((code_id, src))

        compact_reverse: list[str] = []
        seen_primary: set[str] = set()
        for ver in sorted(version_buckets):
            for primary_key, src in version_buckets[ver]:
                if primary_key and primary_key not in seen_primary:
                    seen_primary.add(primary_key)
                    compact_reverse.append(src)

        needed: set[str] = set()
        for raw_code in codes:
            trimmed = raw_code.strip()
            if trimmed.startswith("(") and trimmed.endswith(")"):
                trimmed = trimmed[1:-1]
            if not trimmed:
                continue
            if trimmed.startswith("bmoC"):
                payload = trimmed[4:].lstrip("_:-")
                if not payload:
                    continue
                pad = "=" * ((4 - len(payload) % 4) % 4)
                try:
                    raw_bytes = base64.urlsafe_b64decode(payload + pad)
                except Exception:
                    continue
                pos = 0

                def _read_varuint() -> int | None:
                    nonlocal pos
                    val = 0
                    shift = 0
                    while pos < len(raw_bytes):
                        b = raw_bytes[pos]
                        pos += 1
                        val |= (b & 0x7F) << shift
                        if (b & 0x80) == 0:
                            return val
                        shift += 7
                        if shift > 35:
                            return None
                    return None

                while pos < len(raw_bytes):
                    combined = _read_varuint()
                    if combined is None:
                        break
                    cid = combined >> 7
                    flags = combined & 127
                    if 0 <= cid < len(compact_reverse):
                        needed.add(compact_reverse[cid])
                    for bit in (1, 2, 4, 8, 16, 32):
                        if flags & bit and _read_varuint() is None:
                            pos = len(raw_bytes)
                            break
                    if flags & 64:
                        elen = _read_varuint()
                        if elen is None:
                            break
                        pos += elen
            elif trimmed.lower().startswith("bmo"):
                payload = trimmed[3:].lstrip("_:-")
                parts = [p for p in payload.split("_") if p]
                idx = 0
                while idx < len(parts):
                    matched = False
                    for seg_len in range(min(3, len(parts) - idx), 0, -1):
                        cand = "_".join(parts[idx : idx + seg_len]).split(":", 1)[0]
                        if cand in item_index:
                            needed.add(item_index[cand])
                            idx += seg_len
                            matched = True
                            break
                    if not matched:
                        idx += 1
        return needed

    async def _ensure_bmo_base_assets(self) -> tuple[str | None, dict[str, Any] | None]:
        if self._cached_bmo_js is None:
            try:
                async with self.session.get(
                    BGM_BMO_JS_URL,
                    headers={"User-Agent": DEFAULT_BROWSER_UA, "Referer": BGM_WEB_BASE + "/"},
                    timeout=BGM_REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status == 200:
                        raw = await read_response_bounded(resp)
                        js_text = raw.decode("utf-8", errors="replace")
                        if "Bmoji" in js_text and "</script" not in js_text.lower():
                            self._cached_bmo_js = js_text
            except Exception as e:
                logger.debug(f"拉取 Bangumi Bmoji 运行时脚本失败: {e}")

        if self._cached_bmo_manifest is None:
            try:
                async with self.session.get(
                    BGM_BMO_MANIFEST_URL,
                    headers={"User-Agent": DEFAULT_BROWSER_UA, "Referer": BGM_WEB_BASE + "/"},
                    timeout=BGM_REQUEST_TIMEOUT,
                ) as resp:
                    if resp.status == 200:
                        raw = await read_response_bounded(resp)
                        obj = json.loads(raw.decode("utf-8", errors="replace"))
                        if isinstance(obj, dict):
                            self._cached_bmo_manifest = obj
            except Exception as e:
                logger.debug(f"拉取 Bangumi Bmoji 资源清单失败: {e}")

        return self._cached_bmo_js, self._cached_bmo_manifest

    async def _build_bmo_script_html(self, clean_html: str, *, referer: str) -> tuple[str, str]:
        """当正文含 Bangumi `<span class="bmo" data-code="...">` 时按需打包离线 Bmoji 脚本。"""
        bmo_codes = BMO_SPAN_RE.findall(clean_html or "")
        if not bmo_codes:
            return clean_html, ""

        bmo_js, manifest = await self._ensure_bmo_base_assets()
        if not bmo_js or not manifest:
            fallback_html = BMO_SPAN_FALLBACK_RE.sub(
                '<span class="forum-emote">[bmo表情]</span>', clean_html
            )
            return fallback_html, ""

        needed_srcs = self._decode_bmo_needed_srcs(manifest, bmo_codes)
        missing_srcs = [s for s in sorted(needed_srcs) if s not in self._bmo_png_cache]
        if missing_srcs:
            sem = asyncio.Semaphore(4)

            async def _fetch_part(rel_src: str) -> tuple[str, str | None]:
                full_u = f"{BGM_WEB_BASE}/js/lib/bmo/{rel_src.lstrip('./')}"
                async with sem:
                    uri = await _fetch_image_as_data_uri(
                        self.session,
                        full_u,
                        referer=referer,
                        max_bytes=512 * 1024,
                    )
                    return rel_src, uri

            fetched = await asyncio.gather(*(_fetch_part(s) for s in missing_srcs))
            for rel_src, uri in fetched:
                if uri:
                    self._bmo_png_cache[rel_src] = uri
                    while len(self._bmo_png_cache) > 160:
                        self._bmo_png_cache.popitem(last=False)

        inlined_manifest = copy.deepcopy(manifest)
        for cat in inlined_manifest.values():
            if not isinstance(cat, dict) or not isinstance(cat.get("items"), list):
                continue
            for item in cat["items"]:
                if not isinstance(item, dict):
                    continue
                src = str(item.get("src") or "")
                if src in self._bmo_png_cache:
                    item["src"] = self._bmo_png_cache[src]

        patched_js = bmo_js.replace(
            "DEFAULT_ASSTET_PATH + item.src",
            "(String(item.src).indexOf('data:') === 0 ? item.src : DEFAULT_ASSTET_PATH + item.src)",
        )
        manifest_json = json.dumps(inlined_manifest, ensure_ascii=False).replace("</", "<\\/")
        script_html = (
            f"<script>\nwindow.__BMOJI_ASSETS__ = {manifest_json};\n"
            f"{patched_js}\n"
            "if (window.Bmoji) { window.Bmoji.configure({ width: 42, height: 42 }); "
            "window.Bmoji.renderAll(); }\n</script>"
        )
        return clean_html, script_html

    async def parse_thread(
        self,
        link: ForumLink,
        *,
        embed_images: bool = True,
        prefetch_data_uri: bool = True,
        max_inline_images: int = 15,
        enable_length_limit: bool = False,
        max_content_chars: int = 15000,
        temp_scope: TempScope | None = None,
        rehost_oversize_fn: Callable[[Path, str], Awaitable[str | None]] | None = None,
        max_inline_single_bytes: int | None = None,
        max_inline_total_bytes: int | None = None,
        max_download_single_bytes: int | None = None,
        max_download_total_bytes: int | None = None,
    ) -> ParsedThread:
        sub_type = link.sub_type or "group_topic"
        tid = link.tid
        if sub_type == "subject":
            return await self._parse_subject_entry(
                tid,
                f"{BGM_WEB_BASE}/subject/{tid}",
                embed_images=embed_images,
                prefetch_data_uri=prefetch_data_uri,
                enable_length_limit=enable_length_limit,
                max_content_chars=max_content_chars,
                temp_scope=temp_scope,
                max_inline_single_bytes=max_inline_single_bytes,
                max_download_single_bytes=max_download_single_bytes,
            )

        target_pid = link.pid
        cookies, has_auth = self._build_cookies()
        req_cookies = cookies if has_auth else None

        if sub_type == "blog":
            base_page = f"{BGM_WEB_BASE}/blog/{tid}"
        elif sub_type == "subject_topic":
            base_page = f"{BGM_WEB_BASE}/subject/topic/{tid}"
        else:
            base_page = f"{BGM_WEB_BASE}/group/topic/{tid}"
        canonical_url = f"{base_page}#post_{target_pid}" if target_pid else base_page

        html_text, web_err = await self._fetch_web_html(base_page, req_cookies)
        extracted: dict[str, Any] | None = None

        if html_text is not None:
            try:
                if sub_type == "blog":
                    extracted = self._parse_blog_html(html_text, tid=tid, target_pid=target_pid)
                else:
                    extracted = self._parse_topic_html(
                        html_text, sub_type=sub_type, tid=tid, target_pid=target_pid
                    )
            except ForumParseError as web_parse_err:
                err_s = str(web_parse_err)
                if not has_auth and any(
                    k in err_s for k in ("登录", "权限", "私有", "好友", "小组成员")
                ):
                    raise ForumLoginRequiredError(
                        f"Bangumi 内容需要登录或权限访问（{err_s}），请在插件设置中配置 bangumi.cookie。"
                    ) from web_parse_err
                # 尝试通过 next.bgm.tv 公开接口兜底核实
                extracted = await self._fetch_via_next_api(sub_type, tid, target_pid)
                if extracted is None:
                    raise ForumParseError(
                        f"无法解析 Bangumi 内容 ({sub_type} #{tid})：{err_s}"
                    ) from web_parse_err
        else:
            extracted = await self._fetch_via_next_api(sub_type, tid, target_pid)
            if extracted is None:
                raise ForumParseError(
                    f"无法获取 Bangumi 页面 ({sub_type} #{tid})：{web_err or '网络请求失败'}"
                )

        post_image_urls: list[str] = []
        pre_downloaded_files: dict[int, str] = {}
        uninlined_flags: list[bool] = []
        size_kwargs: dict[str, int] = {}
        if max_inline_single_bytes is not None:
            size_kwargs["max_inline_single_bytes"] = max_inline_single_bytes
        if max_inline_total_bytes is not None:
            size_kwargs["max_inline_total_bytes"] = max_inline_total_bytes
        if max_download_single_bytes is not None:
            size_kwargs["max_download_single_bytes"] = max_download_single_bytes
        if max_download_total_bytes is not None:
            size_kwargs["max_download_total_bytes"] = max_download_total_bytes

        clean_html, is_truncated, char_count, omitted_imgs = await process_post_html(
            extracted["raw_html"],
            base_url=BGM_WEB_BASE + "/",
            referer=canonical_url,
            session=self.session,
            cookies=req_cookies,
            same_site_hosts=BGM_SAME_SITE_HOSTS,
            embed_images=embed_images,
            prefetch_data_uri=prefetch_data_uri,
            max_inline_images=max_inline_images,
            enable_length_limit=enable_length_limit,
            max_content_chars=max_content_chars,
            out_post_image_urls=post_image_urls,
            temp_scope=temp_scope,
            rehost_oversize_fn=rehost_oversize_fn,
            out_downloaded_files=pre_downloaded_files,
            out_has_uninlined_images=uninlined_flags,
            **size_kwargs,
        )

        bmo_script_html = ""
        if BMO_SPAN_RE.search(clean_html):
            if embed_images and prefetch_data_uri:
                clean_html, bmo_script_html = await self._build_bmo_script_html(
                    clean_html, referer=canonical_url
                )
            else:
                clean_html = BMO_SPAN_FALLBACK_RE.sub(
                    '<span class="forum-emote">[bmo表情]</span>', clean_html
                )

        author_avatar = extracted["author_avatar"]
        group_icon = extracted["group_icon"]
        reactions: list[ReactionItem] = extracted["reactions"]
        related_subjects: list[RelatedSubject] = extracted["related_subjects"]

        if embed_images and prefetch_data_uri:
            author_avatar, group_icon = await self._inline_auxiliary_images(
                referer=canonical_url,
                cookies=req_cookies,
                author_avatar=author_avatar,
                group_icon=group_icon,
                reactions=reactions,
                related_subjects=related_subjects,
            )
        else:
            author_avatar = ""
            group_icon = ""
            for rx in reactions:
                rx.emoji_url = ""
            for rs in related_subjects:
                rs.cover = ""

        return ParsedThread(
            forum=ForumType.BANGUMI,
            tid=extracted["tid"],
            pid=extracted["pid"],
            floor_label=extracted["floor_label"],
            is_main_post=extracted["is_main_post"],
            is_thread_author=extracted["is_thread_author"],
            url=canonical_url,
            title=extracted["title"],
            author=extracted["author"],
            author_id=extracted["author_id"],
            author_avatar=author_avatar,
            forum_name=extracted["forum_name"],
            category=extracted["category"],
            created_at=extracted["created_at"],
            replies=extracted["replies"],
            score=extracted["score"],
            content_html=clean_html,
            is_truncated=is_truncated,
            truncated_at_chars=char_count if is_truncated else 0,
            omitted_images_count=omitted_imgs,
            post_image_urls=post_image_urls,
            sub_type=sub_type,
            group_icon=group_icon,
            author_sign=extracted["author_sign"],
            reading_time=extracted["reading_time"],
            reactions=reactions,
            related_subjects=related_subjects,
            pre_downloaded_files=pre_downloaded_files,
            has_uninlined_images=bool(uninlined_flags),
            bmo_script_html=bmo_script_html,
        )
