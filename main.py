from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import os
import re
from pathlib import Path
from typing import Any

import aiohttp
import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools

if __package__:
    from .core.html_sanitizer import prepare_post_images_for_forward, split_html_into_card_pages
    from .core.io_guard import BoundedTaskLimiter
    from .core.models import (
        ForumLink,
        ForumLoginRequiredError,
        ForumParseError,
        ForumType,
        ParsedThread,
        RenderResult,
    )
    from .core.parsers import BangumiParser, NgaParser, Stage1stParser
    from .core.renderer import ForumCardRenderer
    from .core.telegraph_publisher import DEFAULT_SDA1_UPLOAD_URL, TelegraphPublisher
    from .core.temp_manager import BoundedTTLCache, TempFileManager, TempScope
    from .core.url_extractor import (
        CooldownTracker,
        extract_forum_links_from_event,
        parse_forum_url,
    )
else:
    from core.html_sanitizer import prepare_post_images_for_forward, split_html_into_card_pages
    from core.io_guard import BoundedTaskLimiter
    from core.models import (
        ForumLink,
        ForumLoginRequiredError,
        ForumParseError,
        ForumType,
        ParsedThread,
        RenderResult,
    )
    from core.parsers import BangumiParser, NgaParser, Stage1stParser
    from core.renderer import ForumCardRenderer
    from core.telegraph_publisher import DEFAULT_SDA1_UPLOAD_URL, TelegraphPublisher
    from core.temp_manager import BoundedTTLCache, TempFileManager, TempScope
    from core.url_extractor import (
        CooldownTracker,
        extract_forum_links_from_event,
        parse_forum_url,
    )

MANUAL_CMD_NAMES = ("forum_parse", "解析帖子", "帖子解析")
EXTRA_TEMP_SCOPES_KEY = "_forum_parser_temp_scopes"
GC_INTERVAL_SECONDS = 60.0
_MISSING = object()


def _cfg_int(cfg: dict[str, Any], key: str, default: int) -> int:
    val = cfg.get(key)
    if val is None or val == "" or isinstance(val, bool):
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _is_manual_cmd_text(message_str: str) -> bool:
    """判断消息文本是否为插件自身的手动解析指令（兼容 Telegram @BotName 后缀），避免与自动监听重复触发。"""
    stripped = (message_str or "").strip().lstrip("/!！.。")
    if not stripped:
        return False
    first_token = stripped.split(maxsplit=1)[0].lower()
    cmd_head = first_token.split("@", 1)[0]
    return cmd_head in MANUAL_CMD_NAMES


def _estimate_parsed_thread_bytes(t: ParsedThread) -> int:
    aux_img_bytes = sum(len(rx.emoji_url) for rx in t.reactions) + sum(
        len(rs.cover) for rs in t.related_subjects
    )
    subj_bytes = 0
    if t.subject_meta is not None:
        subj_bytes = (
            len(t.subject_meta.cover)
            + len(t.subject_meta.summary)
            + sum(len(ch.avatar) for ch in t.subject_meta.characters)
        )
    return (
        len(t.content_html)
        + len(t.bmo_script_html)
        + len(t.author_avatar)
        + len(t.group_icon)
        + aux_img_bytes
        + subj_bytes
        + len(t.title)
        + 512
    )


def _get_event_platform(event: Any) -> str:
    """安全提取消息事件所属平台适配器标识（小写）。"""
    get_pf = getattr(event, "get_platform_name", None)
    if callable(get_pf):
        try:
            return str(get_pf() or "").strip().lower()
        except Exception:
            return ""
    return ""


def _read_json_file(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _write_or_prune_json_file(path: Path, key: str, value: Any) -> None:
    """原子更新本地兜底状态文件；若字典为空则直接移除文件不留残余。"""
    data = _read_json_file(path)
    if value is None or value == "" or value == {}:
        data.pop(key, None)
    else:
        data[key] = value

    if not data:
        path.unlink(missing_ok=True)
        return

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(".json.tmp")
    try:
        tmp_path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


class ForumAutoLinkFilter(filter.CustomFilter):
    """快速预筛包含 Stage1st、NGA 或 OneBot 端 Bangumi 链接的消息，避免无关闲聊唤醒消息管线。"""

    def filter(self, event: AstrMessageEvent, cfg: AstrBotConfig) -> bool:
        try:
            self_id = str(event.get_self_id() or "")
            sender_id = str(event.get_sender_id() or "")
            if self_id and sender_id and self_id == sender_id:
                return False

            if _is_manual_cmd_text(event.message_str or ""):
                return False

            platform_name = _get_event_platform(event)
            # Bangumi 解析严格限定仅在 QQ OneBot (aiocqhttp) 平台生效，Telegram 等其他平台不触发
            enable_bgm = platform_name == "aiocqhttp"
            enable_bgm_subject = True
            if enable_bgm and isinstance(cfg, dict) and isinstance(cfg.get("bangumi"), dict):
                enable_bgm = bool(cfg["bangumi"].get("enabled", True))
                enable_bgm_subject = bool(cfg["bangumi"].get("parse_subject", True))

            links = extract_forum_links_from_event(
                event,
                allow_alias_domains=True,
                parse_share_cards=True,
                enable_s1=True,
                enable_nga=True,
                enable_bangumi=enable_bgm,
                enable_bangumi_subject=enable_bgm_subject,
            )
            return len(links) > 0
        except Exception:
            return False


class ForumParserPlugin(Star):
    """自动解析聊天中的 Stage1st 与 NGA 论坛帖子主楼并渲染为图片发送。"""

    def __init__(self, context: Context, config: AstrBotConfig | None = None) -> None:
        super().__init__(context)
        self.config: dict[str, Any] = config if config is not None else {}
        self._data_dir: Path = self._resolve_plugin_data_dir()
        self._temp_dir: Path = self._data_dir / "temp_render"
        self._state_file: Path = self._data_dir / "auth_state.json"

        # 统一管控临时文件（支持按请求分配独立磁盘落盘目录防止大图占满内存，并在发送后立即整目录清理）
        self._temp_mgr = TempFileManager(
            self._temp_dir,
            legacy_dirs=[self._data_dir / "render_cache"],
            ttl_seconds=180.0,
            max_dir_files=60,
            max_dir_bytes=160 * 1024 * 1024,
        )
        # 严格受限的纯文本轻量缓存（单条上限 128KB、总上限 1MB，含 Base64 图片的重型对象绝不驻留内存）
        self._parse_cache: BoundedTTLCache[tuple[Any, ...], ParsedThread] = BoundedTTLCache(
            max_entries=8,
            ttl_seconds=60.0,
            size_estimator=_estimate_parsed_thread_bytes,
            max_item_bytes=128 * 1024,
            max_total_bytes=1024 * 1024,
        )
        self._cooldown = CooldownTracker()

        parse_opts = self._get_sub_cfg("parse_options")
        max_conc = _cfg_int(parse_opts, "max_concurrent_tasks", 2)
        self._task_limiter = BoundedTaskLimiter(max_concurrent=max_conc, max_waiting=6)

        self._http_session: aiohttp.ClientSession | None = None
        self._s1_parser: Stage1stParser | None = None
        self._nga_parser: NgaParser | None = None
        self._bgm_parser: BangumiParser | None = None
        self._renderer: ForumCardRenderer | None = None
        self._telegraph_publisher: TelegraphPublisher | None = None
        self._gc_task: asyncio.Task[None] | None = None

    def _resolve_plugin_data_dir(self) -> Path:
        """按照 AstrBot 规范获取位于 data/plugin_data 下的持久化目录。"""
        try:
            d = StarTools.get_data_dir("astrbot_plugin_forum_parser")
            p = Path(d)
            p.mkdir(parents=True, exist_ok=True)
            return p
        except Exception:
            fallback = Path("data") / "plugin_data" / "astrbot_plugin_forum_parser"
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback

    async def _kv_get(self, key: str, default: Any = None) -> Any:
        if hasattr(self, "get_kv_data"):
            try:
                val = await self.get_kv_data(key, _MISSING)
                if val is not _MISSING and val is not None:
                    return val
            except Exception:
                pass
        data = await asyncio.to_thread(_read_json_file, self._state_file)
        return data.get(key, default)

    async def _kv_set(self, key: str, value: Any) -> None:
        if hasattr(self, "put_kv_data"):
            try:
                if (value is None or value == "" or value == {}) and hasattr(
                    self, "delete_kv_data"
                ):
                    await self.delete_kv_data(key)
                else:
                    await self.put_kv_data(key, value)
                return
            except Exception:
                pass
        try:
            await asyncio.to_thread(_write_or_prune_json_file, self._state_file, key, value)
        except Exception as e:
            logger.warning(f"保存论坛登录状态失败: {e}")

    def _ensure_services(self) -> None:
        parse_opts = self._get_sub_cfg("parse_options")
        onebot_opts = self._get_sub_cfg("onebot_options")
        tg_opts = self._get_sub_cfg("telegram_options")
        self._task_limiter.update_limits(
            max_concurrent=_cfg_int(parse_opts, "max_concurrent_tasks", 2),
            max_waiting=6,
        )
        fwd_total_mb = max(5, _cfg_int(onebot_opts, "forward_max_total_images_mb", 50))
        tg_total_mb = max(5, _cfg_int(tg_opts, "upload_max_total_images_mb", 50))
        self._temp_mgr.max_dir_bytes = max(
            160 * 1024 * 1024,
            (2 * max(fwd_total_mb, tg_total_mb) + 64) * 1024 * 1024,
        )

        if self._http_session is None or self._http_session.closed:
            connector = aiohttp.TCPConnector(
                limit=16,
                limit_per_host=6,
                keepalive_timeout=10.0,
                enable_cleanup_closed=True,
            )
            self._http_session = aiohttp.ClientSession(
                trust_env=True,
                connector=connector,
                cookie_jar=aiohttp.DummyCookieJar(),
            )
            self._s1_parser = None
            self._nga_parser = None
            self._bgm_parser = None
            self._renderer = None
            self._telegraph_publisher = None

        if self._s1_parser is None:
            self._s1_parser = Stage1stParser(
                self._http_session,
                config=self._get_sub_cfg("stage1st"),
                data_dir=self._data_dir,
                kv_getter=self._kv_get,
                kv_setter=self._kv_set,
            )
        else:
            self._s1_parser.update_config(self._get_sub_cfg("stage1st"))

        if self._nga_parser is None:
            self._nga_parser = NgaParser(
                self._http_session,
                config=self._get_sub_cfg("nga"),
                kv_getter=self._kv_get,
                kv_setter=self._kv_set,
            )
        else:
            self._nga_parser.update_config(self._get_sub_cfg("nga"))

        if self._bgm_parser is None:
            self._bgm_parser = BangumiParser(
                self._http_session,
                config=self._get_sub_cfg("bangumi"),
                kv_getter=self._kv_get,
                kv_setter=self._kv_set,
            )
        else:
            self._bgm_parser.update_config(self._get_sub_cfg("bangumi"))

        if self._renderer is None:
            self._renderer = ForumCardRenderer(
                context=self.context,
                session=self._http_session,
                temp_dir=self._temp_dir,
                temp_manager=self._temp_mgr,
            )

        if self._telegraph_publisher is None:
            self._telegraph_publisher = TelegraphPublisher(
                self._http_session,
                kv_getter=self._kv_get,
                kv_setter=self._kv_set,
            )

        if self._gc_task is None or self._gc_task.done():
            with contextlib.suppress(RuntimeError):
                loop = asyncio.get_running_loop()
                self._gc_task = loop.create_task(
                    self._periodic_gc_loop(), name="forum_parser_temp_gc"
                )

    def _get_sub_cfg(self, key: str) -> dict[str, Any]:
        val = self.config.get(key)
        return val if isinstance(val, dict) else {}

    async def _periodic_gc_loop(self) -> None:
        """定时后台清理协程：清除超时孤立临时文件与过期内存缓存。"""
        try:
            while True:
                await asyncio.sleep(GC_INTERVAL_SECONDS)
                try:
                    await self._temp_mgr.sweep_expired()
                    self._parse_cache.prune_expired()
                    self._cooldown.prune_expired()
                except Exception as e:
                    logger.debug(f"论坛插件定时缓存清理巡检异常: {e}")
        except asyncio.CancelledError:
            raise

    async def initialize(self) -> None:
        await self._temp_mgr.purge_all()
        self._ensure_services()

    async def terminate(self) -> None:
        if self._gc_task is not None:
            self._gc_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._gc_task
            self._gc_task = None

        if self._http_session is not None and not self._http_session.closed:
            await self._http_session.close()
            self._http_session = None

        self._parse_cache.clear()
        self._cooldown.clear()
        await self._temp_mgr.purge_all()

    @staticmethod
    def _attach_scope_to_event(event: AstrMessageEvent, scope: TempScope) -> None:
        """将当前请求的临时文件作用域挂载到 event 上，供 after_message_sent 钩子即时清理。"""
        get_extra = getattr(event, "get_extra", None)
        set_extra = getattr(event, "set_extra", None)
        if callable(get_extra) and callable(set_extra):
            existing = get_extra(EXTRA_TEMP_SCOPES_KEY, None)
            scopes = list(existing) if isinstance(existing, list) else []
            if scope not in scopes:
                scopes.append(scope)
            set_extra(EXTRA_TEMP_SCOPES_KEY, scopes)

    @filter.after_message_sent()
    async def on_after_message_sent_cleanup(self, event: AstrMessageEvent) -> None:
        """消息发送完成钩子：第一时间清空本次请求落盘的全部临时文件与子目录。"""
        get_extra = getattr(event, "get_extra", None)
        set_extra = getattr(event, "set_extra", None)
        if not callable(get_extra):
            return
        pending = get_extra(EXTRA_TEMP_SCOPES_KEY, None)
        if not isinstance(pending, list) or not pending:
            return
        if callable(set_extra):
            set_extra(EXTRA_TEMP_SCOPES_KEY, [])
        for scope in pending:
            if isinstance(scope, TempScope):
                await scope.cleanup()

    async def _build_onebot_forward_result(
        self,
        event: AstrMessageEvent,
        parsed_thread: ParsedThread,
        render_res: RenderResult | list[RenderResult],
        onebot_opts: dict[str, Any],
        temp_scope: TempScope,
    ) -> Any:
        """构造 OneBot v11 (aiocqhttp) 合并转发消息链（图片统一走短生命周期磁盘落盘，避免常驻内存引发 OOM）。"""
        raw_self_id = str(event.get_self_id() or "").strip()
        bot_uin = raw_self_id if raw_self_id.isdigit() else "10000"

        if (
            parsed_thread.forum == ForumType.BANGUMI
            and parsed_thread.sub_type == "subject"
            and parsed_thread.subject_meta is not None
        ):
            sm = parsed_thread.subject_meta
            cat_label = (
                f"{sm.type_name} · {sm.platform}"
                if sm.platform and sm.platform != sm.type_name
                else sm.type_name
            )
            orig_suffix = (
                f" ({sm.name_orig})"
                if sm.name_cn and sm.name_orig and sm.name_orig != sm.name_cn
                else ""
            )
            title_line = f"[{cat_label}] {parsed_thread.title}{orig_suffix}"
            card_node_name = f"Bangumi · {sm.type_name}条目"
            meta_parts = []
            if sm.rating_total > 0 and sm.rating_score > 0:
                rank_part = f"Rank #{sm.rating_rank} · " if sm.rating_rank > 0 else ""
                meta_parts.append(f"⭐ {sm.rating_score:.1f} ({rank_part}{sm.rating_total}人评)")
            else:
                meta_parts.append("⭐ 暂无评分")
            if sm.air_date:
                meta_parts.append(f"{sm.date_label or '日期'}：{sm.air_date}")
            if sm.eps_label:
                meta_parts.append(sm.eps_label)
        else:
            title_line = (
                f"[{parsed_thread.category}] {parsed_thread.title}"
                if parsed_thread.category
                else parsed_thread.title
            )
            if (
                parsed_thread.forum == ForumType.BANGUMI
                and parsed_thread.sub_type == "blog"
                and parsed_thread.is_main_post
            ):
                author_part = f"作者：{parsed_thread.author}"
                card_node_name = f"{parsed_thread.author} · 日志长评"
            elif parsed_thread.is_main_post:
                author_part = f"楼主：{parsed_thread.author}"
                card_node_name = f"{parsed_thread.author} · 主楼长图"
            else:
                author_part = f"发言：{parsed_thread.author}（{parsed_thread.display_floor_badge}）"
                card_node_name = f"{parsed_thread.author} · {parsed_thread.display_floor_badge}"

            meta_parts = [author_part]
            if parsed_thread.forum_name:
                meta_parts.append(f"版块：{parsed_thread.forum_name}")
            if parsed_thread.created_at:
                meta_parts.append(parsed_thread.created_at)
        summary_text = f"📌 {title_line}\n{'  |  '.join(meta_parts)}\n🔗 {parsed_thread.url}"

        nodes: list[Any] = [
            Comp.Node(
                uin=bot_uin,
                name=parsed_thread.forum.display_name,
                content=[Comp.Plain(summary_text)],
            )
        ]

        card_results = render_res if isinstance(render_res, list) else [render_res]
        total_cards = len(card_results)
        for c_idx, rr in enumerate(card_results, start=1):
            card_img_comp = (
                Comp.Image.fromFileSystem(rr.image_path)
                if hasattr(Comp.Image, "fromFileSystem")
                else Comp.Image(file=rr.image_path)
            )
            node_name = (
                card_node_name if total_cards == 1 else f"{card_node_name} ({c_idx}/{total_cards})"
            )
            nodes.append(
                Comp.Node(
                    uin=bot_uin,
                    name=node_name,
                    content=[card_img_comp],
                )
            )

        include_post_imgs = bool(onebot_opts.get("forward_include_images", True))
        max_forward_imgs = _cfg_int(onebot_opts, "forward_max_images", 20)
        forward_single_bytes = (
            max(1, _cfg_int(onebot_opts, "forward_max_single_image_mb", 10)) * 1024 * 1024
        )
        forward_total_bytes = (
            max(1, _cfg_int(onebot_opts, "forward_max_total_images_mb", 50)) * 1024 * 1024
        )
        if include_post_imgs and parsed_thread.post_image_urls and max_forward_imgs > 0:
            if parsed_thread.forum == ForumType.STAGE1ST and self._s1_parser is not None:
                cookies, same_hosts = await self._s1_parser.get_media_auth_context()
            elif parsed_thread.forum == ForumType.BANGUMI and self._bgm_parser is not None:
                cookies, same_hosts = self._bgm_parser.get_media_auth_context()
            elif self._nga_parser is not None:
                cookies, same_hosts = self._nga_parser.get_media_auth_context()
            else:
                cookies, same_hosts = None, set()

            local_img_files, skipped_imgs = await prepare_post_images_for_forward(
                parsed_thread.content_html,
                parsed_thread.post_image_urls,
                temp_scope,
                max_images=max_forward_imgs,
                session=self._http_session,
                referer=parsed_thread.url,
                cookies=cookies,
                same_site_hosts=same_hosts,
                max_single_bytes=forward_single_bytes,
                max_total_bytes=forward_total_bytes,
                pre_downloaded_files=parsed_thread.pre_downloaded_files,
            )
            total_imgs = len(local_img_files)
            for idx, file_path in enumerate(local_img_files, start=1):
                img_seg = (
                    Comp.Image.fromFileSystem(file_path)
                    if hasattr(Comp.Image, "fromFileSystem")
                    else Comp.Image(file=file_path)
                )
                img_node_name = (
                    "条目高清封面"
                    if parsed_thread.sub_type == "subject" and total_imgs == 1
                    else f"帖子配图 ({idx}/{total_imgs})"
                )
                nodes.append(
                    Comp.Node(
                        uin=bot_uin,
                        name=img_node_name,
                        content=[img_seg],
                    )
                )
            if skipped_imgs > 0:
                nodes.append(
                    Comp.Node(
                        uin=bot_uin,
                        name=parsed_thread.forum.display_name,
                        content=[
                            Comp.Plain(
                                f"ℹ️ 另有 {skipped_imgs} 张配图因体积超限或源站无法访问未附带，可点击原帖链接查看。"
                            )
                        ],
                    )
                )

        return event.chain_result([Comp.Nodes(nodes)])

    async def _parse_and_render_link(
        self,
        event: AstrMessageEvent,
        link: ForumLink,
        temp_scope: TempScope,
        *,
        bypass_cache: bool = False,
    ) -> Any:
        """在全局并发信号量与独立 TempScope 保护下完成解析、Telegraph 发布或远程渲染与消息构建。"""
        self._ensure_services()
        assert self._s1_parser is not None
        assert self._nga_parser is not None
        assert self._bgm_parser is not None
        assert self._renderer is not None
        assert self._telegraph_publisher is not None

        async with self._task_limiter.acquire():
            platform_name = _get_event_platform(event)
            if link.forum == ForumType.BANGUMI and platform_name != "aiocqhttp":
                raise ForumParseError("Bangumi 帖子/日志解析仅限 QQ OneBot 平台启用。")

            render_opts = self._get_sub_cfg("render_options")
            embed_images = bool(render_opts.get("embed_images", True))
            max_inline_images = _cfg_int(render_opts, "max_inline_images", 15)
            enable_length_limit = bool(render_opts.get("enable_length_limit", False))
            max_content_chars = _cfg_int(render_opts, "max_content_chars", 15000)
            inline_single_bytes = (
                max(1, _cfg_int(render_opts, "max_inline_single_mb", 6)) * 1024 * 1024
            )
            inline_total_bytes = (
                max(1, _cfg_int(render_opts, "max_inline_total_mb", 12)) * 1024 * 1024
            )

            onebot_opts = self._get_sub_cfg("onebot_options")
            use_onebot_forward = bool(onebot_opts.get("use_forward", True))
            forward_single_bytes = (
                max(1, _cfg_int(onebot_opts, "forward_max_single_image_mb", 10)) * 1024 * 1024
            )
            forward_total_bytes = (
                max(1, _cfg_int(onebot_opts, "forward_max_total_images_mb", 50)) * 1024 * 1024
            )

            tg_opts = self._get_sub_cfg("telegram_options")
            tg_mode = str(tg_opts.get("delivery_mode") or "telegraph").strip().lower()
            use_telegraph = platform_name == "telegram" and tg_mode == "telegraph"
            tg_max_images = _cfg_int(tg_opts, "max_upload_images", 25)
            tg_upload_url = str(tg_opts.get("image_upload_url") or DEFAULT_SDA1_UPLOAD_URL).strip()
            tg_fallback_to_image = bool(tg_opts.get("fallback_to_image", True))
            tg_single_bytes = (
                max(1, _cfg_int(tg_opts, "upload_max_single_image_mb", 10)) * 1024 * 1024
            )
            tg_total_bytes = (
                max(1, _cfg_int(tg_opts, "upload_max_total_images_mb", 50)) * 1024 * 1024
            )

            if link.forum == ForumType.STAGE1ST:
                parser = self._s1_parser
            elif link.forum == ForumType.BANGUMI:
                parser = self._bgm_parser
            else:
                parser = self._nga_parser

            # 1. Telegram 默认优先走 telegra.ph 即时预览发布（跳过 Base64 内存预加载，配图流式上传至 p.sda1.dev）
            if use_telegraph:
                tg_cache_key = (
                    link.forum.value,
                    link.target_id,
                    embed_images,
                    False,
                    tg_max_images,
                    enable_length_limit,
                    max_content_chars,
                )
                tg_from_cache = False
                tg_thread = None if bypass_cache else self._parse_cache.get(tg_cache_key)
                if tg_thread is not None:
                    tg_from_cache = True
                else:
                    tg_thread = await parser.parse_thread(
                        link,
                        embed_images=embed_images,
                        prefetch_data_uri=False,
                        max_inline_images=tg_max_images,
                        enable_length_limit=enable_length_limit,
                        max_content_chars=max_content_chars,
                    )
                    self._parse_cache.set(tg_cache_key, tg_thread)
                    tg_from_cache = self._parse_cache.get(tg_cache_key) is tg_thread

                try:
                    if tg_thread.forum == ForumType.STAGE1ST:
                        cookies, same_hosts = await self._s1_parser.get_media_auth_context()
                    elif tg_thread.forum == ForumType.BANGUMI:
                        cookies, same_hosts = self._bgm_parser.get_media_auth_context()
                    else:
                        cookies, same_hosts = self._nga_parser.get_media_auth_context()

                    telegraph_url = await self._telegraph_publisher.publish_thread(
                        tg_thread,
                        temp_scope,
                        cookies=cookies,
                        same_site_hosts=same_hosts,
                        upload_images=embed_images,
                        upload_url=tg_upload_url,
                        max_upload_images=tg_max_images,
                        max_single_image_bytes=tg_single_bytes,
                        max_total_images_bytes=tg_total_bytes,
                    )
                    if not tg_from_cache:
                        tg_thread.content_html = ""
                        tg_thread.bmo_script_html = ""
                        tg_thread.author_avatar = ""
                        tg_thread.group_icon = ""
                    await temp_scope.cleanup()
                    # 按约定仅发送纯粹的 telegra.ph 链接，不附带额外文字，直接触发 Telegram 原生 Instant View
                    return event.plain_result(telegraph_url)
                except Exception as e:
                    if not tg_fallback_to_image:
                        await temp_scope.cleanup()
                        raise
                    logger.warning(
                        f"发布至 telegra.ph 失败，自动回退为自定义模板长图发送 ({link.canonical_url}): {e}"
                    )

            # 2. 常规长图渲染路径（用于 OneBot11、Telegram image_file 模式及 Telegraph 失败自动兜底）
            cache_key = (
                link.forum.value,
                link.target_id,
                embed_images,
                True,
                max_inline_images,
                inline_single_bytes,
                inline_total_bytes,
                enable_length_limit,
                max_content_chars,
            )
            from_cache = False
            parsed_thread = None if bypass_cache else self._parse_cache.get(cache_key)
            if parsed_thread is not None:
                from_cache = True
            else:

                async def _rehost_oversize(local_path: Path, filename: str) -> str | None:
                    if self._telegraph_publisher is None:
                        return None
                    hosted = await self._telegraph_publisher._upload_file_to_sda1(
                        local_path, filename, upload_url=tg_upload_url
                    )
                    if hosted:
                        await self._telegraph_publisher._warm_single_image_url(hosted)
                    return hosted

                dl_single_bytes = (
                    forward_single_bytes if platform_name == "aiocqhttp" else tg_single_bytes
                )
                dl_total_bytes = (
                    forward_total_bytes if platform_name == "aiocqhttp" else tg_total_bytes
                )
                parsed_thread = await parser.parse_thread(
                    link,
                    embed_images=embed_images,
                    prefetch_data_uri=True,
                    max_inline_images=max_inline_images,
                    enable_length_limit=enable_length_limit,
                    max_content_chars=max_content_chars,
                    temp_scope=temp_scope,
                    rehost_oversize_fn=_rehost_oversize,
                    max_inline_single_bytes=inline_single_bytes,
                    max_inline_total_bytes=inline_total_bytes,
                    max_download_single_bytes=dl_single_bytes,
                    max_download_total_bytes=dl_total_bytes,
                )
                # 含内联失败图片或本请求作用域临时文件路径的结果不进入内存缓存，防止坏图缓存污染与跨请求路径失效
                if (
                    not parsed_thread.has_uninlined_images
                    and not parsed_thread.pre_downloaded_files
                ):
                    self._parse_cache.set(cache_key, parsed_thread)
                    from_cache = self._parse_cache.get(cache_key) is parsed_thread

            plugin_t2i_ep = str(self.config.get("t2i_endpoint") or "").strip()
            umo = getattr(event, "unified_msg_origin", None)

            try:
                self._attach_scope_to_event(event, temp_scope)

                if platform_name == "aiocqhttp" and use_onebot_forward:
                    html_pages = (
                        [parsed_thread.content_html]
                        if (enable_length_limit or parsed_thread.sub_type == "subject")
                        else split_html_into_card_pages(parsed_thread.content_html)
                    )
                    if len(html_pages) > 1:
                        total_pages = len(html_pages)
                        render_results: list[RenderResult] = []
                        for p_idx, p_html in enumerate(html_pages, start=1):
                            is_last_page = p_idx == total_pages
                            page_thread = dataclasses.replace(
                                parsed_thread,
                                content_html=p_html,
                                floor_label=f"{parsed_thread.display_floor_badge} · {p_idx}/{total_pages}",
                                omitted_images_count=(
                                    parsed_thread.omitted_images_count if is_last_page else 0
                                ),
                                rates=parsed_thread.rates if is_last_page else [],
                                reactions=parsed_thread.reactions if is_last_page else [],
                                related_subjects=(
                                    parsed_thread.related_subjects if is_last_page else []
                                ),
                                bmo_script_html=(
                                    parsed_thread.bmo_script_html if 'class="bmo"' in p_html else ""
                                ),
                            )
                            rr = await self._renderer.render_thread_card(
                                page_thread,
                                plugin_t2i_endpoint=plugin_t2i_ep,
                                render_options=render_opts,
                                umo=umo,
                                temp_scope=temp_scope,
                                platform_hint=platform_name,
                            )
                            render_results.append(rr)
                        forward_payload: RenderResult | list[RenderResult] = render_results
                    else:
                        forward_payload = await self._renderer.render_thread_card(
                            parsed_thread,
                            plugin_t2i_endpoint=plugin_t2i_ep,
                            render_options=render_opts,
                            umo=umo,
                            temp_scope=temp_scope,
                            platform_hint=platform_name,
                        )
                    msg_result = await self._build_onebot_forward_result(
                        event, parsed_thread, forward_payload, onebot_opts, temp_scope
                    )
                elif platform_name == "telegram":
                    render_res = await self._renderer.render_thread_card(
                        parsed_thread,
                        plugin_t2i_endpoint=plugin_t2i_ep,
                        render_options=render_opts,
                        umo=umo,
                        temp_scope=temp_scope,
                        platform_hint=platform_name,
                    )
                    # Telegram 长图模式（或 Telegraph 失败兜底）：仅推送单张完整长图，固定走无损文件形式 (Send as File)
                    ext = "png" if render_res.mime_type == "image/png" else "jpg"
                    tid_part = re.sub(r"[^A-Za-z0-9_-]", "", str(parsed_thread.tid or link.tid))
                    pid_part = re.sub(r"[^A-Za-z0-9_-]", "", str(parsed_thread.pid or ""))
                    floor_suffix = (
                        f"_p{pid_part}"
                        if (not parsed_thread.is_main_post and pid_part)
                        else (f"_f{link.floor_hint}" if link.floor_hint > 0 else "")
                    )
                    fname = f"{link.forum.value}_{tid_part or 'post'}{floor_suffix}.{ext}"
                    msg_result = event.chain_result(
                        [Comp.File(name=fname, file=render_res.image_path)]
                    )
                else:
                    render_res = await self._renderer.render_thread_card(
                        parsed_thread,
                        plugin_t2i_endpoint=plugin_t2i_ep,
                        render_options=render_opts,
                        umo=umo,
                        temp_scope=temp_scope,
                        platform_hint=platform_name,
                    )
                    msg_result = event.image_result(render_res.image_path)

                parsed_thread.pre_downloaded_files.clear()

                # 若该帖子包含内嵌大图而未进入轻量缓存，组装完毕后立即释放大字符串引用以降低发送期内存占用
                if not from_cache:
                    parsed_thread.content_html = ""
                    parsed_thread.bmo_script_html = ""
                    parsed_thread.author_avatar = ""
                    parsed_thread.group_icon = ""
                    for rx in parsed_thread.reactions:
                        rx.emoji_url = ""
                    for rs in parsed_thread.related_subjects:
                        rs.cover = ""
                    if parsed_thread.subject_meta is not None:
                        parsed_thread.subject_meta.cover = ""
                        for ch in parsed_thread.subject_meta.characters:
                            ch.avatar = ""

                return msg_result
            except BaseException:
                parsed_thread.pre_downloaded_files.clear()
                await temp_scope.cleanup()
                raise

    @filter.command("forum_parse", alias={"解析帖子", "帖子解析"})
    @filter.platform_adapter_type(
        filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.TELEGRAM
    )
    async def cmd_parse_forum(self, event: AstrMessageEvent, url: str = ""):
        """手动解析指定的 Stage1st、NGA 或 Bangumi (QQ OneBot) 链接并渲染为图片。"""
        s1_cfg = self._get_sub_cfg("stage1st")
        nga_cfg = self._get_sub_cfg("nga")
        bgm_cfg = self._get_sub_cfg("bangumi")
        parse_opts = self._get_sub_cfg("parse_options")

        platform_name = _get_event_platform(event)
        enable_bgm = bool(bgm_cfg.get("enabled", True)) and (platform_name == "aiocqhttp")
        enable_bgm_subject = bool(bgm_cfg.get("parse_subject", True))

        links: list[ForumLink] = []
        if url:
            single = parse_forum_url(
                url,
                allow_alias_domains=bool(parse_opts.get("allow_alias_domains", True)),
                enable_s1=bool(s1_cfg.get("enabled", True)),
                enable_nga=bool(nga_cfg.get("enabled", True)),
                enable_bangumi=enable_bgm,
                enable_bangumi_subject=enable_bgm_subject,
            )
            if single:
                links.append(single)

        if not links:
            links = extract_forum_links_from_event(
                event,
                allow_alias_domains=bool(parse_opts.get("allow_alias_domains", True)),
                parse_share_cards=True,
                enable_s1=bool(s1_cfg.get("enabled", True)),
                enable_nga=bool(nga_cfg.get("enabled", True)),
                enable_bangumi=enable_bgm,
                enable_bangumi_subject=enable_bgm_subject,
            )

        if not links:
            yield event.plain_result(
                "未识别到受支持的论坛帖子链接，请提供有效的 Stage1st、NGA 或 Bangumi (仅 QQ 平台) 帖子地址。"
            )
            return

        for link in links[: max(1, _cfg_int(parse_opts, "max_links_per_message", 2))]:
            temp_scope = self._temp_mgr.create_scope()
            try:
                msg_res = await self._parse_and_render_link(
                    event, link, temp_scope, bypass_cache=True
                )
                yield msg_res
            except (ForumLoginRequiredError, ForumParseError) as e:
                logger.warning(f"手动解析论坛链接失败 ({link.canonical_url}): {e}")
                yield event.plain_result(f"解析失败：{e}")
            except Exception as e:
                logger.exception(f"渲染论坛帖子异常 ({link.canonical_url}): {e}")
                yield event.plain_result(f"解析或渲染帖子时发生错误：{e}")
            finally:
                await temp_scope.cleanup()

    @filter.custom_filter(ForumAutoLinkFilter)
    @filter.platform_adapter_type(
        filter.PlatformAdapterType.AIOCQHTTP | filter.PlatformAdapterType.TELEGRAM
    )
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_forum_link_message(self, event: AstrMessageEvent):
        """自动监听聊天中的 Stage1st、NGA 与 QQ 端 Bangumi 链接并渲染主楼图片发送。"""
        s1_cfg = self._get_sub_cfg("stage1st")
        nga_cfg = self._get_sub_cfg("nga")
        bgm_cfg = self._get_sub_cfg("bangumi")
        parse_opts = self._get_sub_cfg("parse_options")

        platform_name = _get_event_platform(event)
        enable_s1 = bool(s1_cfg.get("enabled", True))
        enable_nga = bool(nga_cfg.get("enabled", True))
        enable_bgm = bool(bgm_cfg.get("enabled", True)) and (platform_name == "aiocqhttp")
        enable_bgm_subject = bool(bgm_cfg.get("parse_subject", True))
        if not enable_s1 and not enable_nga and not enable_bgm:
            return

        links = extract_forum_links_from_event(
            event,
            allow_alias_domains=bool(parse_opts.get("allow_alias_domains", True)),
            parse_share_cards=bool(parse_opts.get("parse_share_cards", True)),
            enable_s1=enable_s1,
            enable_nga=enable_nga,
            enable_bangumi=enable_bgm,
            enable_bangumi_subject=enable_bgm_subject,
        )
        if not links:
            return

        max_links = max(1, _cfg_int(parse_opts, "max_links_per_message", 2))
        cooldown_sec = max(0, _cfg_int(parse_opts, "cooldown_seconds", 30))
        send_error_hint = bool(parse_opts.get("send_error_hint", False))
        session_key = str(
            getattr(event, "unified_msg_origin", None)
            or getattr(event, "session_id", None)
            or "default"
        )

        for link in links[:max_links]:
            if not self._cooldown.check_and_mark(
                session_key, link.forum, link.target_id, cooldown_sec
            ):
                logger.debug(
                    f"跳过冷却期内的重复论坛链接: {link.forum.value} target={link.target_id}"
                )
                continue

            temp_scope = self._temp_mgr.create_scope()
            try:
                logger.info(
                    f"正在自动解析论坛帖子: [{link.forum.display_name}] {link.canonical_url}"
                )
                msg_res = await self._parse_and_render_link(event, link, temp_scope)
                yield msg_res
            except (ForumLoginRequiredError, ForumParseError) as e:
                self._cooldown.unmark(session_key, link.forum, link.target_id)
                logger.warning(f"自动解析论坛帖子失败 ({link.canonical_url}): {e}")
                if send_error_hint:
                    yield event.plain_result(f"[{link.forum.display_name}] {e}")
            except Exception as e:
                self._cooldown.unmark(session_key, link.forum, link.target_id)
                logger.exception(f"自动解析渲染论坛帖子异常 ({link.canonical_url}): {e}")
                if send_error_hint:
                    yield event.plain_result(f"[{link.forum.display_name}] 渲染图片失败：{e}")
            finally:
                await temp_scope.cleanup()
