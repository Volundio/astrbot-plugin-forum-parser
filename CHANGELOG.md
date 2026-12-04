# Changelog

All notable changes to `astrbot_plugin_forum_parser` will be documented in this file.

## [v0.5.1] - 2026-12-04

### Improved
- **Bangumi 条目日期字段精准提取与全分类语义化标签适配**：
  - 书籍类连载作品（如漫画/连载小说）优先从 Infobox `开始` / `连载开始` 提取真实连载起始日期并标注为 **`连载开始日`**（避免误取第 1 卷单行本发售日），单行本/画集/公式书等标注为 **`发售日`** / **`出版日期`**。
  - 动画、音乐、游戏与三次元条目按媒介及细分平台全面语义化标注：TV/WEB 动画与电视剧集显示 **`首播日期`**，剧场版动画与电影显示 **`上映日期`**，OVA/OAD 显示 **`发售日`**，音乐显示 **`发售日期`**，游戏显示 **`发行日期`**（合并转发摘要与条目卡片顶栏同步生效）。

## [v0.5.0] - 2026-12-04

### Added
- **新增 Bangumi 作品条目详情（`/subject/{id}`）解析与专属卡片渲染**：
  - 支持识别 `bangumi.tv` / `bgm.tv` / `chii.in` 三大域名的作品条目链接（涵盖书籍、动画、音乐、游戏、三次元五大分类），并支持在设置中通过 `bangumi.parse_subject` 独立开关及配置 `bangumi.access_token`（解锁受限 / NSFW 条目，令牌过期时公开条目自动降级无令牌重试）。
  - 接入 Bangumi 官方 API v0（`GET /v0/subjects/{id}`、`/characters`、`/subjects`）并发获取条目全维数据：包括中/原名、海报封面、评分与全站排名、10~1 分投票分布柱状图、按媒介自适应的收藏状态统计（想看/想读/想听/想玩等）、元标签与热门标签、精简双列 Infobox 制作信息、登场角色与配音演员、以及关联作品条目。
  - 新增专属条目卡片模板 `core/templates/bangumi_subject_card.html`（支持樱花粉自适应、极简浅色与深色主题）；在 QQ OneBot 合并转发模式下同步生成条目评分摘要并复用单次流式落盘的高清封面原图节点，Telegram 平台保持不触发。

## [v0.4.3] - 2026-12-04

### Fixed
- **链接识别与手动指令触发一致性修复**：
  - 修复聊天消息中 URL 末尾紧贴中文文本或方括号表情（无空格分隔，如 `tid=12345笑死`、`#post_100神回复`）时链接漏识别或丢失指定楼层号的问题；补充支持 OneBot `Xml` 卡片提取。
  - 修复 Telegram 群聊带 `@BotName` 后缀的手动指令（如 `/forum_parse@BotName <url>`）与自动监听重复触发的问题；自动解析异常中断时自动回滚 `CooldownTracker` 冷却锁，允许恢复网络或补填凭据后立即重发重试。
- **Telegraph 超长单节点分页发布修复**：
  - 修复以 `<br />` 分行的超长 S1 / NGA 帖子及超大单段落/代码块合并进单个顶层节点后突破 Telegraph 单页 `64KB` 上限（`CONTENT_TOO_BIG`）的问题，新增自然分段与超限单节点内部递归切分机制。
- **三站点解析器与 HTML 清洗器边界缺陷修复**：
  - **NGA**：修复引用块中截断未闭合 `[img]` 标签跨段吞噬后续正文的问题；修复移动端 `app_api.php` 容灾通道将主楼误标为 `PID #1` 及遗漏字典格式附件、`[attach]` 映射与旧图床域名迁移的问题；支持无等号 `[url]https://...[/url]` 超链接与 `#l<楼层>` 错页自动校准。
  - **Stage1st**：修复 WebUI 热更新账号密码/`app_sid` 后仍沿用旧内存会话缓存的问题；优化网页端开启阿里云 ESA WAF 时超过 7 页的长专楼 `findpost` 检索策略（优先扫描最新页）；修复 Discuz `<td id="postmessage_...">` 内孤立 `</div>` 越级截断后半段正文及 `.pattl` 同 `aid` 附件重复问题。
  - **Bangumi**：修复无评论区的帖子/日志在请求不存在的 `#post_...` 楼层时静默返回主楼的问题；关闭 `embed_images` 或预取失败时统一清空辅助图片外链，并校验 `bmo.js` 缓存内容合法性。
  - **HTML 清洗与下载防线**：修复 `HIDDEN_STYLE_RE` 误删 `font-size: 0.85em` 等正常小数号图注的问题；新增 `rgb(255, 255, 255)` 近白富文本与 `!important` 反白剧透识别；修复超体积上限图片因异常类型未命中而被重复下载 3 次的问题（支持直接回退缩略图备选链）。
- **并发安全与配置/持久化加固**：
  - 修复 `BoundedTaskLimiter.update_limits` 在有活跃任务时重建信号量导致并发度虚增的问题，以及 `TempFileManager` 跨线程操作 `_tracked` 字典的竞态问题。
  - 修复 `_kv_get` 在默认值为空串时无法回退读取本地 `auth_state.json` 状态文件、`max_rendered_card_mb=0` 配置失效及空字符串配置转型异常问题；补齐 Bangumi 贴贴与关联封面在轻量内存缓存中的体积计入与释放。

## [v0.4.2] - 2026-12-01

### Fixed
- **修复 Stage1st 主站接入阿里云 ESA 人机验证后解析持续失败的问题**：
  - 精准识别 `stage1st.com` 网页端与 `api/mobile` 返回的阿里云 ESA / Tengine 安全拦截页（`HTTP 200` + `X-Tengine-Error: denied by http_security_level`），首次命中后立即短路网页请求并维护 10 分钟冷却缓存，无感切换至无验证的 **Stage1st 官方 App 接口（`app.stage1st.com/2b/api/app`）** 解析，消除无效重试超时与普通帖被误标“不可见内容”徽章的问题。
  - 修复 App 接口首次登录失败时重复发起二次登录及吞没真实错误原因的问题；新增从官方 App 登录响应提取并保护 `.stage1st.com` 同源 Cookie（防止未登录响应下发的新 `saltkey` 覆盖已配对的鉴权 `saltkey` 导致 `*_auth` 失效），并对 `ClientSession` 启用 `DummyCookieJar` 隔离请求间 Cookie 串扰。
  - 修复官方 App 接口标题、版块与作者字段未做 HTML 实体反转义（如 `&amp;`）以及空正文主题（“如题”帖）解析报错的问题；保留手动填写浏览器 `stage1st.cookie` 优先走网页端（含鹅评）、过期自动无缝回退官方 App 接口的能力。
- **修复 `static.stage1st.com` 停解析导致 Stage1st 麻将脸表情裂图的问题（集成 `kawaiidora/s1emoticon` 本地缓存）**：
  - 新增 `core/s1_emoticons.py` 模块：首次解析含麻将脸表情的帖子时，自动从社区仓库 [`kawaiidora/s1emoticon`](https://github.com/kawaiidora/s1emoticon) 下载最新发行包（含增补包）安全校验解压至插件专属数据目录 `s1_emoticons/` 持久化复用，渲染时零网络请求直接读取本地 PNG/GIF 转内嵌 Data URI（同时支持旧 `static.stage1st.com` 路径与 `[f:067]` 等实体代号）。

## [v0.4.1] - 2026-11-18

### Fixed
- **Stage1st 附件图片 403 与自动重登认证修复**：
  - 修复 Discuz 响应头中固定的 `B7Y9_2f85_invite_auth=deleted` 被误判为网页登录成功导致长期使用未登录空 Cookie 缓存的致命缺陷；改为严格校验真实 `*_auth` 凭据并自动清理历史脏 Cookie 缓存。
  - 按照 Discuz Mobile v4 登录流程完善网页会话登录：先 `GET` 预取 `saltkey` 与 `formhash` 再提交登录，并通过显式 `Cookie:` 请求头精确下发认证 Cookie（规避 `aiohttp` 对特殊字符 Cookie 的引号转义差异），支持 `attach_nopermission` 及图片 `403` 自动刷新登录重试。
- **Bangumi 全系表情（经典/TV/娘化动态大表情/Bmoji/贴贴）修复**：
  - 修复 `bgm01~23` 经典表情后缀映射错误（除 `11`/`23` 为 `.gif` 外其余为 `.png`）及 TV 表情编号扩展至 `125`；支持 `(musume_XX)` / `(blake_XX)` 动图以 `72px` 清晰展示并放宽表情大小上限至 `2MB`，像素表情启用 `image-rendering: pixelated`。
  - 修复 Bangumi 贴贴 `data_likes_list` 在 `"value": "0"` 时返回 JSON 数组被丢弃、个位表情编号未零填充导致的贴贴缺失/裂图问题。
  - 新增 Bangumi **Bmoji 组合表情（`<span class="bmo" data-code="...">`）** 离线渲染支持：按需提取帖子内引用的 PNG 图层并内联 Data URI 与清单注入模板，在无外部请求条件下完整绘制 `<canvas>` 表情。
- **Bangumi 超长日志/长评（如 `blog/337198`）QQ 发送失败与 T2I 413 修复**：
  - 为 `render_options`、`onebot_options` 与 `telegram_options` 全面开放可调图片体积设置（`max_inline_single_mb`、`max_inline_total_mb`、`max_rendered_card_mb`、`forward_max_single_image_mb`、`forward_max_total_images_mb`、`upload_max_single_image_mb`、`upload_max_total_images_mb`）。
  - 将 `s2.loli.net`、`lain.bgm.tv` 等公共无防盗链图床纳入免重传列表并自动转换 `.svg` 徽章为内联文字标签，大幅提速多图长评解析；针对超长内容新增智能多卡自动分页渲染与 T2I `413` / 超体积自动降级重绘兜底，避免单图突破 20MB 触发 QQ Highway 上传错误（`error_code=921`）。

## [v0.4.0] - 2026-11-18

### Added
- **新增 Bangumi 番组计划（`bangumi.tv` / `bgm.tv` / `chii.in`）解析支持**：
  - 支持识别并解析三大等价域名的**小组讨论帖**（`/group/topic/...`、`/rakuen/topic/group/...`）、**条目讨论帖**（`/subject/topic/...`）以及**日志长评**（`/blog/...`），同步支持 `#post_...` 指定回复/楼中楼楼层精准解析（自动附带父楼层引用语境），并自动忽略普通条目详情页（如 `/subject/123`）。
  - 严格限定平台作用域：**仅在 QQ OneBot (`aiocqhttp`) 平台触发解析 Bangumi 链接，对 Telegram 平台收到的 Bangumi 链接完全不解析**。
  - 集成主网页 DOM 提取 + `next.bgm.tv/p1` 公开接口兜底（含 Bangumi BBCode 及 `(bgmXX)` 表情完整转换），完整提取帖子正文、作者署名、预估阅读时长、`[mask]` 剧透条、贴贴表态分布（`data_likes_list`）与关联作品条目封面卡片。
- **专属 Bangumi 渲染卡片模板（`core/templates/bangumi_card.html`）**：
  - 采用 Bangumi 经典樱花粉（`#F09199`）主题配色并支持暗色/极简浅色切换，专设小组徽标、阅读时长胶囊、贴贴表情计数栏与 2 列关联作品条目卡片区。

### Fixed
- **彻底修复 QQ 渲染长图中 S1 附件裂图但合并转发单独能发出（如 `thread-2294225`）的问题**：
  - 打通卡片内联与合并转发下载管线为**单次流式落盘复用**：正文配图独享通道率先下载（放宽跨境超时至 `25s`、`sock_read=12s`、最多 3 次新连接重试），不再与小表情争抢连接；卡片内联上限提升至单图 `6MB` / 合计 `12MB`，超出内联上限但在 `10MB` 内的防盗链图片自动转存至 `p.sda1.dev` 供远程渲染器绘制；已落盘原图直接复用于合并转发，彻底消除二次下载与条件不一致。
  - 修复 Discuz 动态附件接口返回非标准 `Content-Type: image` 或字节流时的预检误杀，改为基于二进制魔数校验；放宽 `.stage1st.com` 全子域 Cookie 匹配。
  - 移除 `.forum-img` 的 `max-height: 1100px` 限高裁切，竖长截图不再在卡片中被缩窄变形；含下载失败配图的结果不再写入轻量缓存。

## [v0.3.2] - 2026-11-18

### Fixed
- **Stage1st 论坛附件图片提取与跨境转存修复**：
  - 优化 Discuz `<img>` 属性候选提取策略（优先保留带鉴权签名参数的链接及懒加载真实 `file` 地址，同时记录 `data-fallback-src` 在主地址返回 `403/404` 时自动回退尝试备选地址）。
  - 为图片流式下载与内联预取补齐跨境短超时与 `Connection: close` 新连接自动重试（最多 3 次），并在拉取或上传图床失败时通过 `logger.warning` 输出明确状态码与原因。
- **Telegraph 多图并发加载断流修复（`p.sda1.dev` 边缘缓存串行预热 + 免重传复用）**：
  - 原帖已托管在 `p.sda1.dev`、`telegra.ph` 等公开免防盗链图床上的图片直接复用原链接，避免无谓重复上传导致热缓存旧链接退化为冷缓存新链接。
  - 在向 `telegra.ph` 发布页面前，按阅读顺序逐张串行 `GET` 预热图床外链的 Cloudflare 边缘缓存（64KB 分块流式丢弃、零磁盘占用、自动处理首次冷回源断流重试），消除客户端打开页面并发拉取多张冷缓存图片时触发的源站断流（`ERR_CONTENT_LENGTH_MISMATCH`）。

## [v0.3.1] - 2026-11-18

### Fixed
- **日志规范合规修复**：将 `core/` 下所有运行时子模块（`renderer.py`、`temp_manager.py`、`telegraph_publisher.py`、`parsers/stage1st.py`、`parsers/nga.py`）统一改为 `from astrbot.api import logger`，彻底移除内置 `logging` 导入，严格符合 AstrBot 插件市场审核规范并统一插件级日志路由。

## [v0.3.0] - 2026-11-18

### Added
- **Telegram `telegra.ph` 即时预览（Instant View）发布支持**：
  - Telegram 平台默认改为发布解析后的帖子（主楼或指定楼层）至 `telegra.ph`，仅返回干净的 `telegra.ph` 链接以触发原生 ⚡ Instant View 阅读体验。
  - **配图自动流式转存 `p.sda1.dev`**：帖子配图携带论坛登录态与防盗链请求头流式下载至临时作用域，通过 `POST https://p.sda1.dev/api/v1/upload_external_noform?filename=...`（Binary 请求体）转存为无防盗链 HTTPS 直链写入 Telegraph，单张传完即刻删除临时文件，防止内存堆积与磁盘残留。
  - **富文本语义映射与超长帖自动分页**：完整适配引用块、删除线、反白剧透提示、展开折叠块、表格转列表及 S1 评分记录；超出 Telegraph 单页 64KB 限制时自动切分多页并生成下一页续读链接；自动创建并持久化复用 `telegraph_access_token`。
  - **渲染长图自动兜底与模式可配**：新增 `telegram_options` 配置分组，当 `telegra.ph` 偶发超时失败时自动回退为现有的自定义 HTML 模板渲染长图（Send as File）发送，也支持在设置中手动切换回固定长图模式。

## [v0.2.1] - 2026-11-17

### Improved
- **NGA 单回复楼层真实楼层号还原优化**：
  - 针对 NGA `read.php?pid=...&opt=128` 纯 `pid` 链接，自动通过 `to=1` 302 跳转反查真实页码并获取准确的楼层号（如 `41楼`、`45楼`），避免 NGA 单条 `pid` 接口将 `lou` 固定置为 `0` 导致楼层号丢失；对 `read.php?tid=...&page=...#pid...Anchor` 锚点链接直接单次请求目标页提取真实楼层号与用户组名称。

## [v0.2.0] - 2026-11-17

### Added
- **指定楼层链接精准解析（不误退回主楼）**：
  - **Stage1st**：支持识别并解析指向特定楼层的链接（包括 `forum.php?mod=redirect&goto=findpost&ptid=...&pid=...`、省略 `ptid` 的 `findpost&pid=...`、以及带 `#pid...` / `#post_...` 锚点的链接），精准提取目标楼层内容、楼层号（如 `239楼`）与本层评分，并且当目标楼层作者被禁言屏蔽或审核中时同样支持通过 S1 官方 App 接口精准解锁该楼层。
  - **NGA**：同步支持识别并解析 NGA 单条回复/指定楼层链接（`read.php?pid=...`、`read.php?tid=...&pid=...`、`#pid...Anchor` 及 `#l<楼层>`）。
  - 渲染卡片顶栏与发言人徽章、OneBot v11 合并转发节点名称、Telegram 文件名、同帖消息去重、冷却追踪与解析缓存均已适配同帖不同楼层独立区分。

## [v0.1.3] - 2026-11-17

### Added
- 新增标准插件更新日志文件 `CHANGELOG.md`，适配 AstrBot WebUI 插件更新日志面板展示。

### Improved
- **跨境直连网络抗抖动优化（香港/海外服务器连接内地源站）**：
  - 将 Stage1st 与 NGA 请求超时细化为短握手/短读取超时（`connect=4s, sock_read=8s`），遇到跨境晚高峰丢包或陈旧 Keep-Alive 死连接卡住时，自动附带 `Connection: close` 切换全新 TCP 连接快速重试，避免单次死等 15 秒超时。
  - Stage1st 官方 App 接口 `/thread` 与 `/thread/page` 改为 `asyncio.gather` 并发请求，并将 `pageSize` 从 `40` 精简为 `2`（仅拉取主楼），大幅减小跨境响应包体积与耗时。
  - 优化 `TCPConnector` 连接池参数（缩短空闲保活时长并启用 `enable_cleanup_closed`）。

### Fixed
- 修复 `asyncio.TimeoutError` 转字符串为空导致日志中异常原因显示空白的问题。
- 修复 Stage1st 网页端与 App 接口同时失败时报错文案仅显示网页错误、未展示 App 接口真实错误（如阅读权限不足或接口超时）的问题。
- 修复仅因网页端网络超时而走 App 接口容灾恢复普通帖子时，卡片顶栏误显示“已解锁不可见内容”徽章的问题。

## [v0.1.2] - 2026-11-17

### Changed
- **Telegram 无损完整长图推送**：在 Telegram 平台下统一仅推送自定义模板渲染的主楼完整长图，并固定以 `Comp.File`（Send as File / `send_document`）原图文件方式发送，避免 `sendPhoto` 压缩模糊与 `10000px` 尺寸上限。
- 默认关闭 `enable_length_limit`（超长主楼截断保护）并移除旧的 `9600px` 高度裁剪限制，默认渲染整栋主楼完整长图。
- **图片体积预算上调**：
  - 渲染卡片内嵌图片上限上调为 **单图 `5MB`、整帖合计 `10MB`**（改为按原始图片二进制字节精确累计，不受 Base64 编码膨胀影响）。
  - OneBot v11 合并转发图片上限上调为 **单图 `10MB`、整包本地图片总预算 `50MB`**。
  - 完整渲染长图流式接收上限同步上调至 `35MB`，临时目录巡检磁盘总配额上调至 `160MB`。

## [v0.1.1] - 2026-11-17

### Fixed
- **图床与接口旧域名迁移**：将已停用的 NGA 旧图床 `img.nga.178.com` 与 S1 旧域名 `*.saraba1st.com` 自动重写至现役 `img.nga.cn` 与 `*.stage1st.com`。
- **OneBot v11 合并转发稳定性加固**：合并转发原图节点仅传入本地校验落盘成功的文件路径，源站失效或超限配图自动跳过并附纯文本说明，防止触发 AstrBot `RespondStage` 未捕获的下载异常导致整条转发失败。

## [v0.1.0] - 2026-11-17

### Added
- 初始版本发布，支持 **OneBot v11 (`aiocqhttp`)** 与 **Telegram (`telegram`)** 平台自动识别并解析论坛帖子主楼：
  - 支持 **Stage1st (`stage1st.com`)**：支持配置账号密码（含安全提问）登录，参考社区脚本通过官方 App 接口解锁“内容审核中”与“作者被禁止或删除 内容自动屏蔽”不可见内容。
  - 支持 **NGA (`bbs.nga.cn`)**：支持配置 `ngaPassportUid` + `ngaPassportCid` 或 Cookie，支持 `read.php` 与移动端 `app_api.php` 双通道解析及完整 BBCode 转 HTML 引擎。
  - 支持提取纯文本链接、同源别名域名、QQ 小程序/JSON 分享卡片及 Telegram `text_link` 超链接实体。
  - 内置专属多主题 `HTML + Jinja2` 渲染卡片模板（论坛特色自适应 / 现代浅色 / 现代深色），支持自定义远程 `t2i_endpoint`。
  - OneBot v11 默认使用合并转发一并发送帖子摘要、主楼渲染长图与帖子配图。
  - 内置流式落盘防 OOM 保护与发送完成即刻清理临时文件机制（零垃圾残留）。
