from __future__ import annotations

import asyncio
import base64
import html
import os
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunparse

import aiohttp
from astrbot.api import logger

from .io_guard import (
    ResponseTooLargeError,
    mime_to_ext,
    sniff_image_mime,
    sniff_known_raster_mime,
    stream_response_to_file,
)
from .temp_manager import TempScope

# HTML 渲染卡片内联图片内存保护预算（单图上限 6MB，整帖原始图片合计上限 12MB；超出部分可流式转存或跳过并保留原图供转发复用）
MAX_CARD_INLINE_SINGLE_BYTES = 6 * 1024 * 1024
MAX_CARD_INLINE_TOTAL_BYTES = 12 * 1024 * 1024
MAX_CARD_INLINE_TOTAL_B64_BYTES = MAX_CARD_INLINE_TOTAL_BYTES

# 无需内联也无防盗链的公开直链图床域名（超限或达总预算时保留原 HTTPS 链直接供远程渲染加载，无需转传图床）
PUBLIC_EXEMPT_CARD_HOSTS = frozenset(
    {
        "p.sda1.dev",
        "telegra.ph",
        "files.catbox.moe",
        "s2.loli.net",
        "i.loli.net",
        "lain.bgm.tv",
        "raw.githubusercontent.com",
    }
)

BMO_CODE_RE = re.compile(r"^\(bmo[A-Za-z0-9_:|=-]{1,200}\)$")

# OneBot11 合并转发原图流式落盘预算（单图上限 10MB，单次合并消息本地图片总预算 50MB）
MAX_FORWARD_SINGLE_IMAGE_BYTES = 10 * 1024 * 1024
MAX_FORWARD_TOTAL_FILE_BYTES = 50 * 1024 * 1024

INLINED_FORUM_IMG_RE = re.compile(
    r'<img\b[^>]*?\bsrc="(data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+)"[^>]*?\bdata-idx="(\d+)"'
    r'|<img\b[^>]*?\bdata-idx="(\d+)"[^>]*?\bsrc="(data:image/[a-zA-Z0-9.+-]+;base64,[A-Za-z0-9+/=]+)"',
    re.IGNORECASE,
)

VOID_ELEMENTS = frozenset(
    {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
)

# 完全丢弃其子树的不安全或噪音标签
DROP_SUBTREE_TAGS = frozenset(
    {
        "script",
        "style",
        "iframe",
        "frame",
        "frameset",
        "object",
        "embed",
        "applet",
        "form",
        "input",
        "button",
        "select",
        "textarea",
        "meta",
        "link",
        "base",
        "noscript",
        "template",
        "svg",
        "math",
        "canvas",
        "audio",
        "video",
    }
)

# 允许输出的最终 HTML 标签集合（其余未知容器标签保留子节点并剥离外壳）
ALLOWED_TAGS = frozenset(
    {
        "div",
        "p",
        "span",
        "br",
        "hr",
        "strong",
        "b",
        "em",
        "i",
        "u",
        "s",
        "strike",
        "del",
        "ins",
        "sub",
        "sup",
        "blockquote",
        "pre",
        "code",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "th",
        "td",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "a",
        "img",
        "details",
        "summary",
    }
)

# Discuz 论坛常见防复制干扰与附件浮层噪音 class
DISCUZ_NOISE_CLASSES = frozenset(
    {
        "jammer",
        "a_pr",
        "a_pt",
        "a_pb",
        "a_mu",
        "tip",
        "tip_4",
        "cronclosethread_getbox",
    }
)

# Stage1st / 浅底论坛常见反白剧透颜色
LIGHT_SPOILER_COLORS = frozenset(
    {
        "white",
        "#fff",
        "#ffffff",
        "#fefefe",
        "#fafafa",
        "#f6f7eb",
        "#f5f6eb",
        "#f1f2e6",
        "#fff8e7",
        "#fff9eb",
        "lemonchiffon",
        "#fffacd",
        "ivory",
        "floralwhite",
        "cornsilk",
        "lightyellow",
        "beige",
        "snow",
        "ghostwhite",
        "aliceblue",
        "mintcream",
        "linen",
        "oldlace",
        "seashell",
        "silver",
        "#c0c0c0",
        "transparent",
    }
)

HIDDEN_STYLE_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?:\.0+)?(?:(?:px|pt|em|rem)\b|%|(?![0-9.a-zA-Z%])))",
    re.IGNORECASE,
)

STYLE_COLOR_RE = re.compile(r"(?:^|;)\s*color\s*:\s*([^;]+)", re.IGNORECASE)
STYLE_BG_COLOR_RE = re.compile(r"(?:^|;)\s*background(?:-color)?\s*:\s*([^;]+)", re.IGNORECASE)
STYLE_TEXT_ALIGN_RE = re.compile(
    r"(?:^|;)\s*text-align\s*:\s*(left|center|right|justify)\b", re.IGNORECASE
)
STYLE_FONT_WEIGHT_RE = re.compile(r"(?:^|;)\s*font-weight\s*:\s*(bold|[6-9]00)\b", re.IGNORECASE)
STYLE_LINE_THROUGH_RE = re.compile(r"(?:^|;)\s*text-decoration[^;]*\bline-through\b", re.IGNORECASE)
STYLE_UNDERLINE_RE = re.compile(r"(?:^|;)\s*text-decoration[^;]*\bunderline\b", re.IGNORECASE)
STYLE_FONT_SIZE_RE = re.compile(
    r"(?:^|;)\s*font-size\s*:\s*(\d+(?:\.\d+)?)\s*(px|pt)\b", re.IGNORECASE
)
SAFE_CSS_COLOR_RE = re.compile(
    r"^(?:#[0-9a-fA-F]{3,6}|[a-zA-Z]{3,20}|rgb\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*\))$"
)


@dataclass
class MiniNode:
    """轻量级 HTML DOM 节点（基于标准库 html.parser 构建，零外部依赖）。"""

    tag: str  # "#text" 表示文本节点，"#root" 表示虚拟根节点
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[MiniNode] = field(default_factory=list)
    text: str = ""
    parent: MiniNode | None = field(default=None, repr=False)

    @property
    def is_text(self) -> bool:
        return self.tag == "#text"

    @property
    def classes(self) -> set[str]:
        cls_str = self.attrs.get("class", "")
        return set(cls_str.split()) if cls_str else set()

    def get_attr(self, name: str, default: str = "") -> str:
        return self.attrs.get(name.lower(), default)

    def inner_text(self, separator: str = "") -> str:
        parts: list[str] = []
        self._collect_text(parts)
        return separator.join(parts)

    def _collect_text(self, out: list[str]) -> None:
        if self.is_text:
            out.append(self.text)
            return
        if self.tag in DROP_SUBTREE_TAGS:
            return
        if self.tag == "br":
            out.append("\n")
            return
        for child in self.children:
            child._collect_text(out)
        if self.tag in {"p", "div", "tr", "li", "blockquote", "h1", "h2", "h3", "h4"}:
            out.append("\n")

    def find_all(
        self,
        *,
        tag: str | set[str] | None = None,
        class_name: str | None = None,
        id_exact: str | None = None,
        id_prefix: str | None = None,
        predicate: Callable[[MiniNode], bool] | None = None,
    ) -> list[MiniNode]:
        results: list[MiniNode] = []
        tag_set = {tag.lower()} if isinstance(tag, str) else tag

        def _walk(node: MiniNode) -> None:
            for child in node.children:
                if child.is_text:
                    continue
                matched = True
                if tag_set is not None and child.tag not in tag_set:
                    matched = False
                if matched and class_name is not None and class_name not in child.classes:
                    matched = False
                if matched and id_exact is not None and child.get_attr("id") != id_exact:
                    matched = False
                if (
                    matched
                    and id_prefix is not None
                    and not child.get_attr("id").startswith(id_prefix)
                ):
                    matched = False
                if matched and predicate is not None and not predicate(child):
                    matched = False
                if matched:
                    results.append(child)
                _walk(child)

        _walk(self)
        return results

    def find_first(
        self,
        *,
        tag: str | set[str] | None = None,
        class_name: str | None = None,
        id_exact: str | None = None,
        id_prefix: str | None = None,
        predicate: Callable[[MiniNode], bool] | None = None,
    ) -> MiniNode | None:
        matches = self.find_all(
            tag=tag,
            class_name=class_name,
            id_exact=id_exact,
            id_prefix=id_prefix,
            predicate=predicate,
        )
        return matches[0] if matches else None

    def to_html(self) -> str:
        if self.is_text:
            return html.escape(self.text, quote=False)
        if self.tag == "#root":
            return "".join(c.to_html() for c in self.children)

        attr_parts: list[str] = []
        for k, v in self.attrs.items():
            escaped_v = html.escape(str(v), quote=True)
            attr_parts.append(f'{k}="{escaped_v}"')
        attr_str = (" " + " ".join(attr_parts)) if attr_parts else ""

        if self.tag in VOID_ELEMENTS:
            return f"<{self.tag}{attr_str} />"

        inner = "".join(c.to_html() for c in self.children)
        return f"<{self.tag}{attr_str}>{inner}</{self.tag}>"


class _MiniTreeBuilder(HTMLParser):
    """宽容型 HTML 解析器，支持真实论坛页面中常见的未闭合标签。"""

    # 同级自动闭合标签规则
    AUTO_CLOSE_ON_SAME = frozenset({"li", "dt", "dd", "p", "tr", "td", "th", "option", "a"})
    TABLE_SCOPE_TAGS = frozenset({"table", "tbody", "thead", "tfoot", "tr", "td", "th"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = MiniNode(tag="#root")
        self._stack: list[MiniNode] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.AUTO_CLOSE_ON_SAME and len(self._stack) > 1:
            if self._stack[-1].tag == t:
                self._stack.pop()

        attr_dict: dict[str, str] = {}
        for k, v in attrs:
            if k:
                attr_dict[k.lower()] = v if v is not None else ""

        parent = self._stack[-1]
        node = MiniNode(tag=t, attrs=attr_dict, parent=parent)
        parent.children.append(node)

        if t not in VOID_ELEMENTS:
            self._stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_dict = {k.lower(): (v if v is not None else "") for k, v in attrs if k}
        parent = self._stack[-1]
        node = MiniNode(tag=t, attrs=attr_dict, parent=parent)
        parent.children.append(node)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in VOID_ELEMENTS:
            return
        is_table_tag = t in self.TABLE_SCOPE_TAGS
        for idx in range(len(self._stack) - 1, 0, -1):
            cur_tag = self._stack[idx].tag
            if cur_tag == t:
                del self._stack[idx:]
                return
            # 遵循 HTML5 表格单元格作用域边界，防止正文 <td> 内孤立闭合标签（如 </div>）越级破坏外层楼层树
            if not is_table_tag and cur_tag in self.TABLE_SCOPE_TAGS:
                return
            if is_table_tag and cur_tag == "table" and t != "table":
                return

    def handle_data(self, data: str) -> None:
        if not data:
            return
        parent = self._stack[-1]
        if parent.children and parent.children[-1].is_text:
            parent.children[-1].text += data
        else:
            parent.children.append(MiniNode(tag="#text", text=data, parent=parent))


def parse_html(raw_html: str) -> MiniNode:
    """将 HTML 字符串解析为 MiniNode 树根节点。"""
    builder = _MiniTreeBuilder()
    builder.feed(raw_html or "")
    builder.close()
    return builder.root


def _strip_css_important(raw_val: str) -> str:
    return re.sub(r"\s*!important\s*$", "", (raw_val or "").strip(), flags=re.IGNORECASE)


def _normalize_color_token(raw_color: str) -> str:
    return re.sub(r"\s+", "", _strip_css_important(raw_color).lower())


def _parse_rgb_components(norm_color: str) -> tuple[int, int, int] | None:
    if not norm_color:
        return None
    if norm_color.startswith("#"):
        hex_part = norm_color[1:]
        if len(hex_part) == 3 and all(c in "0123456789abcdef" for c in hex_part):
            return (
                int(hex_part[0] * 2, 16),
                int(hex_part[1] * 2, 16),
                int(hex_part[2] * 2, 16),
            )
        if len(hex_part) == 6 and all(c in "0123456789abcdef" for c in hex_part):
            return (
                int(hex_part[0:2], 16),
                int(hex_part[2:4], 16),
                int(hex_part[4:6], 16),
            )
        return None
    m_rgb = re.match(r"^rgba?\((\d{1,3}),(\d{1,3}),(\d{1,3})(?:,[0-9.]+)?\)$", norm_color)
    if m_rgb:
        return int(m_rgb.group(1)), int(m_rgb.group(2)), int(m_rgb.group(3))
    return None


def _is_spoiler_color(fg_color: str, bg_color: str = "") -> bool:
    fg = _normalize_color_token(fg_color)
    bg = _normalize_color_token(bg_color)
    if not fg:
        return False
    if bg and fg == bg:
        return True
    if fg in LIGHT_SPOILER_COLORS:
        return True
    if not bg or bg in LIGHT_SPOILER_COLORS:
        rgb = _parse_rgb_components(fg)
        if rgb is not None and rgb[0] >= 235 and rgb[1] >= 235 and rgb[2] >= 220:
            return True
    return False


def _is_safe_http_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.netloc)


# 旧版已下线图床/附件域名自动迁移映射（NGA 178.com -> nga.cn，S1 saraba1st.com -> stage1st.com）
LEGACY_MEDIA_HOST_MAP = {
    "img.nga.178.com": "img.nga.cn",
    "img4.nga.178.com": "img4.nga.cn",
    "img8.nga.178.com": "img8.nga.cn",
    "nga.178.com": "bbs.nga.cn",
    "img.saraba1st.com": "img.stage1st.com",
    "avatar.saraba1st.com": "avatar.stage1st.com",
    "bbs.saraba1st.com": "stage1st.com",
    "www.saraba1st.com": "stage1st.com",
    "saraba1st.com": "stage1st.com",
}

S1_SMILEY_PACK_PREFIX = {
    "face2017": "f",
    "carton2017": "c",
    "animal2017": "a",
    "device2017": "d",
    "goose2017": "g",
    "bundam2017": "b",
}
S1_SMILEY_CODE_RE = re.compile(
    r"/smiley/(face2017|carton2017|animal2017|device2017|goose2017|bundam2017)/([0-9]{1,4})\.(?:png|gif|webp|jpg)",
    re.IGNORECASE,
)


def _infer_s1_smiley_alt(url: str) -> str:
    """从 Stage1st 麻将脸路径提取可读表情代号（如 `f:067`），避免无 alt 时全部退化为 `[表情]`。"""
    m = S1_SMILEY_CODE_RE.search(url or "")
    if not m:
        return ""
    prefix = S1_SMILEY_PACK_PREFIX.get(m.group(1).lower(), "")
    return f"{prefix}:{m.group(2)}" if prefix else ""


def _is_waf_challenge_headers(headers: Mapping[str, str] | None) -> bool:
    """检测响应头是否表明请求被站点 WAF（如阿里云 ESA `denied by http_security_level`）拦截。"""
    if not headers:
        return False
    tengine_err = str(headers.get("X-Tengine-Error") or "").lower()
    return "denied by http_security_level" in tengine_err


def rewrite_legacy_media_url(url: str) -> str:
    """将论坛历史遗留或已停解析的旧 CDN 域名自动重写为当前有效域名。"""
    if not url or not url.startswith(("http://", "https://")):
        return url
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    host = (parsed.hostname or "").lower()
    # Stage1st 已停用 static.stage1st.com / static.saraba1st.com，官方表情路径已迁移至主站 /2b/static/image/...
    if host in {"static.stage1st.com", "static.saraba1st.com"}:
        raw_path = parsed.path or ""
        if raw_path.startswith("/2b/"):
            new_path = raw_path
        elif raw_path.startswith("/"):
            new_path = f"/2b/static{raw_path}"
        else:
            new_path = f"/2b/static/{raw_path}"
        return urlunparse(
            ("https", "stage1st.com", new_path, parsed.params, parsed.query, parsed.fragment)
        )
    new_host = LEGACY_MEDIA_HOST_MAP.get(host)
    if not new_host:
        return url
    netloc = f"{new_host}:{parsed.port}" if parsed.port else new_host
    scheme = "https" if parsed.scheme.lower() == "http" else parsed.scheme
    return urlunparse((scheme, netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))


def _resolve_url(raw_url: str, base_url: str) -> str:
    u = (raw_url or "").strip()
    if not u:
        return ""
    if u.startswith("//"):
        return rewrite_legacy_media_url("https:" + u)
    if u.startswith(("http://", "https://")):
        return rewrite_legacy_media_url(u)
    if u.startswith(("javascript:", "vbscript:", "data:", "file:", "mailto:")):
        return ""
    return rewrite_legacy_media_url(urljoin(base_url, u))


def _is_dynamic_smiley_image(node: MiniNode, resolved_src: str) -> bool:
    if "smile-dynamic" in node.classes:
        return True
    low = resolved_src.lower()
    return any(marker in low for marker in ("/smiles/musume/", "/smiles/blake/", "acniang"))


def _is_probable_svg_badge_url(url: str) -> bool:
    if not url:
        return False
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()
    if path.endswith(".svg"):
        return True
    return host in {"img.shields.io", "badge.fury.io"}


def _is_public_exempt_card_host(host: str) -> bool:
    low = (host or "").lower()
    if not low:
        return False
    return low in PUBLIC_EXEMPT_CARD_HOSTS or low.endswith(".loli.net")


def _build_cookie_header(cookies: dict[str, str] | None) -> str:
    if not cookies:
        return ""
    pairs: list[str] = []
    for k, v in cookies.items():
        ck = str(k).strip()
        cv = str(v).strip()
        if ck and cv and cv.lower() != "deleted":
            pairs.append(f"{ck}={cv}")
    return "; ".join(pairs)


def _is_smiley_image(node: MiniNode, resolved_src: str) -> bool:
    if node.get_attr("smilieid") or node.get_attr("smileid"):
        return True
    if "forum-smiley" in node.classes or "nga-smiley" in node.classes or "smile" in node.classes:
        return True
    low = resolved_src.lower()
    return any(
        marker in low
        for marker in (
            "/image/smiley/",
            "/static/image/smiley/",
            "/ngabbs/post/smile/",
            "/img/smiles/",
            "acniang",
        )
    )


def _extract_discuz_img_candidates(node: MiniNode, base_url: str) -> list[str]:
    """提取 Discuz / NGA <img> 候选真实图片地址列表。

    优先级策略：
    1. 携带查询鉴权参数（如 S1 阿里云 CDN 签名 `?a=...` 或 `mod=attachment&aid=...`）的地址绝对优先，避免裸链触发 403；
    2. 同等鉴权条件下，非 `.thumb.` 原图优先于缩略图，且 `file` 属性优先于无签名的静态属性；
    3. 保留次优候选用于主地址 403/404 时的自动回退重试。
    """
    raw_pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for attr_name in ("file", "zoomfile", "data-original", "data-src", "src"):
        candidate = node.get_attr(attr_name).strip()
        if not candidate:
            continue
        low = candidate.lower()
        if low.endswith(("/none.gif", "/transparent.gif", "common/none.gif", "/loading.gif")):
            continue
        resolved = _resolve_url(candidate, base_url)
        if _is_safe_http_url(resolved) and resolved not in seen:
            seen.add(resolved)
            raw_pairs.append((attr_name, resolved))

    if len(raw_pairs) <= 1:
        return [u for _, u in raw_pairs]

    def _sort_key(item: tuple[str, str]) -> tuple[int, int, int]:
        attr_n, u = item
        parsed = urlparse(u)
        has_query_rank = 0 if parsed.query else 1
        is_thumb_rank = 1 if ".thumb." in (parsed.path or "").lower() else 0
        attr_rank = 0 if attr_n == "file" else (1 if attr_n == "zoomfile" else 2)
        return (has_query_rank, is_thumb_rank, attr_rank)

    raw_pairs.sort(key=_sort_key)
    return [u for _, u in raw_pairs]


def _extract_discuz_img_url(node: MiniNode, base_url: str) -> str:
    """提取 Discuz / NGA <img> 首选真实图片地址（兼容懒加载 none.gif 与 file/zoomfile）。"""
    candidates = _extract_discuz_img_candidates(node, base_url)
    return candidates[0] if candidates else ""


def _sanitize_node_tree(node: MiniNode, base_url: str) -> list[MiniNode]:
    """递归清洗并增强单个节点，返回替代该节点的安全节点列表。"""
    if node.is_text:
        return [MiniNode(tag="#text", text=node.text)]

    tag = node.tag.lower()
    # 将论坛帖常见的内嵌视频 iframe（如 Bilibili 播放器）转换为安全的可见视频提示块
    if tag == "iframe":
        raw_iframe_src = _resolve_url(node.get_attr("src"), base_url)
        if _is_safe_http_url(raw_iframe_src):
            bvid_m = re.search(r"(BV[0-9A-Za-z]{10})", raw_iframe_src)
            aid_m = re.search(r"[?&]aid=(\d+)", raw_iframe_src)
            if bvid_m:
                vid_label = f"https://www.bilibili.com/video/{bvid_m.group(1)}"
            elif aid_m:
                vid_label = f"https://www.bilibili.com/video/av{aid_m.group(1)}"
            else:
                vid_label = raw_iframe_src[:100]
            # 仅对白名单视频源保留可见提示，拒绝任意未知/内网 iframe
            parsed_if = urlparse(raw_iframe_src)
            if (
                (parsed_if.hostname or "")
                .lower()
                .endswith(("bilibili.com", "hdslb.com", "music.163.com", "youtube.com", "youtu.be"))
            ):
                return [
                    MiniNode(
                        tag="div",
                        attrs={"class": "forum-img-placeholder"},
                        children=[MiniNode(tag="#text", text=f"🎬 [内嵌媒体：{vid_label}]")],
                    )
                ]
        return []

    if tag in DROP_SUBTREE_TAGS:
        return []

    node_classes = node.classes
    if node_classes & DISCUZ_NOISE_CLASSES:
        return []

    raw_style = node.get_attr("style")
    if raw_style and HIDDEN_STYLE_RE.search(raw_style):
        return []

    # 处理 Discuz 特殊编辑提示 <i class="pstatus"> 本帖最后由 xxx 编辑 </i>
    if tag == "i" and "pstatus" in node_classes:
        txt = node.inner_text().strip()
        if txt:
            p_node = MiniNode(tag="div", attrs={"class": "forum-edit-note"})
            p_node.children.append(MiniNode(tag="#text", text=txt))
            return [p_node]
        return []

    # 处理 Discuz 引用块 <blockquote><div class="quote">...</div></blockquote>
    # 递归清洗子节点
    clean_children: list[MiniNode] = []
    for child in node.children:
        clean_children.extend(_sanitize_node_tree(child, base_url))

    # 处理图片节点
    if tag == "img":
        candidates = _extract_discuz_img_candidates(node, base_url)
        if not candidates:
            return []
        src = candidates[0]
        if _is_probable_svg_badge_url(src):
            badge_alt = (node.get_attr("alt") or "徽章").strip()[:40]
            return [
                MiniNode(
                    tag="span",
                    attrs={"class": "forum-emote"},
                    children=[MiniNode(tag="#text", text=f"[徽章: {badge_alt}]")],
                )
            ]
        is_smiley = _is_smiley_image(node, src)
        alt = node.get_attr("alt")
        if not alt and is_smiley:
            alt = _infer_s1_smiley_alt(src) or "表情"
        elif not alt:
            alt = "图片"
        if alt.lower() == "attachimg":
            alt = "帖子图片"
        if is_smiley:
            cls_name = (
                "forum-smiley forum-smiley-dynamic"
                if _is_dynamic_smiley_image(node, src)
                else "forum-smiley"
            )
        else:
            cls_name = "forum-img"
        img_attrs = {
            "src": src,
            "alt": alt[:60],
            "class": cls_name,
            "referrerpolicy": "no-referrer",
        }
        if len(candidates) > 1 and not is_smiley:
            img_attrs["data-fallback-src"] = candidates[1]
        return [MiniNode(tag="img", attrs=img_attrs)]

    # 处理 Bangumi Bmoji 组合表情占位节点 <span class="bmo" data-code="(bmo...)">
    if tag == "span" and "bmo" in node_classes:
        bmo_code = node.get_attr("data-code").strip()
        if BMO_CODE_RE.match(bmo_code):
            return [MiniNode(tag="span", attrs={"class": "bmo", "data-code": bmo_code})]

    # 处理超链接
    if tag == "a":
        href = _resolve_url(node.get_attr("href"), base_url)
        if not clean_children:
            return []
        # 如果链接内部只包含单张帖子大图，直接保留图片本身避免多余下划线框
        if (
            len(clean_children) == 1
            and clean_children[0].tag == "img"
            and "forum-img" in clean_children[0].classes
        ):
            return clean_children
        if _is_safe_http_url(href):
            return [
                MiniNode(
                    tag="a",
                    attrs={"href": href, "class": "forum-link"},
                    children=clean_children,
                )
            ]
        return [MiniNode(tag="span", children=clean_children)]

    # 处理 <font> 或带颜色/装饰样式的 <span>（自动识别反白与 Bangumi mask 剧透文字并展开）
    fg_color = _strip_css_important(node.get_attr("color"))
    bg_color = ""
    if raw_style:
        m_fg = STYLE_COLOR_RE.search(raw_style)
        if m_fg and not fg_color:
            fg_color = _strip_css_important(m_fg.group(1))
        m_bg = STYLE_BG_COLOR_RE.search(raw_style)
        if m_bg:
            bg_color = _strip_css_important(m_bg.group(1))

    if tag == "font" or (
        tag == "span" and (fg_color or bg_color or raw_style or "text_mask" in node_classes)
    ):
        if "text_mask" in node_classes or _is_spoiler_color(fg_color, bg_color):
            return [
                MiniNode(
                    tag="span",
                    attrs={"class": "forum-spoiler"},
                    children=clean_children,
                )
            ]
        if raw_style and STYLE_LINE_THROUGH_RE.search(raw_style):
            return [MiniNode(tag="del", attrs={"class": "forum-del"}, children=clean_children)]
        if raw_style and STYLE_UNDERLINE_RE.search(raw_style) and not fg_color:
            return [MiniNode(tag="u", children=clean_children)]

        safe_styles: list[str] = []
        if fg_color and SAFE_CSS_COLOR_RE.match(fg_color.strip()):
            safe_styles.append(f"color:{fg_color.strip()}")
        if raw_style:
            m_fw = STYLE_FONT_WEIGHT_RE.search(raw_style)
            if m_fw:
                safe_styles.append("font-weight:bold")
            m_fs = STYLE_FONT_SIZE_RE.search(raw_style)
            if m_fs:
                raw_val = float(m_fs.group(1))
                unit = m_fs.group(2).lower()
                px_val = int(round(raw_val * 1.333)) if unit == "pt" else int(round(raw_val))
                px_val = max(12, min(26, px_val))
                safe_styles.append(f"font-size:{px_val}px;line-height:1.45")
            if STYLE_UNDERLINE_RE.search(raw_style):
                safe_styles.append("text-decoration:underline")
        attrs: dict[str, str] = {}
        if "forum-spoiler" in node_classes:
            attrs["class"] = "forum-spoiler"
        elif "forum-emote" in node_classes:
            attrs["class"] = "forum-emote"
        elif "forum-mention" in node_classes:
            attrs["class"] = "forum-mention"
        if safe_styles:
            attrs["style"] = ";".join(safe_styles)
        return [MiniNode(tag="span", attrs=attrs, children=clean_children)]

    # 展开 <details> 折叠块以便静态截图完整可见
    if tag == "details":
        return [
            MiniNode(
                tag="details",
                attrs={"open": "open", "class": "forum-collapse"},
                children=clean_children,
            )
        ]

    if tag not in ALLOWED_TAGS:
        # 未知标签剥离外壳，保留清洗后的内部节点
        return clean_children

    # 保留受信任的自定义语义 class 与基本对齐/表格属性
    safe_attrs: dict[str, str] = {}
    preserved_classes = [
        c
        for c in node.attrs.get("class", "").split()
        if c.startswith("forum-") or c in {"quote", "bmo"}
    ]
    if preserved_classes:
        safe_attrs["class"] = " ".join(preserved_classes)

    if tag in {"td", "th"}:
        for tbl_attr in ("colspan", "rowspan"):
            val = node.get_attr(tbl_attr)
            if val.isdigit() and 1 <= int(val) <= 20:
                safe_attrs[tbl_attr] = val
        w_val = node.get_attr("width")
        if re.match(r"^\d{1,3}%?$", w_val):
            safe_attrs["width"] = w_val

    if raw_style and tag in {"div", "p", "td", "th"}:
        m_align = STYLE_TEXT_ALIGN_RE.search(raw_style)
        if m_align:
            safe_attrs["style"] = f"text-align:{m_align.group(1).lower()}"

    return [MiniNode(tag=tag, attrs=safe_attrs, children=clean_children)]


def truncate_dom_tree(root: MiniNode, max_chars: int) -> tuple[bool, int]:
    """在不破坏 HTML 标签闭合的前提下，按可见字符数截断 DOM 树。

    Returns:
        (是否发生了截断, 实际保留的字符数)
    """
    if max_chars <= 0:
        return False, len(root.inner_text())

    state = {"count": 0, "truncated": False}

    def _walk_and_trim(node: MiniNode) -> bool:
        """返回 True 表示当前节点应保留，False 表示整棵子树已被裁掉。"""
        if state["truncated"]:
            return False

        if node.is_text:
            text_len = len(node.text)
            if state["count"] + text_len <= max_chars:
                state["count"] += text_len
                return True
            remain = max(0, max_chars - state["count"])
            node.text = node.text[:remain].rstrip() + "……"
            state["count"] = max_chars
            state["truncated"] = True
            return True

        kept_children: list[MiniNode] = []
        for child in node.children:
            if _walk_and_trim(child):
                kept_children.append(child)
            if state["truncated"]:
                break
        node.children = kept_children
        return bool(kept_children) or node.tag in VOID_ELEMENTS or node.tag == "#root"

    _walk_and_trim(root)
    return state["truncated"], state["count"]


def _format_dl_exc(exc: BaseException) -> str:
    msg = str(exc).strip()
    if isinstance(exc, TimeoutError | asyncio.TimeoutError):
        return f"连接或读取超时 ({msg})" if msg else "连接或读取超时 (TimeoutError)"
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def _is_same_site_host(host: str, same_site_hosts: set[str] | None) -> bool:
    """判断请求域名是否属于站内同源域名或其子域名。"""
    if not host or not same_site_hosts:
        return False
    low = host.lower()
    if low in same_site_hosts:
        return True
    return any(low.endswith(f".{d.lower()}") for d in same_site_hosts if d)


def _is_rejected_non_image_ctype(ctype: str) -> bool:
    """仅拦截明确非图片类型的 Content-Type（兼容 Discuz 裸 `Content-Type: image` 与 `application/octet-stream`）。"""
    if not ctype:
        return False
    low = ctype.lower()
    if low in {"image/svg+xml", "image/heic", "image/heif"}:
        return True
    return low.startswith(("text/", "application/json", "application/xml", "application/xhtml"))


def extract_fallback_url_map(content_html: str) -> dict[int, list[str]]:
    """从清洗后的楼层 HTML 中提取每张配图的备选回退 URL 列表（如 Discuz file <-> zoomfile 备选链）。"""
    if not content_html or "data-fallback-src" not in content_html:
        return {}
    root = parse_html(content_html)
    out: dict[int, list[str]] = {}
    for img_n in root.find_all(tag="img"):
        idx_s = img_n.get_attr("data-idx")
        fb = img_n.get_attr("data-fallback-src").strip()
        if idx_s.isdigit() and fb:
            idx = int(idx_s)
            lst = out.setdefault(idx, [])
            rewritten = rewrite_legacy_media_url(fb)
            if rewritten not in lst:
                lst.append(rewritten)
    return out


async def _fetch_image_as_data_uri(
    session: aiohttp.ClientSession,
    url: str,
    *,
    referer: str,
    cookies: dict[str, str] | None = None,
    same_site_hosts: set[str] | None = None,
    max_bytes: int = MAX_CARD_INLINE_SINGLE_BYTES,
    fallback_urls: list[str] | tuple[str, ...] = (),
    error_out: list[str] | None = None,
) -> str | None:
    """异步下载单张图片并转换为 Base64 Data URI（支持跨境短超时新连接重试、备选 URL 自动回退与 OOM 预算防线）。"""
    base_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": referer,
    }
    candidates = [url, *(u for u in fallback_urls if u and u != url)]
    timeout = aiohttp.ClientTimeout(total=22, connect=4, sock_connect=4, sock_read=12)
    last_reason = ""

    for cand_url in candidates:
        host = (urlparse(cand_url).hostname or "").lower()
        cookie_hdr = (
            _build_cookie_header(cookies) if _is_same_site_host(host, same_site_hosts) else ""
        )
        referer_override = ""
        for attempt in range(3):
            headers = dict(base_headers)
            if referer_override:
                headers["Referer"] = referer_override
            if cookie_hdr:
                headers["Cookie"] = cookie_hdr
            if attempt > 0:
                headers["Connection"] = "close"
            try:
                async with session.get(
                    cand_url,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=True,
                ) as resp:
                    if _is_waf_challenge_headers(resp.headers):
                        last_reason = "站点开启了 WAF 人机验证拦截"
                        break
                    if resp.status != 200:
                        last_reason = f"HTTP {resp.status}"
                        if (
                            resp.status == 403
                            and not referer_override
                            and host.endswith("stage1st.com")
                            and headers.get("Referer") != "https://stage1st.com/"
                        ):
                            referer_override = "https://stage1st.com/"
                            continue
                        if (resp.status >= 500 or resp.status == 429) and attempt + 1 < 3:
                            continue
                        break
                    cl_hdr = resp.headers.get("Content-Length")
                    if cl_hdr and cl_hdr.isdigit() and int(cl_hdr) > max_bytes:
                        last_reason = f"图片体积 ({int(cl_hdr)} bytes) 超过内联预算"
                        break

                    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if _is_rejected_non_image_ctype(ctype):
                        last_reason = f"非预期 Content-Type ({ctype})"
                        break

                    chunks: list[bytes] = []
                    total = 0
                    oversize_stream = False
                    async for chunk in resp.content.iter_chunked(32768):
                        total += len(chunk)
                        if total > max_bytes:
                            chunks.clear()
                            last_reason = f"图片体积超过内联上限 ({max_bytes} bytes)"
                            oversize_stream = True
                            break
                        chunks.append(chunk)
                    if oversize_stream:
                        break

                    raw = b"".join(chunks)
                    chunks.clear()
                    if not raw:
                        last_reason = "响应内容为空"
                        break

                    known_mime = sniff_known_raster_mime(raw[:16])
                    if known_mime is None:
                        if not ctype.startswith("image/") or ctype in {
                            "image/svg+xml",
                            "image/heic",
                            "image/heif",
                        }:
                            last_reason = f"无法识别的图片格式 (ctype={ctype or 'unknown'})"
                            break
                        mime = sniff_image_mime(raw[:16], fallback=ctype or "image/png")
                    else:
                        mime = known_mime
                    if mime == "image/svg+xml":
                        return None

                    b64 = base64.b64encode(raw).decode("ascii")
                    return f"data:{mime};base64,{b64}"
            except aiohttp.ClientConnectorDNSError as dns_err:
                last_reason = _format_dl_exc(dns_err)
                break
            except Exception as e:
                last_reason = _format_dl_exc(e)
                if attempt + 1 < 3:
                    logger.debug(
                        f"内联拉取图片第 {attempt + 1} 次异常，换新连接重试 ({cand_url}): {last_reason}"
                    )
                    continue
    if error_out is not None and last_reason:
        error_out.append(last_reason)
    return None


def _data_uri_raw_byte_len(data_uri: str) -> int:
    """精确计算 Base64 Data URI 对应的原始图片二进制字节数（不含头部与 Base64 编码膨胀）。"""
    sep = ";base64,"
    pos = data_uri.find(sep)
    if pos < 0:
        return len(data_uri)
    b64_len = len(data_uri) - (pos + len(sep))
    if b64_len <= 0:
        return 0
    pad = 2 if data_uri.endswith("==") else (1 if data_uri.endswith("=") else 0)
    return max(0, (b64_len * 3) // 4 - pad)


def _file_to_data_uri_sync(file_path: Path) -> str:
    """将已流式校验落盘的单张小于内联上限的图片同步编码为 Data URI。"""
    raw = file_path.read_bytes()
    ext_fallback = f"image/{file_path.suffix.lstrip('.').lower() or 'jpeg'}"
    if ext_fallback == "image/jpg":
        ext_fallback = "image/jpeg"
    mime = sniff_image_mime(raw[:16], fallback=ext_fallback)
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:{mime};base64,{b64}"


async def process_post_html(
    raw_html: str,
    *,
    base_url: str,
    referer: str,
    session: aiohttp.ClientSession | None = None,
    cookies: dict[str, str] | None = None,
    same_site_hosts: set[str] | None = None,
    embed_images: bool = True,
    prefetch_data_uri: bool = True,
    max_inline_images: int = 15,
    enable_length_limit: bool = False,
    max_content_chars: int = 15000,
    out_post_image_urls: list[str] | None = None,
    temp_scope: TempScope | None = None,
    rehost_oversize_fn: Callable[[Path, str], Awaitable[str | None]] | None = None,
    out_downloaded_files: dict[int, str] | None = None,
    out_has_uninlined_images: list[bool] | None = None,
    local_smiley_resolver: Callable[[str], Awaitable[str | None]] | None = None,
    max_inline_single_bytes: int = MAX_CARD_INLINE_SINGLE_BYTES,
    max_inline_total_bytes: int = MAX_CARD_INLINE_TOTAL_BYTES,
    max_download_single_bytes: int = MAX_FORWARD_SINGLE_IMAGE_BYTES,
    max_download_total_bytes: int = MAX_FORWARD_TOTAL_FILE_BYTES,
) -> tuple[str, bool, int, int]:
    """执行完整的主楼 HTML 清洗、反白展开、长度保护与图片内嵌流水线。

    当传入 `temp_scope` 且开启 `prefetch_data_uri` 时，采用单次流式落盘统一下载正文配图：
    - 处于单图/总预算内的图片直接编码为 Base64 Data URI 内嵌卡片；
    - 超出内联上限但在下载上限内的防盗链图片通过 `rehost_oversize_fn` 转存至图床供远程渲染加载（公共直链图床则直接保留原链接）；
    - 下载好的本地文件路径记入 `out_downloaded_files`，由下游 OneBot11 合并转发直接复用，避免二次拉取。

    Returns:
        (clean_html, is_truncated, char_count, omitted_images_count)
    """
    safety_ceiling = 200 * 1024 * 1024
    eff_inline_single = safety_ceiling if max_inline_single_bytes <= 0 else max_inline_single_bytes
    eff_inline_total = safety_ceiling if max_inline_total_bytes <= 0 else max_inline_total_bytes
    eff_dl_single = safety_ceiling if max_download_single_bytes <= 0 else max_download_single_bytes
    eff_dl_total = safety_ceiling if max_download_total_bytes <= 0 else max_download_total_bytes
    eff_dl_single = max(eff_dl_single, eff_inline_single)
    eff_dl_total = max(eff_dl_total, eff_inline_total)

    parsed_root = parse_html(raw_html)
    sanitized_root = MiniNode(tag="#root")
    for child in parsed_root.children:
        sanitized_root.children.extend(_sanitize_node_tree(child, base_url))

    # 预先提取主楼全量正文图片 URL（不含表情），并标记唯一索引以便合并转发复用内存/磁盘数据
    url_to_idx: dict[str, int] = {}
    ordered_post_urls: list[str] = []
    for img_node in sanitized_root.find_all(tag="img"):
        if "forum-smiley" in img_node.classes:
            continue
        u = img_node.get_attr("src")
        if not u:
            continue
        if u not in url_to_idx:
            url_to_idx[u] = len(ordered_post_urls)
            ordered_post_urls.append(u)
        img_node.attrs["data-idx"] = str(url_to_idx[u])

    if out_post_image_urls is not None:
        out_post_image_urls.clear()
        out_post_image_urls.extend(ordered_post_urls)

    # 1. 可选字数截断保护
    is_truncated = False
    char_count = 0
    if enable_length_limit and max_content_chars > 0:
        is_truncated, char_count = truncate_dom_tree(sanitized_root, max_content_chars)
    else:
        char_count = len(sanitized_root.inner_text())

    # 2. 处理内嵌图片与论坛表情
    all_imgs = sanitized_root.find_all(tag="img")
    post_imgs: list[MiniNode] = []
    smiley_imgs: list[MiniNode] = []
    for img_node in all_imgs:
        if "forum-smiley" in img_node.classes:
            smiley_imgs.append(img_node)
        else:
            post_imgs.append(img_node)

    omitted_images_count = 0
    if not embed_images:
        omitted_images_count = len(post_imgs)
        for img_node in post_imgs:
            alt = img_node.get_attr("alt") or "图片"
            img_node.tag = "div"
            img_node.attrs = {"class": "forum-img-placeholder"}
            img_node.children = [MiniNode(tag="#text", text=f"🖼️ [{alt} · 已关闭图片加载]")]
    else:
        allowed_post_imgs = post_imgs[:max_inline_images] if max_inline_images >= 0 else post_imgs
        overflow_post_imgs = post_imgs[max_inline_images:] if max_inline_images >= 0 else []
        omitted_images_count = len(overflow_post_imgs)

        for idx, img_node in enumerate(overflow_post_imgs):
            img_node.tag = "div"
            img_node.attrs = {"class": "forum-img-placeholder"}
            if idx == 0:
                img_node.children = [
                    MiniNode(
                        tag="#text",
                        text=f"🖼️ [其余 {omitted_images_count} 张图片已省略，请访问原帖查看]",
                    )
                ]
            else:
                # 其余溢出图片合并为首条提示，清空冗余节点
                img_node.tag = "span"
                img_node.attrs = {}
                img_node.children = []

        if session is not None and prefetch_data_uri:
            post_unique_urls: list[str] = []
            post_fallbacks: dict[str, list[str]] = {}
            post_seen: set[str] = set()
            for n in allowed_post_imgs:
                u = n.get_attr("src")
                fb = n.get_attr("data-fallback-src").strip()
                if u:
                    if fb:
                        fb_list = post_fallbacks.setdefault(u, [])
                        if fb not in fb_list:
                            fb_list.append(fb)
                    if u not in post_seen:
                        post_seen.add(u)
                        post_unique_urls.append(u)

            used_inline_bytes = 0
            url_to_data_uri: dict[str, str] = {}
            failed_post_download = False

            # A. 优先独享通道拉取正文配图，不与小表情争抢连接与超时窗口
            if post_unique_urls and temp_scope is not None:
                sem_dl = asyncio.Semaphore(2)
                dl_used_bytes = 0

                async def _dl_post_to_scope(u: str) -> tuple[str, Path | None, int, str]:
                    async with sem_dl:
                        remain_dl = eff_dl_total - dl_used_bytes
                        if remain_dl <= 0:
                            return u, None, 0, "超出单次原图落盘总预算"
                        errs: list[str] = []
                        dest, written = await _stream_single_image_to_scope(
                            session,
                            rewrite_legacy_media_url(u),
                            temp_scope,
                            referer=referer,
                            cookies=cookies,
                            same_site_hosts=same_site_hosts,
                            max_bytes=min(eff_dl_single, remain_dl),
                            fallback_urls=post_fallbacks.get(u, ()),
                            error_out=errs,
                        )
                        return u, dest, written, (errs[-1] if errs else "")

                for b_start in range(0, len(post_unique_urls), 2):
                    if dl_used_bytes >= eff_dl_total:
                        break
                    batch = post_unique_urls[b_start : b_start + 2]
                    dl_results = await asyncio.gather(*(_dl_post_to_scope(u) for u in batch))
                    for u, local_file, written, err_msg in dl_results:
                        host = (urlparse(u).hostname or "").lower()
                        if local_file is None or written <= 0:
                            if not _is_public_exempt_card_host(host):
                                failed_post_download = True
                            logger.warning(
                                f"正文配图下载失败，渲染卡片将保留外链 (url={u}): "
                                f"{err_msg or '空响应或不支持的格式'}"
                            )
                            continue

                        dl_used_bytes += written
                        idx = url_to_idx.get(u)
                        if out_downloaded_files is not None and idx is not None:
                            out_downloaded_files[idx] = str(local_file)

                        if (
                            written <= eff_inline_single
                            and (used_inline_bytes + written) <= eff_inline_total
                        ):
                            try:
                                uri = await asyncio.to_thread(_file_to_data_uri_sync, local_file)
                                url_to_data_uri[u] = uri
                                used_inline_bytes += written
                                continue
                            except Exception as enc_err:
                                logger.debug(f"本地图片转 Data URI 失败 ({u}): {enc_err}")

                        if rehost_oversize_fn is not None and not _is_public_exempt_card_host(host):
                            ext = local_file.suffix or ".jpg"
                            tag_idx = (idx + 1) if idx is not None else 1
                            try:
                                hosted = await rehost_oversize_fn(
                                    local_file, f"card_{tag_idx}{ext}"
                                )
                                if hosted:
                                    url_to_data_uri[u] = hosted
                            except Exception as rh_err:
                                logger.warning(f"超限大图转存图床异常 ({u}): {rh_err}")
            elif post_unique_urls:
                sem_in = asyncio.Semaphore(2)

                async def _inline_worker(u: str) -> tuple[str, str | None, str]:
                    async with sem_in:
                        remain = eff_inline_total - used_inline_bytes
                        if remain <= 0:
                            return u, None, "超出内联总预算"
                        errs: list[str] = []
                        uri = await _fetch_image_as_data_uri(
                            session,
                            u,
                            referer=referer,
                            cookies=cookies,
                            same_site_hosts=same_site_hosts,
                            max_bytes=min(eff_inline_single, remain),
                            fallback_urls=post_fallbacks.get(u, ()),
                            error_out=errs,
                        )
                        return u, uri, (errs[-1] if errs else "")

                for b_start in range(0, len(post_unique_urls), 2):
                    if used_inline_bytes >= eff_inline_total:
                        break
                    batch = post_unique_urls[b_start : b_start + 2]
                    fetched = await asyncio.gather(*(_inline_worker(u) for u in batch))
                    for u, uri, err_msg in fetched:
                        if uri is not None:
                            raw_sz = _data_uri_raw_byte_len(uri)
                            if (
                                raw_sz <= eff_inline_single
                                and (used_inline_bytes + raw_sz) <= eff_inline_total
                            ):
                                url_to_data_uri[u] = uri
                                used_inline_bytes += raw_sz
                        else:
                            host = (urlparse(u).hostname or "").lower()
                            if not _is_public_exempt_card_host(host):
                                failed_post_download = True
                            if err_msg:
                                logger.warning(f"内联下载配图失败 (url={u}): {err_msg}")

            # B. 其次拉取小表情与动态贴纸（上限 60 个，单张不超过 2MB，兼容 Bangumi 动态大表情）
            smiley_unique: list[str] = []
            smiley_seen: set[str] = set()
            for n in smiley_imgs[:60]:
                u = n.get_attr("src")
                if u and u not in smiley_seen:
                    smiley_seen.add(u)
                    smiley_unique.append(u)

            if smiley_unique:
                sem_sm = asyncio.Semaphore(4)
                waf_gated_smiley_hosts: set[str] = set()

                async def _smiley_worker(u: str) -> tuple[str, str | None]:
                    if local_smiley_resolver is not None:
                        local_uri = await local_smiley_resolver(u)
                        if local_uri:
                            return u, local_uri
                    sm_host = (urlparse(u).hostname or "").lower()
                    if sm_host and sm_host in waf_gated_smiley_hosts:
                        return u, None
                    async with sem_sm:
                        if sm_host and sm_host in waf_gated_smiley_hosts:
                            return u, None
                        sm_errs: list[str] = []
                        uri = await _fetch_image_as_data_uri(
                            session,
                            u,
                            referer=referer,
                            cookies=cookies,
                            same_site_hosts=same_site_hosts,
                            max_bytes=2 * 1024 * 1024,
                            error_out=sm_errs,
                        )
                        if uri is None and sm_host and any("WAF" in err for err in sm_errs):
                            waf_gated_smiley_hosts.add(sm_host)
                        return u, uri

                for b_start in range(0, len(smiley_unique), 4):
                    batch = smiley_unique[b_start : b_start + 4]
                    fetched_sm = await asyncio.gather(*(_smiley_worker(u) for u in batch))
                    for u, uri in fetched_sm:
                        if uri is not None:
                            url_to_data_uri[u] = uri

            has_uninlined = failed_post_download
            for n in allowed_post_imgs:
                orig_u = n.get_attr("src")
                if orig_u in url_to_data_uri:
                    n.attrs["src"] = url_to_data_uri[orig_u]
                    n.attrs.pop("referrerpolicy", None)
                else:
                    h = (urlparse(orig_u).hostname or "").lower()
                    if not _is_public_exempt_card_host(h):
                        has_uninlined = True

            for n in smiley_imgs:
                orig_u = n.get_attr("src")
                if orig_u in url_to_data_uri:
                    n.attrs["src"] = url_to_data_uri[orig_u]
                    n.attrs.pop("referrerpolicy", None)
                else:
                    alt = n.get_attr("alt") or "表情"
                    n.tag = "span"
                    n.attrs = {"class": "forum-emote"}
                    n.children = [MiniNode(tag="#text", text=f"[{alt}]")]

            if has_uninlined and out_has_uninlined_images is not None:
                out_has_uninlined_images.append(True)

    return sanitized_root.to_html(), is_truncated, char_count, omitted_images_count


def _decode_data_uri_to_file_sync(data_uri: str, dest: Path) -> int:
    """将单个 data:image/...;base64,... 解码原子落盘，释放内存字符串引用。"""
    _, b64_part = data_uri.split(";base64,", 1)
    raw = base64.b64decode(b64_part)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, dest)
        return len(raw)
    except BaseException:
        tmp.unlink(missing_ok=True)
        dest.unlink(missing_ok=True)
        raise


async def _stream_single_image_to_scope(
    session: aiohttp.ClientSession,
    url: str,
    scope: TempScope,
    *,
    referer: str,
    cookies: dict[str, str] | None,
    same_site_hosts: set[str] | None,
    max_bytes: int,
    fallback_urls: list[str] | tuple[str, ...] = (),
    error_out: list[str] | None = None,
) -> tuple[Path | None, int]:
    """将单张论坛原图按 64KB 分块直接流式写入请求私有临时目录（峰值内存仅 64KB，支持跨境重试与备选 URL 回退）。"""
    base_headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": referer,
    }
    candidates = [url, *(u for u in fallback_urls if u and u != url)]
    timeout = aiohttp.ClientTimeout(total=25, connect=4, sock_connect=4, sock_read=12)
    last_reason = ""

    for cand_url in candidates:
        host = (urlparse(cand_url).hostname or "").lower()
        cookie_hdr = (
            _build_cookie_header(cookies) if _is_same_site_host(host, same_site_hosts) else ""
        )
        referer_override = ""
        for attempt in range(3):
            headers = dict(base_headers)
            if referer_override:
                headers["Referer"] = referer_override
            if cookie_hdr:
                headers["Cookie"] = cookie_hdr
            if attempt > 0:
                headers["Connection"] = "close"
            dest: Path | None = None
            try:
                async with session.get(
                    cand_url,
                    headers=headers,
                    timeout=timeout,
                    allow_redirects=True,
                ) as resp:
                    if _is_waf_challenge_headers(resp.headers):
                        last_reason = "站点开启了 WAF 人机验证拦截"
                        break
                    if resp.status != 200:
                        last_reason = f"HTTP {resp.status}"
                        if (
                            resp.status == 403
                            and not referer_override
                            and host.endswith("stage1st.com")
                            and headers.get("Referer") != "https://stage1st.com/"
                        ):
                            referer_override = "https://stage1st.com/"
                            continue
                        if (resp.status >= 500 or resp.status == 429) and attempt + 1 < 3:
                            continue
                        break
                    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if _is_rejected_non_image_ctype(ctype):
                        last_reason = f"非预期 Content-Type ({ctype})"
                        break

                    ext = mime_to_ext(ctype)
                    dest = scope.alloc_file(prefix="post_img", ext=ext)
                    written, detected_mime = await stream_response_to_file(
                        resp, dest, max_bytes=max_bytes
                    )
                    head_bytes = await asyncio.to_thread(lambda p=dest: p.read_bytes()[:16])
                    known_mime = sniff_known_raster_mime(head_bytes)
                    if known_mime is None and (
                        not ctype.startswith("image/")
                        or ctype in {"image/svg+xml", "image/heic", "image/heif"}
                    ):
                        await asyncio.to_thread(dest.unlink, True)
                        last_reason = f"无法识别的图片文件头 (ctype={ctype or 'unknown'})"
                        break
                    final_mime = known_mime or detected_mime
                    if final_mime == "image/svg+xml":
                        await asyncio.to_thread(dest.unlink, True)
                        last_reason = "跳过 SVG 矢量文件"
                        return None, 0
                    actual_ext = mime_to_ext(final_mime)
                    if actual_ext and actual_ext != ext:
                        renamed = scope.alloc_file(prefix="post_img", ext=actual_ext)
                        await asyncio.to_thread(os.replace, dest, renamed)
                        dest = renamed
                    return dest, written
            except (ResponseTooLargeError, ValueError) as ve:
                if dest is not None:
                    await asyncio.to_thread(dest.unlink, True)
                last_reason = str(ve) or "图片超出体积上限"
                break
            except aiohttp.ClientConnectorDNSError as dns_err:
                if dest is not None:
                    await asyncio.to_thread(dest.unlink, True)
                last_reason = _format_dl_exc(dns_err)
                break
            except Exception as e:
                if dest is not None:
                    await asyncio.to_thread(dest.unlink, True)
                last_reason = _format_dl_exc(e)
                if attempt + 1 < 3:
                    logger.debug(
                        f"流式下载论坛图片第 {attempt + 1} 次异常，换新连接重试 ({cand_url}): {last_reason}"
                    )
                    continue

    if error_out is not None and last_reason:
        error_out.append(last_reason)
    return None, 0


async def prepare_post_images_for_forward(
    content_html: str,
    post_image_urls: list[str],
    scope: TempScope,
    *,
    max_images: int = 20,
    session: aiohttp.ClientSession | None = None,
    referer: str = "",
    cookies: dict[str, str] | None = None,
    same_site_hosts: set[str] | None = None,
    max_single_bytes: int = MAX_FORWARD_SINGLE_IMAGE_BYTES,
    max_total_bytes: int = MAX_FORWARD_TOTAL_FILE_BYTES,
    pre_downloaded_files: dict[int, str] | None = None,
) -> tuple[list[str], int]:
    """准备用于 OneBot11 合并转发的帖子原图本地文件列表（流式落盘防 OOM，发送后由 TempScope 立即清空）。

    注意：AstrBot 底层 Node.to_dict() 对 Image.fromURL 仍会在无 Cookie/Referer 且无异常捕获的情况下发起下载，
    一旦单张外链失效或超限会导致整条合并转发发送失败。因此此处仅返回已校验落盘成功的本地文件路径列表，
    并统计未附带（超限或源站失效）的图片数量供上层展示纯文本提示，确保合并转发 100% 稳定发出。

    Returns:
        (local_file_paths, skipped_images_count)
    """
    if not post_image_urls:
        return [], 0
    if max_images <= 0:
        return [], len(post_image_urls)

    target_urls = post_image_urls[:max_images]
    overflow_by_count = max(0, len(post_image_urls) - len(target_urls))
    idx_to_file: dict[int, Path] = {}
    used_file_bytes = 0

    # 0. 优先复用渲染卡片阶段已流式落盘且尚在本请求 TempScope 中的本地原图文件，避免二次下载
    if pre_downloaded_files:
        for idx in range(len(target_urls)):
            raw_path = pre_downloaded_files.get(idx)
            if not raw_path:
                continue
            p = Path(raw_path)
            try:
                st = await asyncio.to_thread(p.stat)
            except OSError:
                continue
            if (
                st.st_size > 0
                and st.st_size <= max_single_bytes
                and (used_file_bytes + st.st_size) <= max_total_bytes
            ):
                idx_to_file[idx] = p
                used_file_bytes += st.st_size

    # 1. 逐个扫描已内嵌 Data URI 并逐张解码落盘（不重新构建 DOM，也不把多张图同时堆在字典内存里）
    if content_html and "data:image/" in content_html:
        for m in INLINED_FORUM_IMG_RE.finditer(content_html):
            uri = m.group(1) or m.group(4) or ""
            idx_s = m.group(2) or m.group(3) or ""
            if not uri or not idx_s.isdigit():
                continue
            idx = int(idx_s)
            if idx >= len(target_urls) or idx in idx_to_file:
                continue
            est_raw_len = _data_uri_raw_byte_len(uri)
            if est_raw_len > max_single_bytes or (used_file_bytes + est_raw_len) > max_total_bytes:
                continue
            mime_part = uri.split(";", 1)[0].removeprefix("data:")
            dest = scope.alloc_file(prefix=f"post_{idx}", ext=mime_to_ext(mime_part))
            try:
                written = await asyncio.to_thread(_decode_data_uri_to_file_sync, uri, dest)
                idx_to_file[idx] = dest
                used_file_bytes += written
            except Exception:
                continue

    # 2. 对未内嵌的图片按低并发（2 路）64KB 分块直接流式落盘
    if session is not None and used_file_bytes < max_total_bytes:
        sem = asyncio.Semaphore(2)
        fallback_map = extract_fallback_url_map(content_html)
        missing = [i for i in range(len(target_urls)) if i not in idx_to_file]

        for batch_start in range(0, len(missing), 2):
            if used_file_bytes >= max_total_bytes:
                break
            batch = missing[batch_start : batch_start + 2]

            async def _dl_one(idx: int) -> tuple[int, Path | None, int]:
                async with sem:
                    remain_budget = max_total_bytes - used_file_bytes
                    if remain_budget <= 0:
                        return idx, None, 0
                    eff_cap = min(max_single_bytes, remain_budget)
                    p, sz = await _stream_single_image_to_scope(
                        session,
                        rewrite_legacy_media_url(target_urls[idx]),
                        scope,
                        referer=referer,
                        cookies=cookies,
                        same_site_hosts=same_site_hosts,
                        max_bytes=eff_cap,
                        fallback_urls=fallback_map.get(idx, ()),
                    )
                    return idx, p, sz

            batch_res = await asyncio.gather(*(_dl_one(i) for i in batch))
            for idx, p, sz in batch_res:
                if p is not None and sz > 0:
                    if (used_file_bytes + sz) <= max_total_bytes:
                        idx_to_file[idx] = p
                        used_file_bytes += sz
                    else:
                        await asyncio.to_thread(p.unlink, True)

    local_files: list[str] = []
    skipped_in_target = 0
    for idx in range(len(target_urls)):
        if idx in idx_to_file:
            local_files.append(str(idx_to_file[idx]))
        else:
            skipped_in_target += 1

    return local_files, (overflow_by_count + skipped_in_target)


def _count_non_smiley_imgs(node: MiniNode) -> int:
    if node.is_text:
        return 0
    if node.tag == "img":
        return 0 if "forum-smiley" in node.classes else 1
    return sum(1 for im in node.find_all(tag="img") if "forum-smiley" not in im.classes)


def _split_large_container(node: MiniNode, max_chars: int, max_imgs: int) -> list[MiniNode]:
    """将超长容器节点在 <br> 或子块边界安全拆分为多个小块，防止单张渲染卡片突破高度限制。"""
    if node.is_text or node.tag in VOID_ELEMENTS:
        return [node]
    non_splittable = {"blockquote", "pre", "table", "ul", "ol", "details"}
    if node.tag in non_splittable or (
        node.classes & {"quote", "forum-quote", "forum-collapse", "forum-code", "forum-attachments"}
    ):
        return [node]

    n_chars = len(node.inner_text())
    n_imgs = _count_non_smiley_imgs(node)
    if n_chars <= max_chars and n_imgs <= max_imgs:
        return [node]

    block_tags = {
        "div",
        "p",
        "blockquote",
        "pre",
        "table",
        "ul",
        "ol",
        "details",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
    }
    chunks: list[MiniNode] = []
    inline_buf: list[MiniNode] = []
    buf_chars = 0

    def _flush_buf() -> None:
        nonlocal inline_buf, buf_chars
        while inline_buf and inline_buf[-1].tag == "br":
            inline_buf.pop()
        while inline_buf and inline_buf[0].tag == "br":
            inline_buf.pop(0)
        if inline_buf:
            wrap_tag = node.tag if node.tag in {"div", "p"} else "div"
            chunks.append(MiniNode(tag=wrap_tag, attrs=dict(node.attrs), children=inline_buf))
        inline_buf = []
        buf_chars = 0

    for ch in node.children:
        is_block = not ch.is_text and (
            ch.tag in block_tags or (ch.tag == "img" and "forum-smiley" not in ch.classes)
        )
        if is_block:
            _flush_buf()
            chunks.extend(_split_large_container(ch, max_chars, max_imgs))
        else:
            ch_chars = len(ch.text) if ch.is_text else len(ch.inner_text())
            inline_buf.append(ch)
            buf_chars += ch_chars
            if ch.tag == "br" and buf_chars >= max_chars // 2:
                _flush_buf()
    _flush_buf()
    return chunks or [node]


def split_html_into_card_pages(
    content_html: str,
    *,
    max_chars_per_page: int = 3800,
    max_imgs_per_page: int = 4,
    max_pages: int = 10,
) -> list[str]:
    """将超长正文 HTML 智能切分为多页独立卡片 HTML，避免单张长图超出 T2I 尺寸或 QQ 上传上限。"""
    if not content_html:
        return [""]
    root = parse_html(content_html)
    total_chars = len(root.inner_text())
    total_imgs = _count_non_smiley_imgs(root)
    if total_chars <= int(max_chars_per_page * 1.2) and total_imgs <= (max_imgs_per_page + 1):
        return [content_html]

    top_nodes = list(root.children)
    while (
        len(top_nodes) == 1
        and not top_nodes[0].is_text
        and top_nodes[0].tag in {"div", "p"}
        and not (top_nodes[0].classes & {"quote", "forum-quote", "forum-collapse", "forum-code"})
        and len(top_nodes[0].children) > 1
    ):
        top_nodes = list(top_nodes[0].children)

    units: list[MiniNode] = []
    for n in top_nodes:
        units.extend(_split_large_container(n, max_chars_per_page, max_imgs_per_page))

    if not units:
        return [content_html]

    max_weight = max_chars_per_page + (max_imgs_per_page * 450)
    pages: list[list[MiniNode]] = []
    cur_nodes: list[MiniNode] = []
    cur_chars = 0
    cur_imgs = 0
    cur_weight = 0

    for u in units:
        u_chars = len(u.text) if u.is_text else len(u.inner_text())
        u_imgs = _count_non_smiley_imgs(u)
        u_weight = u_chars + u_imgs * 750

        should_break = (
            bool(cur_nodes)
            and len(pages) + 1 < max_pages
            and (
                (cur_chars > 0 and (cur_chars + u_chars) > max_chars_per_page)
                or (cur_imgs >= 1 and u_imgs >= 1 and (cur_imgs + u_imgs) > max_imgs_per_page)
                or (cur_weight >= 1200 and (cur_weight + u_weight) > max_weight)
            )
        )
        if should_break:
            pages.append(cur_nodes)
            cur_nodes = [u]
            cur_chars = u_chars
            cur_imgs = u_imgs
            cur_weight = u_weight
        else:
            cur_nodes.append(u)
            cur_chars += u_chars
            cur_imgs += u_imgs
            cur_weight += u_weight

    if cur_nodes:
        pages.append(cur_nodes)

    result_htmls = ["".join(n.to_html() for n in p).strip() for p in pages]
    result_htmls = [h for h in result_htmls if h]
    return result_htmls or [content_html]
