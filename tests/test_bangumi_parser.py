from __future__ import annotations

import json
import struct
from contextlib import aclosing
from pathlib import Path
from typing import Any

import aiohttp
import pytest
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context
from conftest import MockHttpRouter

from core.models import ForumType
from core.parsers.bangumi import BangumiParser, convert_bgm_bbcode_to_html
from core.renderer import (
    ForumCardRenderer,
    build_template_payload,
    load_bangumi_card_template,
    load_bangumi_subject_card_template,
)
from core.temp_manager import TempFileManager
from core.url_extractor import extract_forum_links_from_event, parse_forum_url


def _make_png_bytes(width: int = 200, height: int = 200) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"


PNG_1X1 = _make_png_bytes(1, 1)


SAMPLE_GROUP_TOPIC_HTML = """
<!DOCTYPE html>
<html>
<head><title>[客户端] Chogumi：Android 原生客户端</title></head>
<body>
<div id="pageHeader">
  <h1><span><a href="/group/dev" class="avatar"><img src="//lain.bgm.tv/pic/icon/l/000/00/41/4180.jpg" class="avatar ll" width="32" />番组开发</a> &raquo; <a href="/group/dev/forum">讨论</a></span><br />[客户端] Chogumi：Android 原生客户端</h1>
</div>
<div id="post_4102908" class="postTopic light_odd clearit" data-item-user="550799">
  <div class="post_actions re_info">
    <div class="action"><small>#1 - 2026-11-8 10:51</small></div>
  </div>
  <a href="/user/550799" class="avatar"><span class="avatarNeue avatarSize48 ll" style="background-image:url('//lain.bgm.tv/pic/user/l/000/55/07/550799.jpg')"></span></a>
  <div class="inner">
    <strong><a href="/user/550799" class="l">没事了</a></strong>
    <span class="sign tip_j">(我是恋爱高手)</span>
    <div class="topic_content">
      <p>正文展示 <span style="background-color:#555;color:#555;border:1px solid #555;">剧透反白内容</span> <span style="text-decoration:line-through;">旧版本</span>。</p>
      <img src="https://raw.githubusercontent.com/TouhouGO/Chogumi/main/banner.png" class="code" />
      <img src="/img/smiles/tv/01.gif" smileid="40" class="smile" alt="(bgm24)" />
    </div>
  </div>
</div>
<div id="comment_list">
  <div id="post_4102966" class="light_odd row row_reply clearit" data-item-user="xunlan">
    <div class="post_actions re_info"><div class="action"><small><a href="#post_4102966" class="floor-anchor">#2</a> - 2026-11-8 11:49</small></div></div>
    <a href="/user/xunlan" class="avatar"><span class="avatarNeue" style="background-image:url('//lain.bgm.tv/pic/user/l/000/57/62/576295.jpg')"></span></a>
    <div class="inner">
      <span class="userInfo"><strong><a href="/user/xunlan" class="l post_author_4102966">洵烂</a></strong> <span class="sign tip_j">(签名测试)</span></span>
      <div class="reply_content">
        <div class="message">感觉还是不错的，建议专注模式补充说明。</div>
        <div class="topic_sub_reply" id="topic_reply_4102966">
          <div id="post_4102983" class="sub_reply_bg clearit" data-item-user="550799">
            <div class="post_actions re_info"><div class="action"><small><a href="#post_4102983" class="floor-anchor">#2-1</a> - 2026-11-8 11:58</small></div></div>
            <a href="/user/550799" class="avatar"><span class="avatarNeue" style="background-image:url('//lain.bgm.tv/pic/user/l/000/55/07/550799.jpg')"></span></a>
            <div class="inner">
              <strong class="userName"><a id="4102983" href="/user/550799" class="l">没事了</a></strong>
              <div class="cmt_sub_content">好的 下个版本加上说明<img src="/img/smiles/tv_vs/bgm_201.png" class="smile" smileid="201" alt="(bgm201)" /></div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</div>
<script>
var data_likes_list = {"4102908":{"80":{"type":8,"main_id":475273,"value":"80","total":7,"emoji":"41"},"122":{"type":8,"main_id":475273,"value":"122","total":2,"emoji":"83"}}};
</script>
</body>
</html>
"""


SAMPLE_BLOG_HTML = """
<!DOCTYPE html>
<html>
<head><title>漫谈汽车在影视中的作用</title></head>
<body>
<div id="columnA" class="column column-main">
  <div id="viewEntry" class="entry-container">
    <div class="author user-card">
      <a href="/user/garfield4odie" class="avatar l"><img src="//lain.bgm.tv/pic/user/l/000/57/29/572941.jpg" class="avatar" width="32" /></a>
      <div class="title"><p><a href="/user/garfield4odie" class="avatar l">卡林のZ</a></p></div>
    </div>
    <div class="header">
      <h1 class="title">漫谈汽车在影视中的作用</h1>
      <div class="tools"><div class="time">2024-4-13 10:15 · 43 分钟阅读</div></div>
    </div>
    <div id="entry_content" class="content">
      <p>　　距离卡尔·本茨申请专利已经过去近140年。</p>
      <img src="https://s2.loli.net/2024/04/18/demo.png" class="code" />
      <p>　　汽车本身就是演员。</p>
    </div>
  </div>
  <div id="comment_list">
    <div id="post_272332" class="light_odd row row_reply clearit" data-item-user="hugo2233">
      <div class="post_actions re_info"><div class="action"><small><a href="#post_272332">#1</a> - 2024-7-7 13:56</small></div></div>
      <div class="inner"><strong><a href="/user/hugo2233" class="l">hugo2233</a></strong>
        <div class="reply_content"><div class="message">好棒</div></div>
      </div>
    </div>
  </div>
</div>
<div id="columnB">
  <div class="entry-related-subjects">
    <div class="card subject-card">
      <a href="/subject/506"><span class="cover"><img src="//lain.bgm.tv/r/200/pic/cover/l/506.jpg" /></span></a>
      <div class="inner">
        <p class="title"><a href="/subject/506">猫の恩返し <small></small></a></p>
        <p class="info tip">猫的报恩</p>
      </div>
    </div>
  </div>
</div>
<script>
var data_likes_list = {"337198":{"40":{"total":12,"emoji":"41"}}};
</script>
</body>
</html>
"""


def test_parse_bangumi_urls_all_domains_and_exclusions() -> None:
    # 三大域名小组话题
    for host in ("bangumi.tv", "bgm.tv", "chii.in"):
        res = parse_forum_url(f"https://{host}/group/topic/475273")
        assert res is not None
        assert res.forum == ForumType.BANGUMI
        assert res.sub_type == "group_topic"
        assert res.tid == "475273"
        assert res.canonical_url == "https://bangumi.tv/group/topic/475273"

    # Rakuen 链接与楼层锚点
    rakuen = parse_forum_url("https://bgm.tv/rakuen/topic/group/475273#post_4102983")
    assert rakuen is not None
    assert rakuen.sub_type == "group_topic"
    assert rakuen.pid == "4102983"
    assert rakuen.canonical_url == "https://bangumi.tv/group/topic/475273#post_4102983"
    assert rakuen.target_id == "group_topic:475273:pid:4102983"

    # 条目讨论
    subj_topic = parse_forum_url("https://chii.in/subject/topic/32800")
    assert subj_topic is not None
    assert subj_topic.sub_type == "subject_topic"
    assert subj_topic.canonical_url == "https://bangumi.tv/subject/topic/32800"

    # 日志 / 长评
    blog = parse_forum_url("https://bangumi.tv/blog/337198")
    assert blog is not None
    assert blog.sub_type == "blog"
    assert blog.tid == "337198"
    assert blog.target_id == "blog:337198"
    assert blog.canonical_url == "https://bangumi.tv/blog/337198"

    # 作品条目详情页（三大域名互通，且支持通过 enable_bangumi_subject 独立开关）
    for host in ("bangumi.tv", "bgm.tv", "chii.in"):
        subj = parse_forum_url(f"https://{host}/subject/400602")
        assert subj is not None
        assert subj.forum == ForumType.BANGUMI
        assert subj.sub_type == "subject"
        assert subj.tid == "400602"
        assert subj.target_id == "subject:400602"
        assert subj.canonical_url == "https://bangumi.tv/subject/400602"
    assert (
        parse_forum_url("https://bangumi.tv/subject/400602", enable_bangumi_subject=False) is None
    )

    # 章节页、角色页、用户主页与条目子标签页不应误触发解析
    assert parse_forum_url("https://bgm.tv/ep/12345") is None
    assert parse_forum_url("https://bangumi.tv/character/86246") is None
    assert parse_forum_url("https://bangumi.tv/subject/400602/ep") is None
    assert parse_forum_url("https://chii.in/user/550799") is None


@pytest.mark.asyncio
async def test_bangumi_parser_group_topic_subreply_and_blog(tmp_path: Path) -> None:
    mocked = MockHttpRouter()
    mocked.get("https://bangumi.tv/group/topic/475273", status=200, body=SAMPLE_GROUP_TOPIC_HTML)
    mocked.get("https://bangumi.tv/blog/337198", status=200, body=SAMPLE_BLOG_HTML)
    mocked.get(
        "https://raw.githubusercontent.com/TouhouGO/Chogumi/main/banner.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )
    mocked.get(
        "https://s2.loli.net/2024/04/18/demo.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )
    # 其余头像/封面/表情统一给 PNG_1X1 便于测试内联
    for u in (
        "https://lain.bgm.tv/pic/user/l/000/55/07/550799.jpg",
        "https://lain.bgm.tv/pic/icon/l/000/00/41/4180.jpg",
        "https://lain.bgm.tv/pic/user/l/000/57/29/572941.jpg",
        "https://lain.bgm.tv/r/200/pic/cover/l/506.jpg",
        "https://bangumi.tv/img/smiles/tv/01.gif",
        "https://bangumi.tv/img/smiles/tv/41.gif",
        "https://bangumi.tv/img/smiles/tv/83.gif",
        "https://bangumi.tv/img/smiles/tv_vs/bgm_201.png",
    ):
        mocked.get(u, status=200, body=PNG_1X1, headers={"Content-Type": "image/png"})

    temp_mgr = TempFileManager(tmp_path / "bgm_temp")
    scope = temp_mgr.create_scope()

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = BangumiParser(session)

        # 1. 小组话题主楼
        link_op = parse_forum_url("https://bgm.tv/group/topic/475273")
        assert link_op is not None
        op_res = await parser.parse_thread(link_op, temp_scope=scope)
        assert op_res.forum == ForumType.BANGUMI
        assert op_res.sub_type == "group_topic"
        assert op_res.category == "客户端"
        assert op_res.title == "Chogumi：Android 原生客户端"
        assert op_res.forum_name == "番组开发"
        assert op_res.author == "没事了"
        assert op_res.author_id == "550799"
        assert op_res.author_sign == "我是恋爱高手"
        assert op_res.score == 9
        assert op_res.replies == 2
        assert len(op_res.reactions) == 2
        assert 'class="forum-spoiler"' in op_res.content_html
        assert op_res.group_icon.startswith("data:image/png;base64,")

        # 2. 楼中楼指定回复 (#post_4102983)
        link_sub = parse_forum_url("https://chii.in/group/topic/475273#post_4102983")
        assert link_sub is not None
        sub_res = await parser.parse_thread(link_sub, temp_scope=scope)
        assert sub_res.is_main_post is False
        assert sub_res.is_thread_author is True
        assert "楼主 · #2-1" in sub_res.floor_label
        assert "@洵烂 (#2)" in sub_res.content_html
        assert "专注模式补充说明" in sub_res.content_html

        # 3. 日志 / 长评 + 关联条目 + 专属 Bangumi 模板选型
        link_blog = parse_forum_url("https://bangumi.tv/blog/337198")
        assert link_blog is not None
        blog_res = await parser.parse_thread(link_blog, temp_scope=scope)
        assert blog_res.sub_type == "blog"
        assert blog_res.title == "漫谈汽车在影视中的作用"
        assert blog_res.reading_time == "43 分钟阅读"
        assert blog_res.created_at == "2024-4-13 10:15"
        assert blog_res.score == 12
        assert len(blog_res.related_subjects) == 1
        assert blog_res.related_subjects[0].title == "猫の恩返し"
        assert blog_res.related_subjects[0].subtitle == "猫的报恩"
        assert blog_res.related_subjects[0].cover.startswith("data:image/png;base64,")

        # 校验渲染负载与 Bangumi 专属模板选用
        tmpl = load_bangumi_card_template()
        assert 'body[data-theme="bgm"]' in tmpl
        assert "related_subjects" in tmpl
        payload, _ = build_template_payload(blog_res, {"theme": "auto"})
        assert payload["theme_key"] == "bgm"
        assert payload["sub_type_badge"] == "日志 · 长评"
        assert payload["reading_time"] == "43 分钟阅读"

        captured_templates: list[str] = []

        class FakeHtmlRenderer:
            async def render_custom_template(
                self, tmpl_str: str, tmpl_data: dict[str, Any], return_url: bool = False, **_: Any
            ) -> str:
                captured_templates.append(tmpl_str)
                out_file = tmp_path / "bgm_card.jpg"
                out_file.write_bytes(_make_png_bytes(780, 1200))
                return str(out_file)

        renderer = ForumCardRenderer(
            context=Context(html_renderer=FakeHtmlRenderer()),
            session=session,
            temp_dir=tmp_path,
            temp_manager=temp_mgr,
        )
        render_res = await renderer.render_thread_card(blog_res, temp_scope=scope)
        assert render_res.file_size > 0
        assert captured_templates and captured_templates[0] == tmpl

    await scope.cleanup()
    assert not (tmp_path / "bgm_temp").exists()


def test_bangumi_bbcode_conversion_and_next_api_fallback() -> None:
    raw = (
        "[b]加粗[/b] [mask]剧透[/mask] (bgm01) (bgm11) (bgm24) (bgm124) "
        "(bgm201) (musume_63) (blake_14) (bmoCAIBzgEqALA) [url=https://bgm.tv]BGM[/url]"
    )
    out = convert_bgm_bbcode_to_html(raw)
    assert "<strong>加粗</strong>" in out
    assert '<span class="forum-spoiler">剧透</span>' in out
    assert "https://bangumi.tv/img/smiles/bgm/01.png" in out
    assert "https://bangumi.tv/img/smiles/bgm/11.gif" in out
    assert "https://bangumi.tv/img/smiles/tv/01.gif" in out
    assert "https://bangumi.tv/img/smiles/tv/101.gif" in out
    assert "https://bangumi.tv/img/smiles/tv_vs/bgm_201.png" in out
    assert "https://lain.bgm.tv/img/smiles/musume/musume_63.gif" in out
    assert "https://lain.bgm.tv/img/smiles/blake/blake_14.gif" in out
    assert 'class="bmo" data-code="(bmoCAIBzgEqALA)"' in out


@pytest.mark.asyncio
async def test_bangumi_list_reactions_dynamic_smiley_and_bmoji_bundling() -> None:
    """验证 Bangumi 列表格式贴贴、>256KB 动态大表情、以及 Bmoji (<span class=bmo>) 离线内联脚本打包。"""
    sample_bmo_html = """
    <!DOCTYPE html><html><body>
      <div id="pageHeader"><h1><span><a class="avatar">番组测试组</a></span>[提问] BMO 与贴贴测试</h1></div>
      <div id="post_4112908" class="postTopic" data-item-user="bgsld">
        <div class="re_info"><small>#1 - 2026-11-18 01:00</small></div>
        <div class="inner"><a href="/user/bgsld" class="l">测试作者</a></div>
        <div class="topic_content">
          来个组合表情 <span class="bmo" data-code="(bmoCAIBzgEqALA)"></span>
          再来个大图表情 <img src="//lain.bgm.tv/img/smiles/blake/blake_14.gif" class="smile smile-dynamic" smileid="blake_14" alt="(blake_14)" />
        </div>
      </div>
      <div id="comment_list"></div>
      <script>
        var data_likes_list = {"4112908":[{"type":8,"main_id":475911,"value":"0","total":3,"emoji":"44","users":[]}]};
      </script>
    </body></html>
    """
    fake_gif = b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
    # 超过 256KB 但低于 2MB 的动态大表情（如 blake_14.gif 为 347KB）
    large_dynamic_gif = fake_gif + b"\x00" * (360 * 1024)
    fake_manifest = {
        "face": {
            "id": "f",
            "layer": 1,
            "items": [{"id": "1", "src": "./assets/f1.png", "layer": 1}],
        },
        "mouth": {
            "id": "m",
            "layer": 2,
            "items": [{"id": "1", "src": "./assets/m1.png", "layer": 2}],
        },
    }
    fake_bmo_js = "var src = DEFAULT_ASSTET_PATH + item.src; window.Bmoji = { configure: function(){}, renderAll: function(){} };"

    mocked = MockHttpRouter()
    mocked.get("https://bangumi.tv/group/topic/475911", status=200, body=sample_bmo_html)
    mocked.get(
        "https://lain.bgm.tv/img/smiles/blake/blake_14.gif",
        status=200,
        body=large_dynamic_gif,
        headers={"Content-Type": "image/gif"},
    )
    mocked.get(
        "https://bangumi.tv/img/smiles/tv/44.gif",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/gif"},
    )
    mocked.get(
        "https://bangumi.tv/js/lib/bmo/bmo.js",
        status=200,
        body=fake_bmo_js,
        headers={"Content-Type": "application/javascript"},
    )
    mocked.get(
        "https://bangumi.tv/js/lib/bmo/assets/manifest.local.json",
        status=200,
        payload=fake_manifest,
    )
    mocked.get(
        "https://bangumi.tv/js/lib/bmo/assets/f1.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )
    mocked.get(
        "https://bangumi.tv/js/lib/bmo/assets/m1.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as sess:
        parser = BangumiParser(sess)
        link = parse_forum_url("https://bangumi.tv/group/topic/475911")
        assert link is not None
        res = await parser.parse_thread(link, embed_images=True, prefetch_data_uri=True)

    # list 格式的 data_likes_list 成功提取
    assert res.score == 3
    assert len(res.reactions) == 1
    assert res.reactions[0].emoji_url.startswith("data:image/png;base64,")
    # >256KB 动态大表情成功保留为 Data URI + forum-smiley-dynamic，未降级为文字
    assert "forum-smiley-dynamic" in res.content_html
    assert "data:image/gif;base64," in res.content_html
    assert "[(blake_14)]" not in res.content_html
    # Bmoji span 与内联离线打包脚本均注入成功
    assert 'class="bmo" data-code="(bmoCAIBzgEqALA)"' in res.content_html
    assert "window.__BMOJI_ASSETS__" in res.bmo_script_html
    payload, _ = build_template_payload(res, {"theme": "auto"})
    assert payload["bmo_script_html"] == res.bmo_script_html


@pytest.mark.asyncio
async def test_bangumi_next_api_fallback_when_web_fails() -> None:
    mocked = MockHttpRouter()
    mocked.get("https://bangumi.tv/group/topic/475273", exc=TimeoutError())
    mocked.get("https://bangumi.tv/group/topic/475273", exc=TimeoutError())
    mocked.get(
        "https://next.bgm.tv/p1/groups/-/topics/475273",
        status=200,
        payload={
            "id": 475273,
            "title": "[开发] API 兜底话题",
            "creatorID": 550799,
            "replyCount": 5,
            "createdAt": 1794106260,
            "group": {"id": 4180, "title": "番组开发"},
            "replies": [
                {
                    "id": 4102908,
                    "creatorID": 550799,
                    "createdAt": 1794106260,
                    "content": "[b]兜底正文[/b] [mask]隐藏文本[/mask]",
                    "creator": {"username": "550799", "nickname": "没事了", "sign": "测试签名"},
                }
            ],
        },
    )
    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = BangumiParser(session)
        link = parse_forum_url("https://bangumi.tv/group/topic/475273")
        assert link is not None
        res = await parser.parse_thread(link, embed_images=False)
        assert res.title == "API 兜底话题"
        assert res.category == "开发"
        assert res.author == "没事了"
        assert "<strong>兜底正文</strong>" in res.content_html
        assert 'class="forum-spoiler"' in res.content_html


@pytest.mark.asyncio
async def test_bangumi_platform_restriction_onebot_only_never_telegram(tmp_path: Path) -> None:
    """严格验证：Bangumi 链接仅在 QQ OneBot (`aiocqhttp`) 平台触发，在 Telegram 平台完全不触发解析。"""
    import main as plugin_pkg

    mocked = MockHttpRouter()
    mocked.get("https://bangumi.tv/group/topic/475273", status=200, body=SAMPLE_GROUP_TOPIC_HTML)
    mocked.get(
        "https://raw.githubusercontent.com/TouhouGO/Chogumi/main/banner.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )
    for u in (
        "https://lain.bgm.tv/pic/user/l/000/55/07/550799.jpg",
        "https://lain.bgm.tv/pic/icon/l/000/00/41/4180.jpg",
        "https://bangumi.tv/img/smiles/tv/01.gif",
        "https://bangumi.tv/img/smiles/tv/41.gif",
        "https://bangumi.tv/img/smiles/tv/83.gif",
    ):
        mocked.get(u, status=200, body=PNG_1X1, headers={"Content-Type": "image/png"})

    class DummyRenderer:
        async def render_custom_template(
            self, tmpl_str: str, tmpl_data: dict[str, Any], return_url: bool = False, **_: Any
        ) -> str:
            p = tmp_path / "rendered_bgm.jpg"
            p.write_bytes(_make_png_bytes(780, 900))
            return str(p)

    ctx = Context(html_renderer=DummyRenderer())
    plugin = plugin_pkg.ForumParserPlugin(
        ctx,
        config={"parse_options": {"cooldown_seconds": 0}},
    )
    plugin._temp_mgr = TempFileManager(tmp_path / "bgm_e2e_temp")
    plugin._http_session = aiohttp.ClientSession(middlewares=[mocked.middleware])
    plugin._ensure_services()

    flt = plugin_pkg.ForumAutoLinkFilter()

    # 1. Telegram 平台收到 Bangumi 链接：过滤器直接拒绝，手动指令提示不支持，且零网络请求发出
    tg_ev = AstrMessageEvent("https://bangumi.tv/group/topic/475273", platform_name="telegram")
    assert flt.filter(tg_ev, {}) is False
    async with aclosing(plugin.on_forum_link_message(tg_ev)) as agen:
        tg_auto_out = [r async for r in agen]
    assert tg_auto_out == []

    async with aclosing(plugin.cmd_parse_forum(tg_ev, "https://bgm.tv/blog/337198")) as agen:
        tg_cmd_out = [r async for r in agen]
    assert len(tg_cmd_out) == 1
    assert tg_cmd_out[0].kind == "plain"
    assert "未识别到受支持的论坛帖子链接" in tg_cmd_out[0].payload
    assert len(mocked.requests) == 0

    # Telegram 收到纯文本 + S1 + Bangumi 混合消息时：仅提取 S1，忽略 Bangumi
    mixed_tg_ev = AstrMessageEvent(
        "https://bangumi.tv/blog/337198 https://stage1st.com/2b/thread-100-1-1.html",
        platform_name="telegram",
    )
    assert flt.filter(mixed_tg_ev, {}) is True
    extracted_tg = extract_forum_links_from_event(mixed_tg_ev, enable_bangumi=False)
    assert len(extracted_tg) == 1 and extracted_tg[0].forum == ForumType.STAGE1ST

    # 2. QQ OneBot (aiocqhttp) 平台收到 Bangumi 链接（含 chii.in QQ JSON 卡片）：正常触发解析并输出合并转发
    qq_card = json.dumps(
        {
            "app": "com.tencent.structmsg",
            "meta": {"news": {"jumpUrl": "https://chii.in/group/topic/475273"}},
        }
    )
    import astrbot.api.message_components as Comp

    qq_ev = AstrMessageEvent(
        "",
        platform_name="aiocqhttp",
        messages=[Comp.Json(data=qq_card)],
    )
    assert flt.filter(qq_ev, {}) is True
    async with aclosing(plugin.on_forum_link_message(qq_ev)) as agen:
        qq_out = [r async for r in agen]
    assert len(qq_out) == 1
    assert qq_out[0].kind == "chain"
    nodes = qq_out[0].payload[0].nodes
    assert len(nodes) == 3  # 摘要 + 渲染长图 + 配图原图
    assert "番组开发" in nodes[0].content[0].text

    await plugin.terminate()


@pytest.mark.asyncio
async def test_bangumi_missing_comment_list_floor_link_raises_and_embed_false_clears_aux() -> None:
    """验证无评论区的 Bangumi 帖子/日志在请求不存在的 #post_ 楼层时抛错（不静默返回主楼），且关闭内嵌时清空辅助外链。"""
    from core.models import ForumParseError

    no_cmt_topic = """
    <!DOCTYPE html><html><body>
      <div id="pageHeader"><h1>无评论话题</h1></div>
      <div id="post_100" class="postTopic"><div class="topic_content">主楼正文</div></div>
    </body></html>
    """
    no_cmt_blog = """
    <!DOCTYPE html><html><body>
      <div id="viewEntry"><h1 class="title">无评论日志</h1></div>
      <div id="entry_content">日志全文</div>
    </body></html>
    """
    parser_dummy = BangumiParser(None)  # type: ignore[arg-type]
    with pytest.raises(ForumParseError):
        parser_dummy._parse_topic_html(
            no_cmt_topic, sub_type="group_topic", tid="1", target_pid="99999"
        )
    with pytest.raises(ForumParseError):
        parser_dummy._parse_blog_html(no_cmt_blog, tid="2", target_pid="99999")

    mocked = MockHttpRouter()
    mocked.get("https://bangumi.tv/blog/337198", status=200, body=SAMPLE_BLOG_HTML)
    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = BangumiParser(session)
        link_blog = parse_forum_url("https://bangumi.tv/blog/337198")
        assert link_blog is not None
        res_no_embed = await parser.parse_thread(link_blog, embed_images=False)
        assert all(rx.emoji_url == "" for rx in res_no_embed.reactions)
        assert all(rs.cover == "" for rs in res_no_embed.related_subjects)


@pytest.mark.asyncio
async def test_bangumi_subject_v0_api_parse_template_and_onebot_forward(tmp_path: Path) -> None:
    """验证通过 Bangumi 官方 API v0 解析作品条目信息（含评分柱状图、媒介自适应收藏状态、Infobox、角色声优、关联作品、Access Token 及专属模板合并转发）。"""
    import main as plugin_pkg
    from core.models import ForumLoginRequiredError, ForumParseError

    subject_payload = {
        "id": 400602,
        "type": 2,
        "platform": "TV",
        "name": "葬送のフリーレン",
        "name_cn": "葬送的芙莉莲",
        "summary": "魔法使芙莉莲与勇者一行击败魔王后踏上旅途。\r\n五十年后再次踏上了解人类的旅程。",
        "date": "2023-09-29",
        "eps": 28,
        "total_episodes": 36,
        "volumes": 0,
        "nsfw": False,
        "series": False,
        "images": {
            "large": "https://lain.bgm.tv/pic/cover/l/13/c5/400602_ZI8Y9.jpg",
            "medium": "https://lain.bgm.tv/r/800/pic/cover/l/13/c5/400602_ZI8Y9.jpg",
            "common": "https://lain.bgm.tv/r/400/pic/cover/l/13/c5/400602_ZI8Y9.jpg",
            "small": "https://lain.bgm.tv/r/200/pic/cover/l/13/c5/400602_ZI8Y9.jpg",
        },
        "meta_tags": ["TV", "奇幻", "漫画改"],
        "tags": [
            {"name": "治愈", "count": 8226},
            {"name": "奇幻", "count": 6543},
            {"name": "MADHouse", "count": 6260},
        ],
        "rating": {
            "rank": 43,
            "total": 37088,
            "score": 8.5,
            "count": {
                "1": 129,
                "2": 37,
                "3": 53,
                "4": 113,
                "5": 365,
                "6": 1125,
                "7": 3809,
                "8": 10796,
                "9": 13104,
                "10": 7557,
            },
        },
        "collection": {
            "wish": 7333,
            "collect": 56607,
            "doing": 11972,
            "on_hold": 2111,
            "dropped": 793,
        },
        "infobox": [
            {"key": "中文名", "value": "葬送的芙莉莲"},
            {
                "key": "别名",
                "value": [{"v": "Frieren: Beyond Journey's End"}, {"v": "Sousou no Frieren"}],
            },
            {"key": "话数", "value": "28"},
            {"key": "导演", "value": "斎藤圭一郎"},
            {"key": "动画制作", "value": "MADHOUSE"},
        ],
    }
    chars_payload = [
        {
            "id": 99999,
            "name": "路人角色",
            "relation": "客串",
            "images": {"grid": "https://lain.bgm.tv/pic/crt/g/guest.jpg"},
            "actors": [],
        },
        {
            "id": 86246,
            "name": "フリーレン",
            "relation": "主角",
            "images": {"grid": "https://lain.bgm.tv/pic/crt/g/frieren.jpg"},
            "actors": [{"id": 7575, "name": "種﨑敦美"}],
        },
    ]
    rels_payload = [
        {
            "id": 459398,
            "name": "公式ガイド",
            "name_cn": "",
            "relation": "其他",
            "images": {"common": "https://lain.bgm.tv/r/400/pic/cover/l/guide.jpg"},
        },
        {
            "id": 515759,
            "name": "葬送のフリーレン 第2期",
            "name_cn": "葬送的芙莉莲 第二季",
            "relation": "续集",
            "images": {"common": "https://lain.bgm.tv/r/400/pic/cover/l/s2.jpg"},
        },
    ]

    mocked = MockHttpRouter()
    mocked.get("https://api.bgm.tv/v0/subjects/400602", status=200, payload=subject_payload)
    mocked.get(
        "https://api.bgm.tv/v0/subjects/400602/characters", status=200, payload=chars_payload
    )
    mocked.get("https://api.bgm.tv/v0/subjects/400602/subjects", status=200, payload=rels_payload)
    for img_u in (
        "https://lain.bgm.tv/pic/cover/l/13/c5/400602_ZI8Y9.jpg",
        "https://lain.bgm.tv/pic/crt/g/frieren.jpg",
        "https://lain.bgm.tv/pic/crt/g/guest.jpg",
        "https://lain.bgm.tv/r/400/pic/cover/l/s2.jpg",
        "https://lain.bgm.tv/r/400/pic/cover/l/guide.jpg",
    ):
        mocked.get(img_u, status=200, body=PNG_1X1, headers={"Content-Type": "image/png"})

    captured_tmpls: list[tuple[str, dict[str, Any]]] = []

    class CapturingSubjectRenderer:
        async def render_custom_template(
            self, tmpl_str: str, tmpl_data: dict[str, Any], return_url: bool = False, **_: Any
        ) -> str:
            captured_tmpls.append((tmpl_str, tmpl_data))
            out_p = tmp_path / "bgm_subject_card.jpg"
            out_p.write_bytes(_make_png_bytes(780, 1350))
            return str(out_p)

    ctx = Context(html_renderer=CapturingSubjectRenderer())
    plugin = plugin_pkg.ForumParserPlugin(
        ctx,
        config={
            "parse_options": {"cooldown_seconds": 0},
            "bangumi": {"enabled": True, "parse_subject": True, "access_token": "bgm_pat_demo123"},
        },
    )
    plugin._temp_mgr = TempFileManager(tmp_path / "bgm_subj_e2e")
    plugin._http_session = aiohttp.ClientSession(middlewares=[mocked.middleware])
    plugin._ensure_services()

    # 1. Telegram 平台严格不触发 Bangumi 条目链接
    tg_ev = AstrMessageEvent("https://bgm.tv/subject/400602", platform_name="telegram")
    assert plugin_pkg.ForumAutoLinkFilter().filter(tg_ev, {}) is False
    async with aclosing(plugin.on_forum_link_message(tg_ev)) as agen_tg:
        assert [r async for r in agen_tg] == []

    # 2. QQ OneBot 平台触发解析：自动携带 Bearer Token、选用 bangumi_subject_card.html，并单次复用封面原图
    qq_ev = AstrMessageEvent("推荐这部番 https://bgm.tv/subject/400602", platform_name="aiocqhttp")
    async with aclosing(plugin.on_forum_link_message(qq_ev)) as agen_qq:
        qq_res = [r async for r in agen_qq]

    assert len(qq_res) == 1
    assert qq_res[0].kind == "chain"
    nodes = qq_res[0].payload[0].nodes
    assert len(nodes) == 3
    assert "[动画 · TV] 葬送的芙莉莲 (葬送のフリーレン)" in nodes[0].content[0].text
    assert "⭐ 8.5 (Rank #43 · 37088人评)" in nodes[0].content[0].text
    assert "首播日期：2023-09-29" in nodes[0].content[0].text
    assert "28 话" in nodes[0].content[0].text
    assert nodes[1].name == "Bangumi · 动画条目"
    assert nodes[2].name == "条目高清封面"

    # 验证渲染模板命中了 bangumi_subject_card.html 且各项结构化字段排序/去重正确
    subj_tmpl = load_bangumi_subject_card_template()
    assert len(captured_tmpls) == 1
    assert captured_tmpls[0][0] == subj_tmpl
    sm_data = captured_tmpls[0][1]["subject_meta"]
    assert sm_data["air_date"] == "2023-09-29"
    assert sm_data["date_label"] == "首播日期"
    assert sm_data["rating_score"] == "8.5"
    assert sm_data["rating_label"] == "神作"
    assert len(sm_data["rating_bars"]) == 10
    assert sm_data["rating_bars"][1]["score"] == 9 and sm_data["rating_bars"][1]["pct"] == 100.0
    # 主角优先排在客串前，续集优先排在其他前
    assert sm_data["characters"][0]["name"] == "フリーレン"
    assert sm_data["characters"][0]["cv"] == "種﨑敦美"
    assert captured_tmpls[0][1]["related_subjects"][0]["relation"] == "续集"
    # 标签中奇幻与 meta_tags 去重不重复出现
    tag_names = [t["name"] for t in sm_data["tags"]]
    assert tag_names.count("奇幻") == 1
    # 主封面仅发起 1 次 GET 请求（卡片与合并转发复用 TempScope 本地文件），且 API 请求带上了 Bearer Token
    cover_gets = [r for r in mocked.requests if "400602_ZI8Y9.jpg" in r[1]]
    assert len(cover_gets) == 1
    api_gets = [r for r in mocked.requests if r[1] == "https://api.bgm.tv/v0/subjects/400602"]
    assert api_gets[0][2].get("Authorization") == "Bearer bgm_pat_demo123"

    # 3. 关闭 parse_subject 时不再解析 /subject/，但小组话题不受影响
    plugin.config["bangumi"]["parse_subject"] = False
    async with aclosing(plugin.on_forum_link_message(qq_ev)) as agen_disabled:
        assert [r async for r in agen_disabled] == []

    # 4. 验证书籍条目（收藏动词自适应“读”）与 404 / 过期 Token 报错回退
    mocked2 = MockHttpRouter()
    mocked2.get(
        "https://api.bgm.tv/v0/subjects/1001",
        status=200,
        payload={
            "id": 1001,
            "type": 1,
            "platform": "漫画",
            "name": "テスト漫画",
            "name_cn": "测试漫画",
            "volumes": 12,
            "eps": 108,
            "collection": {"wish": 50, "collect": 200, "doing": 30},
        },
    )
    mocked2.get("https://api.bgm.tv/v0/subjects/1001/characters", status=200, payload=[])
    mocked2.get("https://api.bgm.tv/v0/subjects/1001/subjects", status=200, payload=[])
    mocked2.get(
        "https://api.bgm.tv/v0/subjects/9999999",
        status=404,
        payload={"title": "Not Found", "description": "resource can't be found"},
    )
    mocked2.get("https://api.bgm.tv/v0/subjects/9999999/characters", status=404, payload={})
    mocked2.get("https://api.bgm.tv/v0/subjects/9999999/subjects", status=404, payload={})
    # 模拟过期 Token 401 且无令牌重试受限条目 404 -> 抛出 ForumLoginRequiredError
    mocked2.get(
        "https://api.bgm.tv/v0/subjects/88888", status=401, payload={"title": "Unauthorized"}
    )
    mocked2.get("https://api.bgm.tv/v0/subjects/88888/characters", status=401, payload={})
    mocked2.get("https://api.bgm.tv/v0/subjects/88888/subjects", status=401, payload={})
    mocked2.get("https://api.bgm.tv/v0/subjects/88888", status=404, payload={"title": "Not Found"})
    mocked2.get("https://api.bgm.tv/v0/subjects/88888/characters", status=404, payload={})
    mocked2.get("https://api.bgm.tv/v0/subjects/88888/subjects", status=404, payload={})

    async with aiohttp.ClientSession(middlewares=[mocked2.middleware]) as sess2:
        p_book = BangumiParser(sess2)
        lk_book = parse_forum_url("https://chii.in/subject/1001")
        assert lk_book is not None
        book_res = await p_book.parse_thread(lk_book, embed_images=False)
        assert book_res.subject_meta is not None
        assert book_res.subject_meta.type_name == "书籍"
        assert book_res.subject_meta.eps_label == "12 卷 · 108 话"
        assert book_res.subject_meta.collections == [("想读", 50), ("读过", 200), ("在读", 30)]

        lk_404 = parse_forum_url("https://bangumi.tv/subject/9999999")
        assert lk_404 is not None
        with pytest.raises(ForumParseError) as e_404:
            await p_book.parse_thread(lk_404, embed_images=False)
        assert "access_token" in str(e_404.value)

        p_bad_tok = BangumiParser(sess2, config={"access_token": "expired_tok"})
        lk_nsfw = parse_forum_url("https://bangumi.tv/subject/88888")
        assert lk_nsfw is not None
        with pytest.raises(ForumLoginRequiredError):
            await p_bad_tok.parse_thread(lk_nsfw, embed_images=False)

    await plugin.terminate()


async def test_bangumi_subject_date_semantics_across_categories(tmp_path: Path) -> None:
    """验证各类型 Bangumi 条目的日期取值优先级与语义标签（如连载漫画取开始日为连载开始日、TV动画为首播日期、剧场版/电影为上映日期、游戏为发行日期等）。"""
    import main as plugin_pkg

    cases: list[tuple[int, dict[str, Any], str, str]] = [
        # 1. 连载漫画（subject/450713 真实结构：顶层 date 为第1卷发售日 2023-07-22，Infobox 含开始 2023-01-31 -> 取连载开始日 2023-01-31）
        (
            450713,
            {
                "id": 450713,
                "type": 1,
                "platform": "漫画",
                "series": True,
                "name": "RTA走者はゲーム世界から帰れない",
                "name_cn": "RTA玩家无法从游戏世界中回来",
                "date": "2023-07-22",
                "rating": {"rank": 6522, "total": 31, "score": 6.8, "count": {}},
                "infobox": [
                    {"key": "出版社", "value": "KADOKAWA"},
                    {"key": "发售日", "value": "2023-07-22"},
                    {"key": "开始", "value": "2023-01-31(创刊号)"},
                ],
            },
            "连载开始日",
            "2023-01-31",
        ),
        # 2. 单行本/短篇书籍（无连载开始字段，仅有发售日 -> 发售日）
        (
            342254,
            {
                "id": 342254,
                "type": 1,
                "platform": "漫画",
                "series": False,
                "name": "ルックバック",
                "name_cn": "蓦然回首",
                "date": "2021-09-03",
                "infobox": [{"key": "发售日", "value": "2021-09-03"}],
            },
            "发售日",
            "2021-09-03",
        ),
        # 3. TV 动画（subject/624085 -> 首播日期）
        (
            624085,
            {
                "id": 624085,
                "type": 2,
                "platform": "TV",
                "series": False,
                "name": "凶乱令嬢ニア・リストン",
                "name_cn": "乱世千金倪亚‧利斯顿",
                "date": "2026-10-06",
                "eps": 25,
                "infobox": [{"key": "放送开始", "value": "2026年10月6日"}],
            },
            "首播日期",
            "2026-10-06",
        ),
        # 4. 剧场版动画（-> 上映日期）
        (
            160209,
            {
                "id": 160209,
                "type": 2,
                "platform": "剧场版",
                "name": "君の名は。",
                "name_cn": "你的名字。",
                "date": "2016-08-26",
                "infobox": [{"key": "上映年度", "value": "2016年8月26日"}],
            },
            "上映日期",
            "2016-08-26",
        ),
        # 5. OVA 动画（无放送开始 -> 发售日）
        (
            493,
            {
                "id": 493,
                "type": 2,
                "platform": "OVA",
                "name": "HELLSING OVA",
                "date": "",
                "infobox": [{"key": "发售日", "value": "2006年2月10日"}],
            },
            "发售日",
            "2006-02-10",
        ),
        # 6. 音乐专辑（type=3 -> 发售日期）
        (
            258310,
            {
                "id": 258310,
                "type": 3,
                "platform": "",
                "name": "Bahia",
                "date": "1996-07-24",
                "infobox": [{"key": "发售日期", "value": "1996-07-24"}],
            },
            "发售日期",
            "1996-07-24",
        ),
        # 7. 游戏（type=4 -> 发行日期）
        (
            60004,
            {
                "id": 60004,
                "type": 4,
                "platform": "游戏",
                "name": "Portal",
                "date": "2007-10-10",
                "infobox": [{"key": "发行日期", "value": "2007年10月10日"}],
            },
            "发行日期",
            "2007-10-10",
        ),
        # 8. 三次元电视剧（type=6 日剧 -> 首播日期）
        (
            1346,
            {
                "id": 1346,
                "type": 6,
                "platform": "日剧",
                "name": "コード・ブルー",
                "date": "2008-07-03",
                "infobox": [{"key": "开始", "value": "2008年7月3日"}],
            },
            "首播日期",
            "2008-07-03",
        ),
        # 9. 三次元电影（type=6 电影 -> 上映日期）
        (
            60006,
            {
                "id": 60006,
                "type": 6,
                "platform": "电影",
                "name": "Oppenheimer",
                "name_cn": "奥本海默",
                "date": "2023-07-21",
                "infobox": [{"key": "上映日期", "value": "2023-07-21"}],
            },
            "上映日期",
            "2023-07-21",
        ),
    ]

    mocked = MockHttpRouter()
    for sid, payload, _, _ in cases:
        mocked.get(f"https://api.bgm.tv/v0/subjects/{sid}", status=200, payload=payload)
        mocked.get(f"https://api.bgm.tv/v0/subjects/{sid}/characters", status=200, payload=[])
        mocked.get(f"https://api.bgm.tv/v0/subjects/{sid}/subjects", status=200, payload=[])

    class DummySubjectRenderer:
        async def render_custom_template(
            self, tmpl_str: str, tmpl_data: dict[str, Any], return_url: bool = False, **_: Any
        ) -> str:
            out_p = tmp_path / f"subj_{tmpl_data['tid']}.jpg"
            out_p.write_bytes(_make_png_bytes(780, 900))
            return str(out_p)

    ctx = Context(html_renderer=DummySubjectRenderer())
    plugin = plugin_pkg.ForumParserPlugin(
        ctx,
        config={
            "parse_options": {"cooldown_seconds": 0},
            "bangumi": {"enabled": True, "parse_subject": True},
        },
    )
    plugin._temp_mgr = TempFileManager(tmp_path / "bgm_date_semantics")
    plugin._http_session = aiohttp.ClientSession(middlewares=[mocked.middleware])
    plugin._ensure_services()

    for sid, _, expected_label, expected_date in cases:
        ev = AstrMessageEvent(f"https://bangumi.tv/subject/{sid}", platform_name="aiocqhttp")
        async with aclosing(plugin.on_forum_link_message(ev)) as agen:
            res = [r async for r in agen]
        assert len(res) == 1
        summary_txt = res[0].payload[0].nodes[0].content[0].text
        assert f"{expected_label}：{expected_date}" in summary_txt
        assert f"  |  日期：{expected_date}" not in summary_txt
        if sid == 450713:
            assert "2023-07-22" not in summary_txt

    await plugin.terminate()
