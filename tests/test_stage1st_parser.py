from __future__ import annotations

import aiohttp
import pytest
from conftest import MockHttpRouter

from core.models import ForumLink, ForumType
from core.parsers.stage1st import Stage1stParser

PNG_1X1 = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

SAMPLE_S1_NORMAL_HTML = """
<!DOCTYPE html>
<html>
<body>
  <div id="pt">
    <div class="z">
      <a href="forum.php">论坛</a> <em>&rsaquo;</em>
      <a href="forum-75-1.html">卓明谷</a> <em>&rsaquo;</em>
      <a href="thread-2200001-1-1.html">测试主题</a>
    </div>
  </div>
  <div id="postlist">
    <table>
      <tr>
        <td class="pls">
          <div class="hm ptn">
            <span class="xg1">查看:</span> <span class="xi1">12580</span>
            <span class="pipe">|</span>
            <span class="xg1">回复:</span> <span class="xi1">89</span>
          </div>
        </td>
        <td class="plc">
          <h1 class="ts">
            <a href="forum.php?mod=forumdisplay&fid=75&filter=typeid&typeid=312">[欢乐]</a>
            <span id="thread_subject">Stage1st 正常主楼解析与反白附件测试</span>
          </h1>
        </td>
      </tr>
    </table>
    <div id="post_66000001">
      <table>
        <tr>
          <td class="pls">
            <div class="avatar"><img src="https://avatar.saraba1st.com/test_avatar.jpg" /></div>
            <p><em><a href="home.php?mod=spacecp&ac=usergroup&gid=30">圣者</a></em></p>
          </td>
          <td class="plc">
            <div class="pi">
              <strong><a id="postnum66000001">楼主</a></strong>
              <div class="authi">
                <a href="space-uid-458227.html" class="xw1">测试坛友</a>
                <em id="authorposton66000001">发表于 <span title="2026-11-17 18:30:00">半小时前</span></em>
              </div>
            </div>
            <div class="pcb">
              <div class="t_fsz">
                <table><tr><td class="t_f" id="postmessage_66000001">
                  <i class="pstatus"> 本帖最后由 测试坛友 于 2026-11-17 18:35 编辑 </i><br />
                  这是主楼第一段可见正文。<font class="jammer">这段防复制干扰码必须被清除12345</font>
                  <span style="display:none">隐藏干扰码abcdef</span><br />
                  剧透反白测试：<font color="LemonChiffon">凶手其实是管家！</font><br />
                  <img id="aimg_999" aid="999" src="static/image/common/none.gif" zoomfile="https://img.saraba1st.com/forum/202611/17/pic1.png" />
                </td></tr></table>
              </div>
              <dl id="ratelog_66000001">
                <dd>
                  <table class="ratl">
                    <tbody>
                      <tr>
                        <th><span>3</span> 人参与</th>
                        <th>战斗力 <i><span>+5</span></i></th>
                      </tr>
                    </tbody>
                    <tbody class="ratl_l">
                      <tr>
                        <td><a href="space-uid-100.html">路人甲</a></td>
                        <td>+2</td>
                        <td>欢乐多</td>
                      </tr>
                    </tbody>
                  </table>
                </dd>
              </dl>
            </div>
          </td>
        </tr>
      </table>
    </div>
  </div>
</body>
</html>
"""

SAMPLE_S1_MODERATED_HTML = """
<!DOCTYPE html>
<html>
<body>
  <div id="messagetext" class="alert_info">
    <p>内容审核中，即将开放</p>
  </div>
</body>
</html>
"""

SAMPLE_S1_BANNED_AUTHOR_HTML = """
<!DOCTYPE html>
<html>
<body>
  <div id="pt"><div class="z"><a href="forum-4-1.html">游戏论坛</a></div></div>
  <div id="postlist">
    <h1 class="ts"><span id="thread_subject">被禁言作者的主楼标题</span></h1>
    <div id="post_66000099">
      <div class="pi">
        <strong><a id="postnum66000099">楼主</a></strong>
        <div class="authi"><a href="space-uid-555555.html" class="xw1">小黑屋坛友</a></div>
      </div>
      <div class="plhin">
        <div class="pcb"><div class="locked">提示: <em>作者被禁止或删除 内容自动屏蔽</em></div></div>
      </div>
    </div>
  </div>
</body>
</html>
"""


@pytest.mark.asyncio
async def test_s1_normal_thread_parse() -> None:
    link = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2200001",
        original_url="https://stage1st.com/2b/thread-2200001-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2200001-1-1.html",
    )

    mocked = MockHttpRouter()
    mocked.get(
        "https://stage1st.com/2b/thread-2200001-1-1.html",
        status=200,
        body=SAMPLE_S1_NORMAL_HTML.encode("utf-8"),
        headers={"Content-Type": "text/html; charset=utf-8"},
    )
    # 即使旧帖 HTML 中残留了 saraba1st.com 图床与头像地址，也会自动重写到 stage1st.com 请求
    mocked.get(
        "https://img.stage1st.com/forum/202611/17/pic1.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )
    mocked.get(
        "https://avatar.stage1st.com/test_avatar.jpg",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = Stage1stParser(session, config={"enabled": True})
        res = await parser.parse_thread(link)

    assert res.title == "Stage1st 正常主楼解析与反白附件测试"
    assert res.category == "欢乐"
    assert res.forum_name == "卓明谷"
    assert res.author == "测试坛友"
    assert res.author_id == "458227"
    assert res.author_group == "圣者"
    assert res.created_at == "2026-11-17 18:30:00"
    assert res.views == 12580
    assert res.replies == 89
    assert res.is_unblocked_invisible is False
    # 防复制干扰码已被完全清除
    assert "干扰码" not in res.content_html
    # 反白文字被转为可见的 forum-spoiler
    assert "forum-spoiler" in res.content_html
    assert "凶手其实是管家" in res.content_html
    # 懒加载 zoomfile 图片被预下载并内联为 data:image/png;base64
    assert "data:image/png;base64," in res.content_html
    # 评分表提取正常
    assert len(res.rates) == 1
    assert res.rates[0].user == "路人甲"
    assert res.rates[0].score == "+2"


@pytest.mark.asyncio
async def test_s1_moderated_invisible_thread_unblock_via_app_api() -> None:
    """测试“内容审核中，即将开放”不可见帖自动登录 S1 App 接口获取主楼。"""
    kv_store: dict[str, object] = {}

    async def kv_get(k: str, default: object = None) -> object:
        return kv_store.get(k, default)

    async def kv_set(k: str, val: object) -> None:
        kv_store[k] = val

    link = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2200002",
        original_url="https://stage1st.com/2b/thread-2200002-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2200002-1-1.html",
    )

    mocked = MockHttpRouter()
    # 移动端网页登录
    mocked.post(
        "https://stage1st.com/2b/api/mobile/index.php?version=4&module=login&loginsubmit=yes&loginfield=auto&cookietime=2592000",
        status=200,
        body='{"Message":{"messageval":"login_succeed"}}',
        headers={"Set-Cookie": "B7Y9_2132_auth=fakeauth; Path=/"},
    )
    # 网页返回“内容审核中，即将开放”
    mocked.get(
        "https://stage1st.com/2b/thread-2200002-1-1.html",
        status=200,
        body=SAMPLE_S1_MODERATED_HTML.encode("utf-8"),
    )
    # S1 官方 App 接口登录
    mocked.post(
        "https://app.stage1st.com/2b/api/app/user/login",
        status=200,
        payload={
            "code": 200,
            "success": True,
            "data": {"uid": "12345", "sid": "fresh_sid_token_001", "username": "s1user"},
        },
    )
    # S1 App /thread 主题元信息
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={
            "code": 200,
            "data": {
                "tid": 2200002,
                "fid": 75,
                "fname": "外野",
                "type": "数码",
                "subject": "审核中的新帖标题",
                "views": 42,
                "replies": 3,
                "pid": 66000050,
            },
        },
    )
    # S1 App /thread/page 第一页楼层列表
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "data": {
                "pageNo": 1,
                "pageSize": 40,
                "totalCount": 4,
                "list": [
                    {
                        "pid": 66000050,
                        "position": 1,
                        "author": "发帖楼主",
                        "authorid": 88888,
                        "grouptitle": "大贤者",
                        "dateline": 1763376000,
                        "message": "<p>这是通过官方 App 接口成功拿到的审核中主楼完整正文！</p>",
                    }
                ],
            },
        },
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = Stage1stParser(
            session,
            config={
                "enabled": True,
                "username": "s1user",
                "password": "s1password",
                "question_id": 1,
                "answer": "mom",
                "enable_invisible_parse": True,
            },
            kv_getter=kv_get,
            kv_setter=kv_set,
        )
        res = await parser.parse_thread(link, embed_images=False)

    assert res.is_unblocked_invisible is True
    assert "审核" in res.invisible_reason
    assert res.title == "审核中的新帖标题"
    assert res.forum_name == "外野"
    assert res.category == "数码"
    assert res.author == "发帖楼主"
    assert "通过官方 App 接口成功拿到" in res.content_html
    assert kv_store.get("s1_app_sid") == "fresh_sid_token_001"


@pytest.mark.asyncio
async def test_s1_banned_author_and_expired_sid_auto_relogin() -> None:
    """测试“作者被禁止或删除 内容自动屏蔽”以及旧 sid 501 失效自动重登重试。"""
    kv_store: dict[str, object] = {
        "s1_app_sid": "expired_old_sid",
        "s1_app_username": "s1user",
        "s1_web_cookies": {"B7Y9_2132_auth": "ok"},
        "s1_web_username": "s1user",
    }

    async def kv_get(k: str, default: object = None) -> object:
        return kv_store.get(k, default)

    async def kv_set(k: str, val: object) -> None:
        kv_store[k] = val

    link = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2200099",
        original_url="https://stage1st.com/2b/thread-2200099-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2200099-1-1.html",
    )

    mocked = MockHttpRouter()
    mocked.get(
        "https://stage1st.com/2b/thread-2200099-1-1.html",
        status=200,
        body=SAMPLE_S1_BANNED_AUTHOR_HTML.encode("utf-8"),
    )
    # 第一次使用旧 sid 返回 501 登录失效
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={"code": 501, "message": "请重新登录"},
    )
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={"code": 501, "message": "请重新登录"},
    )
    # 自动触发重登
    mocked.post(
        "https://app.stage1st.com/2b/api/app/user/login",
        status=200,
        payload={"code": 200, "data": {"sid": "renewed_sid_999"}},
    )
    # 重试成功
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={"code": 200, "data": {"tid": 2200099, "subject": "被禁言作者的主楼标题"}},
    )
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "data": {
                "list": [
                    {
                        "pid": 66000099,
                        "position": 1,
                        "author": "小黑屋坛友",
                        "authorid": 555555,
                        "dateline": 1763376100,
                        "message": "被塞抹布前的真实主楼发言内容！",
                    }
                ]
            },
        },
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = Stage1stParser(
            session,
            config={
                "enabled": True,
                "username": "s1user",
                "password": "s1password",
                "enable_invisible_parse": True,
            },
            kv_getter=kv_get,
            kv_setter=kv_set,
        )
        res = await parser.parse_thread(link, embed_images=False)

    assert res.is_unblocked_invisible is True
    assert "禁言" in res.invisible_reason or "屏蔽" in res.invisible_reason
    assert "被塞抹布前的真实主楼发言内容" in res.content_html
    assert kv_store["s1_app_sid"] == "renewed_sid_999"


@pytest.mark.asyncio
async def test_s1_cross_border_timeout_retry_and_app_permission_error() -> None:
    """验证跨境连接 TimeoutError 自动换新连接重试、网页全挂时并发走 App 兜底不误标徽章，以及权限不足清晰报错。"""

    from core.models import ForumParseError

    kv_store: dict[str, object] = {
        "s1_app_sid": "valid_sid",
        "s1_app_username": "s1user",
        "s1_web_cookies": {"B7Y9_2132_auth": "ok"},
        "s1_web_username": "s1user",
    }

    async def kv_get(k: str, default: object = None) -> object:
        return kv_store.get(k, default)

    async def kv_set(k: str, val: object) -> None:
        kv_store[k] = val

    # 场景 1：网页端连续两次超时，App 接口第 1 次抖动超时、第 2 次换新连接 (Connection: close) 重试成功
    link1 = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2136103",
        original_url="https://stage1st.com/2b/thread-2136103-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2136103-1-1.html",
    )
    mocked1 = MockHttpRouter()
    mocked1.get("https://stage1st.com/2b/thread-2136103-1-1.html", exc=TimeoutError())
    mocked1.get("https://stage1st.com/2b/thread-2136103-1-1.html", exc=TimeoutError())
    mocked1.post("https://app.stage1st.com/2b/api/app/thread", exc=TimeoutError())
    mocked1.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={
            "code": 200,
            "data": {"tid": 2136103, "subject": "跨境容灾测试帖", "fname": "漫区"},
        },
    )
    mocked1.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "data": {
                "list": [
                    {
                        "pid": 1,
                        "position": 1,
                        "author": "漫区楼主",
                        "authorid": 1001,
                        "dateline": 1763376200,
                        "message": "<p>跨境重试后成功拿回的主楼内容</p>",
                    }
                ]
            },
        },
    )

    async with aiohttp.ClientSession(middlewares=[mocked1.middleware]) as session:
        parser = Stage1stParser(
            session,
            config={"enabled": True, "username": "s1user", "password": "s1password"},
            kv_getter=kv_get,
            kv_setter=kv_set,
        )
        res1 = await parser.parse_thread(link1, embed_images=False)

    assert res1.title == "跨境容灾测试帖"
    assert "跨境重试后成功拿回" in res1.content_html
    # 纯网页超时走 App 容灾恢复的正常帖，不应误标为“不可见内容”
    assert res1.is_unblocked_invisible is False
    # 验证第 2 次重试请求自动带上了 Connection: close 强制换新连接
    web_reqs = [r for r in mocked1.requests if "thread-2136103" in r[1]]
    assert len(web_reqs) == 2
    assert web_reqs[1][2].get("Connection") == "close"

    # 场景 2：不可见帖且 App 接口返回明确业务权限限制（如阅读权限不足），报错应清晰包含 App 返回原因
    link2 = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2200999",
        original_url="https://stage1st.com/2b/thread-2200999-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2200999-1-1.html",
    )
    mocked2 = MockHttpRouter()
    mocked2.get(
        "https://stage1st.com/2b/thread-2200999-1-1.html",
        status=200,
        body=SAMPLE_S1_MODERATED_HTML.encode("utf-8"),
    )
    mocked2.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={"code": 403, "message": "本帖要求阅读权限高于 100"},
    )
    mocked2.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={"code": 403, "message": "本帖要求阅读权限高于 100"},
    )

    async with aiohttp.ClientSession(middlewares=[mocked2.middleware]) as session:
        parser2 = Stage1stParser(
            session,
            config={"enabled": True, "username": "s1user", "password": "s1password"},
            kv_getter=kv_get,
            kv_setter=kv_set,
        )
        with pytest.raises(ForumParseError) as exc_info:
            await parser2.parse_thread(link2, embed_images=False)
        assert "本帖要求阅读权限高于 100" in str(exc_info.value)


@pytest.mark.asyncio
async def test_s1_specific_floor_findpost_parse_and_invisible_floor_unblock() -> None:
    """验证带 pid 的指定楼层链接仅解析对应楼层（不解析主楼），且支持解锁被禁言的指定楼层并正确渲染楼层标签。"""
    from core.renderer import build_template_payload
    from core.url_extractor import parse_forum_url

    floor_page_html = """
    <html><body>
      <div id="pt"><div class="z"><a href="forum-6-1.html">动漫论坛</a></div></div>
      <div id="postlist">
        <h1 class="ts"><span id="thread_subject">野生的最终BOSS出现了！ TV动画化</span></h1>
        <div id="post_70514001">
          <div class="pi"><strong><a id="postnum70514001"><em>201</em><sup>#</sup></a></strong>
            <div class="authi"><a href="space-uid-111.html" class="xw1">路人层主</a></div>
          </div>
          <td id="postmessage_70514001">这是同一页上的其他楼层，绝不能误解析这一层！</td>
        </div>
        <div id="post_70514830">
          <td class="pls"><p><em><a href="home.php?mod=spacecp&ac=usergroup&gid=54">婆罗门</a></em></p></td>
          <div class="pi">
            <strong><a id="postnum70514830"><em>239</em><sup>#</sup></a></strong>
            <div class="pti"><div class="authi">
              <a href="space-uid-36160.html" class="xw1">eilot</a>
              <em id="authorposton70514830">发表于 2026-11-16 00:32</em>
            </div></div>
          </div>
          <td id="postmessage_70514830">
            <div class="quote"><blockquote>引用前一层讨论</blockquote></div>
            这是 239 楼指定楼层的正文，<font color="LemonChiffon">反白剧透内容</font>
          </td>
        </div>
      </div>
    </body></html>
    """

    link = parse_forum_url(
        "https://stage1st.com/2b/forum.php?mod=redirect&goto=findpost&ptid=2196337&pid=70514830"
    )
    assert link is not None

    mocked = MockHttpRouter()
    mocked.get(
        "https://stage1st.com/2b/forum.php?mod=redirect&goto=findpost&ptid=2196337&pid=70514830",
        status=200,
        body=floor_page_html.encode("utf-8"),
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as session:
        parser = Stage1stParser(session, config={"enabled": True})
        res = await parser.parse_thread(link, embed_images=False)

    assert res.tid == "2196337"
    assert res.pid == "70514830"
    assert res.is_main_post is False
    assert res.floor_label == "239楼"
    assert res.display_floor_badge == "239楼"
    assert res.author == "eilot"
    assert res.author_id == "36160"
    assert res.author_group == "婆罗门"
    assert "239 楼指定楼层的正文" in res.content_html
    assert "绝不能误解析这一层" not in res.content_html
    assert "forum-spoiler" in res.content_html

    tmpl_data, _ = build_template_payload(res)
    assert tmpl_data["floor_badge"] == "239楼"
    assert tmpl_data["is_main_post"] is False
    assert tmpl_data["pid"] == "70514830"

    # 验证当指定楼层被禁言屏蔽时，App 接口精准解锁该 pid 楼层（不误返回 1L 主楼）
    blocked_floor_html = """
    <html><body>
      <div id="postlist">
        <h1 class="ts"><span id="thread_subject">测试禁言楼层解锁</span></h1>
        <div id="post_70514830">
          <div class="pi"><strong><a id="postnum70514830"><em>88</em><sup>#</sup></a></strong>
            <div class="authi"><a href="space-uid-36160.html" class="xw1">被塞抹布层主</a></div>
          </div>
          <div class="plhin"><div class="pcb"><div class="locked">提示: <em>作者被禁止或删除 内容自动屏蔽</em></div></div></div>
        </div>
      </div>
    </body></html>
    """
    link_banned_floor = parse_forum_url(
        "https://stage1st.com/2b/thread-2196337-3-1.html#pid70514830"
    )
    assert link_banned_floor is not None

    mocked_b = MockHttpRouter()
    mocked_b.get(
        "https://stage1st.com/2b/thread-2196337-3-1.html",
        status=200,
        body=blocked_floor_html.encode("utf-8"),
    )
    mocked_b.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={
            "code": 200,
            "data": {"tid": 2196337, "authorid": 999, "subject": "测试禁言楼层解锁"},
        },
    )
    mocked_b.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "data": {
                "pageNo": 3,
                "pageSize": 40,
                "totalCount": 90,
                "list": [
                    {
                        "pid": 70514800,
                        "position": 81,
                        "author": "其他人",
                        "message": "81楼无关内容",
                    },
                    {
                        "pid": 70514830,
                        "position": 88,
                        "author": "被塞抹布层主",
                        "authorid": 36160,
                        "dateline": 1763376300,
                        "message": "成功解锁出的第 88 楼被禁言回复原文！",
                    },
                ],
            },
        },
    )

    async with aiohttp.ClientSession(middlewares=[mocked_b.middleware]) as session:
        parser_b = Stage1stParser(
            session,
            config={
                "enabled": True,
                "app_sid": "preset_sid",
                "enable_invisible_parse": True,
            },
        )
        res_b = await parser_b.parse_thread(link_banned_floor, embed_images=False)

    assert res_b.is_main_post is False
    assert res_b.floor_label == "88楼"
    assert res_b.is_unblocked_invisible is True
    assert "第 88 楼被禁言回复原文" in res_b.content_html
    assert "81楼无关内容" not in res_b.content_html


@pytest.mark.asyncio
async def test_s1_invite_auth_deleted_rejected_and_two_step_login_heals_403() -> None:
    """回归测试：
    1. 历史缓存中误存的 `B7Y9_2f85_invite_auth=deleted` 会被识别为无效态并清除；
    2. 登录流程先 GET 预取 saltkey 与 formhash，再 POST 提交；仅带 `invite_auth=deleted` 的失败响应不会被误判登录成功；
    3. 页面出现 `attach_nopermission` 或站内附件图首次返回 403 时，自动刷新登录并用新 Cookie 成功拉取附件图。
    """
    kv_store: dict[str, object] = {
        "s1_web_cookies": {"B7Y9_2f85_invite_auth": "deleted", "B7Y9_2f85_saltkey": "stale"},
        "s1_web_username": "s1user",
    }

    async def kv_get(k: str, default: object = None) -> object:
        return kv_store.get(k, default)

    async def kv_set(k: str, val: object) -> None:
        kv_store[k] = val

    mocked = MockHttpRouter()
    # 第一轮校验：验证登录失败仅返回 invite_auth=deleted 时绝不误判为登录成功
    mocked.get(
        "https://stage1st.com/2b/api/mobile/index.php?version=4&module=login",
        status=200,
        payload={"Variables": {"formhash": "fh_bad"}},
        headers={"Set-Cookie": "B7Y9_2f85_saltkey=s0"},
    )
    mocked.post(
        "https://stage1st.com/2b/api/mobile/index.php?version=4&module=login&loginsubmit=yes&loginfield=auto&cookietime=2592000",
        status=200,
        body='{"Message":{"messageval":"login_invalid"}}',
        headers={"Set-Cookie": "B7Y9_2f85_invite_auth=deleted; Max-Age=0"},
    )
    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as sess:
        p_bad = Stage1stParser(
            sess,
            config={"enabled": True, "username": "s1user", "password": "wrong"},
            kv_getter=kv_get,
            kv_setter=kv_set,
        )
        # _get_web_cookies 应主动作废历史只有 invite_auth=deleted 的假阳性缓存
        assert await p_bad._get_web_cookies() == {}
        assert kv_store["s1_web_cookies"] == {}
        assert await p_bad._login_web_session() == {}

    # 第二轮校验：真实两步登录成功 -> attach_nopermission 页面重取 + img.stage1st.com 携带 Cookie 200 内联成功
    link = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2294225",
        original_url="https://stage1st.com/2b/thread-2294225-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2294225-1-1.html",
    )
    kv_good: dict[str, object] = {
        "s1_web_cookies": {"B7Y9_2f85_auth": "expired_token", "B7Y9_2f85_saltkey": "old_salt"},
        "s1_web_username": "s1user",
    }

    async def kv_get_g(k: str, default: object = None) -> object:
        return kv_good.get(k, default)

    async def kv_set_g(k: str, val: object) -> None:
        kv_good[k] = val

    mocked2 = MockHttpRouter()
    guest_html = """
    <html><body>
      <div id="postlist">
        <h1 class="ts"><span id="thread_subject">盒马帖子</span></h1>
        <div id="post_70521258">
          <div class="pi"><strong><a id="postnum70521258">楼主</a></strong>
            <div class="authi"><a href="space-uid-1.html" class="xw1">lymm2003</a></div>
          </div>
          <td id="postmessage_70521258">正文文本</td>
          <div class="attach_nopermission">需要登录</div>
        </div>
      </div>
    </body></html>
    """
    authed_html = """
    <html><body>
      <div id="postlist">
        <h1 class="ts"><span id="thread_subject">盒马帖子</span></h1>
        <div id="post_70521258">
          <div class="pi"><strong><a id="postnum70521258">楼主</a></strong>
            <div class="authi"><a href="space-uid-1.html" class="xw1">lymm2003</a></div>
          </div>
          <td id="postmessage_70521258">正文文本 <img id="aimg_1" file="https://img.stage1st.com/forum/202611/17/att1.png" /></td>
        </div>
      </div>
    </body></html>
    """
    mocked2.get("https://stage1st.com/2b/thread-2294225-1-1.html", status=200, body=guest_html)
    mocked2.get(
        "https://stage1st.com/2b/api/mobile/index.php?version=4&module=login",
        status=200,
        payload={"Variables": {"formhash": "fh_9988"}},
        headers={"Set-Cookie": "B7Y9_2f85_saltkey=fresh_salt"},
    )
    mocked2.post(
        "https://stage1st.com/2b/api/mobile/index.php?version=4&module=login&loginsubmit=yes&loginfield=auto&cookietime=2592000",
        status=200,
        body='{"Message":{"messageval":"login_succeed"}}',
        headers={"Set-Cookie": "B7Y9_2f85_auth=fresh%2Bauth%2Fval%3D%3D; Path=/"},
    )
    mocked2.get("https://stage1st.com/2b/thread-2294225-1-1.html", status=200, body=authed_html)
    mocked2.get(
        "https://img.stage1st.com/forum/202611/17/att1.png",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )

    async with aiohttp.ClientSession(middlewares=[mocked2.middleware]) as sess2:
        p_good = Stage1stParser(
            sess2,
            config={"enabled": True, "username": "s1user", "password": "secret"},
            kv_getter=kv_get_g,
            kv_setter=kv_set_g,
        )
        res = await p_good.parse_thread(link)

    assert "data:image/png;base64," in res.content_html
    assert not res.has_uninlined_images
    # 验证图片请求显式携带未被 SimpleCookie 加引号的新 auth Cookie
    img_reqs = [r for r in mocked2.requests if "img.stage1st.com" in r[1]]
    assert len(img_reqs) == 1
    assert "B7Y9_2f85_auth=fresh%2Bauth%2Fval%3D%3D" in img_reqs[0][2].get("Cookie", "")


@pytest.mark.asyncio
async def test_s1_esa_waf_challenge_auto_switches_to_official_app_api() -> None:
    """验证当 stage1st.com 网页与移动接口开启阿里云 ESA 人机验证 (HTTP 200 + denied by http_security_level) 时：
    1. 首次预检立即识别 WAF 状态并短路网页端，绝不重复重试或误标“不可见内容”徽章；
    2. 自动通过官方 App 接口登录获取 sid 及同源 Cookie，正确反转义标题 HTML 实体并拉取 img.stage1st.com 配图；
    3. 冷却期内后续请求完全跳过 stage1st.com 网页端，0 网页请求直连 app.stage1st.com；
    4. 若 App 接口返回 blocked=True 的真实屏蔽帖，仍准确标注“作者被禁言/内容屏蔽”。
    """
    esa_html = (
        '<!doctypehtml><meta charset="UTF-8"><title></title>'
        "<script>window._waf_is_mobile=false;var acw_sc__v2='x';</script>"
    )
    esa_headers = {
        "Server": "ESA",
        "Content-Type": "text/html; charset=utf-8",
        "X-Tengine-Error": "denied by http_security_level",
        "Set-Cookie": "acw_tc=fake_esa_trace; Path=/",
    }

    kv_store: dict[str, object] = {}

    async def kv_get(k: str, default: object = None) -> object:
        return kv_store.get(k, default)

    async def kv_set(k: str, val: object) -> None:
        kv_store[k] = val

    mocked = MockHttpRouter()
    # 首次预拉移动端登录时即遭遇 ESA WAF -> 应立即触发短路，不再发 POST 登录也不再拉 thread 网页
    mocked.get(
        "https://stage1st.com/2b/api/mobile/index.php?version=4&module=login",
        status=200,
        body=esa_html,
        headers=esa_headers,
    )
    # 官方 App 接口登录（同时下发同源 .stage1st.com 鉴权 Cookie）
    mocked.post(
        "https://app.stage1st.com/2b/api/app/user/login",
        status=200,
        payload={
            "code": 200,
            "success": True,
            "data": {"uid": "578676", "sid": "app_sid_esa_ok", "username": "s1user"},
        },
        headers={
            "Set-Cookie": "B7Y9_2f85_auth=app_issued_auth; domain=.stage1st.com; Path=/",
        },
    )
    # 第 1 帖：普通正常帖（含 HTML 实体标题与附件图，enable_invisible_parse=False 也应正常解析）
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={
            "code": 200,
            "success": True,
            "data": {
                "tid": 2281194,
                "fid": 6,
                "fname": "动漫论坛",
                "type": "讨论",
                "subject": "【集中楼】百合&amp;泛百合讨论楼12.0",
                "views": "727200",
                "replies": "46529",
                "pid": 68000001,
                "authorid": 450789,
            },
        },
    )
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "success": True,
            "data": {
                "pageNo": 1,
                "pageSize": 2,
                "totalCount": 46530,
                "list": [
                    {
                        "pid": 68000001,
                        "author": "假面骑士specter",
                        "authorid": 450789,
                        "grouptitle": "大贤者",
                        "dateline": 1779081830,
                        "blocked": False,
                        "status": 0,
                        "message": (
                            '主楼正常讨论内容 <img src="https://img.stage1st.com/forum/202612/01/test.png?a=sig1" />'
                        ),
                    }
                ],
            },
        },
    )
    mocked.get(
        "https://img.stage1st.com/forum/202612/01/test.png?a=sig1",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )
    mocked.get(
        "https://avatar.stage1st.com/000/45/07/89_avatar_middle.jpg",
        status=200,
        body=PNG_1X1,
        headers={"Content-Type": "image/png"},
    )

    # 第 2 帖：冷却期内再次请求（且该帖 blocked=True）-> 0 次 stage1st.com 网页请求，直接走 App 接口
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={
            "code": 200,
            "success": True,
            "data": {"tid": 2299999, "fname": "外野", "subject": "被塞抹布帖", "pid": 70999999},
        },
    )
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "success": True,
            "data": {
                "pageNo": 1,
                "pageSize": 2,
                "totalCount": 1,
                "list": [
                    {
                        "pid": 70999999,
                        "author": "禁言用户",
                        "authorid": 123456,
                        "dateline": 1796000000,
                        "blocked": True,
                        "status": 1,
                        "message": "被禁言屏蔽的主楼正文",
                    }
                ],
            },
        },
    )

    link1 = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2281194",
        original_url="https://stage1st.com/2b/thread-2281194-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2281194-1-1.html",
    )
    link2 = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2299999",
        original_url="https://stage1st.com/2b/thread-2299999-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2299999-1-1.html",
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as sess:
        parser = Stage1stParser(
            sess,
            config={
                "enabled": True,
                "username": "s1user",
                "password": "s1password",
                "enable_invisible_parse": False,
            },
            kv_getter=kv_get,
            kv_setter=kv_set,
        )
        res1 = await parser.parse_thread(link1)

        assert res1.title == "【集中楼】百合&泛百合讨论楼12.0"
        assert res1.forum_name == "动漫论坛"
        assert res1.category == "讨论"
        assert res1.floor_label == "楼主 · 1L"
        assert res1.is_main_post is True
        assert res1.is_unblocked_invisible is False
        assert "data:image/png;base64," in res1.content_html

        # 确认第 1 次仅发了 1 次 module=login GET 探针即短路，未再请求 thread 网页或 POST 网页登录
        s1_web_reqs_after_1 = [
            r for r in mocked.requests if r[1].startswith("https://stage1st.com/")
        ]
        assert len(s1_web_reqs_after_1) == 1

        # 开启不可见内容解析后请求第 2 帖（blocked=True），验证冷却期 0 网页请求且准确识别屏蔽帖徽章
        parser.update_config(
            {
                "enabled": True,
                "username": "s1user",
                "password": "s1password",
                "enable_invisible_parse": True,
            }
        )
        res2 = await parser.parse_thread(link2, embed_images=False)
        assert res2.is_unblocked_invisible is True
        assert "禁言" in res2.invisible_reason or "屏蔽" in res2.invisible_reason

        s1_web_reqs_after_2 = [
            r for r in mocked.requests if r[1].startswith("https://stage1st.com/")
        ]
        assert len(s1_web_reqs_after_2) == 1


@pytest.mark.asyncio
async def test_s1_esa_waf_without_credentials_raises_clear_login_required() -> None:
    """验证未配置账号密码且网页端触发阿里云 ESA 验证时，不重试网页也不空跑无 sid 的 App 请求，直接提示配置账号。"""
    from core.models import ForumLoginRequiredError

    esa_headers = {
        "Server": "ESA",
        "Content-Type": "text/html; charset=utf-8",
        "X-Tengine-Error": "denied by http_security_level",
    }
    link = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2294225",
        original_url="https://stage1st.com/2b/thread-2294225-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2294225-1-1.html",
    )
    mocked = MockHttpRouter()
    mocked.get(
        "https://stage1st.com/2b/thread-2294225-1-1.html",
        status=200,
        body="<!doctypehtml><script>var _waf_={};</script>",
        headers=esa_headers,
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as sess:
        parser = Stage1stParser(sess, config={"enabled": True})
        with pytest.raises(ForumLoginRequiredError) as exc_info:
            await parser.parse_thread(link, embed_images=False)

    assert "WAF" in str(exc_info.value) or "人机" in str(exc_info.value)
    assert "官方 App 接口" in str(exc_info.value)
    assert len(mocked.requests) == 1


@pytest.mark.asyncio
async def test_s1_kawaiidora_s1emoticon_local_smiley_cache_and_rendering(tmp_path) -> None:
    """验证从 kawaiidora/s1emoticon 下载解压麻将脸发行包至本地数据目录后：
    1. 已停解析的旧域名 `static.stage1st.com/image/smiley/face2017/067.png` 直接命中本地缓存转 Data URI；
    2. App 正文中的 `[c:1]` 等麻将脸实体与 `.gif` 动图表情同样自动匹配本地缓存（增补包优先覆盖旧包）；
    3. 全程对 `stage1st.com` 静态表情路径发起 0 次网络请求，且第二次解析直接复用磁盘缓存不再下载 zip。
    """
    import io
    import zipfile

    GIF_1X1 = (
        b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!"
        b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00"
        b"\x00\x02\x02D\x01\x00;"
    )

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "麻将脸R5.13（含增补包）/R5.13/without prefixs & descriptions(for system & apps)/face2017/067.png",
            PNG_1X1,
        )
        # 增补包将 carton2017/001 更新为 gif，即使帖子 HTML 里写了 .png 也应命中真实 gif
        zf.writestr(
            "麻将脸R5.13（含增补包）/R5.13增补包 ver 20231206/without prefixs & descriptions(for system & apps)/carton2017/001.gif",
            GIF_1X1,
        )
        # 干扰项：非 without prefix 路径不应被导入
        zf.writestr("face/F067-达成共识.png", b"not_a_valid_image")
    fake_zip_bytes = zip_buf.getvalue()

    test_zip_url = "https://github.com/kawaiidora/s1emoticon/releases/download/r5.13/R5.13.zip"
    mocked = MockHttpRouter()
    mocked.get(
        test_zip_url,
        status=200,
        body=fake_zip_bytes,
        headers={"Content-Type": "application/zip"},
    )
    # 模拟网页端被 ESA 拦截，走预置 app_sid 的官方 App 接口
    mocked.get(
        "https://stage1st.com/2b/thread-2250000-1-1.html",
        status=200,
        body="<script>var _waf_=1;</script>",
        headers={"Server": "ESA", "X-Tengine-Error": "denied by http_security_level"},
    )
    for _ in range(2):
        mocked.post(
            "https://app.stage1st.com/2b/api/app/thread",
            status=200,
            payload={"code": 200, "data": {"tid": 2250000, "subject": "麻将脸测试", "pid": 70001}},
        )
        mocked.post(
            "https://app.stage1st.com/2b/api/app/thread/page",
            status=200,
            payload={
                "code": 200,
                "data": {
                    "list": [
                        {
                            "pid": 70001,
                            "author": "坛友A",
                            "authorid": 999,
                            "dateline": 1796000100,
                            "message": (
                                '赞同 <img src="https://static.stage1st.com/image/smiley/face2017/067.png" '
                                'smilieid="123" border="0" alt="" /> 再来一个 [c:1]'
                            ),
                        }
                    ]
                },
            },
        )
        mocked.get(
            "https://avatar.stage1st.com/000/00/09/99_avatar_middle.jpg",
            status=200,
            body=PNG_1X1,
            headers={"Content-Type": "image/png"},
        )

    link = ForumLink(
        forum=ForumType.STAGE1ST,
        tid="2250000",
        original_url="https://stage1st.com/2b/thread-2250000-1-1.html",
        canonical_url="https://stage1st.com/2b/thread-2250000-1-1.html",
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as sess:
        parser = Stage1stParser(
            sess,
            config={"enabled": True, "app_sid": "preset_sid_ok"},
            data_dir=tmp_path,
            emoticon_zip_url=test_zip_url,
        )
        res1 = await parser.parse_thread(link)
        assert "data:image/png;base64," in res1.content_html
        assert "data:image/gif;base64," in res1.content_html

        # 实例化新 parser 复用同一 data_dir，不应再次请求 GitHub zip，也不请求 stage1st.com/2b/static/image/smiley
        parser2 = Stage1stParser(
            sess,
            config={"enabled": True, "app_sid": "preset_sid_ok"},
            data_dir=tmp_path,
            emoticon_zip_url=test_zip_url,
        )
        parser2._mark_web_waf_blocked()
        res2 = await parser2.parse_thread(link)
        assert "data:image/png;base64," in res2.content_html
        assert "data:image/gif;base64," in res2.content_html

    zip_reqs = [r for r in mocked.requests if r[1] == test_zip_url]
    assert len(zip_reqs) == 1
    smiley_net_reqs = [r for r in mocked.requests if "/smiley/" in r[1]]
    assert len(smiley_net_reqs) == 0


@pytest.mark.asyncio
async def test_s1_stray_div_in_td_credential_hot_reload_and_waf_long_thread_floor() -> None:
    """验证：
    1. Discuz <td id="postmessage_..."> 内部出现孤立 </div> 不会越级截断楼层后半段正文；
    2. WebUI 原地修改配置字典中的账号密码后，update_config 能正确清空旧内存 sid 缓存；
    3. 网页端处于 ESA WAF 拦截时，超过 7 页的热门长专楼 findpost 能优先检索最新页命中新回复。
    """
    from core.html_sanitizer import parse_html

    stray_div_html = """
    <html><body><div id="postlist"><div id="post_101">
      <div class="pi"><strong><a id="postnum101">楼主</a></strong>
        <div class="authi"><a href="space-uid-77.html" class="xw1">真实楼主</a></div>
      </div>
      <table><tr><td><div class="pcb"><div class="t_fsz">
        <table><tr><td id="postmessage_101">
          前半段正文</div>后半段关键结论 <a href="space-uid-88.html" class="xw1">正文内干扰链接</a>
        </td></tr></table>
      </div></div></td></tr></table>
    </div></div></body></html>
    """
    doc = parse_html(stray_div_html)
    post_div = doc.find_first(id_exact="post_101")
    assert post_div is not None
    details = Stage1stParser._extract_post_details_from_div(post_div)
    assert details["author"] == "真实楼主"
    assert "前半段正文" in details["raw_html"] and "后半段关键结论" in details["raw_html"]

    # 验证原地修改配置字典 + WAF 长专楼 (50页) 最新页检索
    shared_cfg = {"enabled": True, "username": "old_u", "password": "old_p", "app_sid": "old_sid"}
    mocked = MockHttpRouter()
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread",
        status=200,
        payload={"code": 200, "data": {"tid": 2281194, "subject": "长专楼测试", "authorid": 1}},
    )
    # 第 1 页未命中目标 pid，返回 totalCount=1985 (共 50 页)
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "data": {
                "pageNo": 1,
                "pageSize": 40,
                "totalCount": 1985,
                "list": [{"pid": 1, "position": 1, "message": "1L"}],
            },
        },
    )
    # 随后优先扫描第 50 页立即命中最新回复 pid=70999888
    mocked.post(
        "https://app.stage1st.com/2b/api/app/thread/page",
        status=200,
        payload={
            "code": 200,
            "data": {
                "pageNo": 50,
                "pageSize": 40,
                "totalCount": 1985,
                "list": [
                    {
                        "pid": 70999888,
                        "position": 1985,
                        "author": "专楼坛友",
                        "authorid": 2333,
                        "dateline": 1796000500,
                        "message": "第50页最新楼层发言内容",
                    }
                ],
            },
        },
    )

    async with aiohttp.ClientSession(middlewares=[mocked.middleware]) as sess:
        parser = Stage1stParser(sess, config=shared_cfg)
        parser._mem_app_sid = "stale_cached_sid"
        # 模拟框架原地修改同一个 dict 引用
        shared_cfg["app_sid"] = "fresh_manual_sid"
        parser.update_config(shared_cfg)
        assert parser._mem_app_sid == ""

        parser._mark_web_waf_blocked()
        floor_link = ForumLink(
            forum=ForumType.STAGE1ST,
            tid="2281194",
            pid="70999888",
            original_url="https://stage1st.com/2b/forum.php?mod=redirect&goto=findpost&ptid=2281194&pid=70999888",
            canonical_url="https://stage1st.com/2b/forum.php?mod=redirect&goto=findpost&ptid=2281194&pid=70999888",
        )
        res = await parser.parse_thread(floor_link, embed_images=False)
        assert res.is_main_post is False
        assert res.floor_label == "1985楼"
        assert "第50页最新楼层发言内容" in res.content_html
