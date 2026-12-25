# astrbot_plugin_info_parser

面向 AstrBot (`>=4.16,<5`) `aiocqhttp`（OneBot v11）平台的链接、QQ 小程序与 JSON/XML 卡片解析插件。

## 核心特性

- **自动识别，零命令打扰**：不注册聊天指令，全部在 WebUI 插件配置中管理；每条消息最多解析 1 个受支持链接，忽略未知链接与机器人自身消息。
- **完整消息形态覆盖**：直接读取 OneBot v11 `raw_message["message"]`，兼容纯文本链接（含短链自动展开）、QQ 小程序 / JSON 卡片、XML 卡片、`share` / `music` 消息段。
- **13 组平台支持**：B站、抖音、小红书、知乎、微博、Twitter/X、YouTube、GitHub、微信公众号文章、小黑盒、百度贴吧、NGA、百合会（Yamibo）。
- **仿平台原生视觉卡片**：优先使用 AstrBot 内置 `html_render` 渲染 13 套独立 HTML/CSS 模板（防盗链图片自动下载缩放为轻量 Data URI）；渲染失败时无感降级为「文本 + 图片」合并转发聊天记录。
- **灵活发送与多媒体**：
  - 仅单张信息卡且无附件/摘要/兜底时直接发图（不引用回复原消息）。
  - 存在多图（默认最多 9 张）、短视频（默认上限 30MB / 3 分钟）、LLM 摘要或触发兜底时，以「`平台名 + 解析助手`」作为合并转发节点发送。
  - 可选附带规范化去追踪参数后的原链接。
- **统一 Cookie / Token 鉴权面板与分栏配置编辑页**：
  - `pages/cookie-manager`：已合并配置项中的 Cookie / Token 鉴权区块，内置 **3 步手动复制 Cookie 指引**、各平台 **「登录页 ↗」** 入口与关键字段提示、访客自动获取开关、密码掩码手动粘贴保存（涵盖 9 个国内平台 + `twitter` + `github_token`，接口仅回传脱敏摘要）、B站扫码登录与访客凭证刷新。
  - `pages/config-editor`：按 5 个类别分栏可视化编辑插件设置（基础与过滤、**平台与卡片**、媒体与清晰度、LLM 摘要、网络与浏览器）。其中「平台与卡片」已合并平台启用开关与卡片信息模块开关，支持**各平台独立控制**基础信息/正文预览/热评/规格标签/原链接/卡片图渲染与字数/条数上限，并附带各平台**卡片预览图片**（修改开关可实时预览实际排版、点击放大），保存后立即热生效。
- **超长文本 / 图文混排完整长图渲染（与 GitHub README 同通道）**：当解析结果属于超长文本或图文混排内容时，直接复用 AstrBot `html_render`（`900px` 宽度、`full_page: True`、`device_scale_factor_level: "high"`，零额外浏览器依赖）渲染为**单独一张完整显示全部正文与配图的图片**直接发送。
- **百合会按版块渲染方案**：在「平台与卡片 → 百合会」中可配置默认方案及指定版块（严格按版块数字 `fid` 匹配，内置 16 个主/子版块预设 `板块名称 - fid` 及自定义 `fid`）的渲染方案：`auto`（自动）、`brief`（简略信息）、`full_image`（完整图文）、`forward_brief_and_image`（合并转发简略信息+单独完整图）。
- **图片/视频清晰度与 Cookie 隔离**：支持配置 `media.image_quality`（`original` / `high` / `medium` / `low`）与 `media.video_quality`（`1080p` / `720p` / `480p` / `360p`）；向媒体 CDN 下载图片/视频时自动剥离 `Cookie` / `Authorization` 等敏感请求头。
- **LLM 摘要（可选）**：默认关闭，开启后固定使用配置中指定的 `provider_id` 生成内容/字幕摘要。
- **防抖、缓存与清理**：同会话同链接冷却防抖（默认 60s）、解析结果内存缓存（默认 600s）、临时媒体文件发送后及超过 1 小时自动清理。

## 安装依赖

```bash
pip install -r requirements.txt
```

> 可选依赖（按需手动安装）：
> - `playwright` + `Chromium 内核`：用于小黑盒等 SPA 页面被动监听响应 JSON（默认关闭，需手动开启 `network.enable_playwright_fallback`）。
> - `rookiepy` 或 `browser-cookie3`：尝试从本机浏览器导入 Cookie。在 Windows 新版 Chrome/Edge App-Bound 加密限制下可能导入失败，届时请改用扫码登录或手动粘贴 Cookie。

## 平台限制说明

- 插件默认保持纯 Python 零外部 CLI 依赖（不强依赖 `yt-dlp` / `ffmpeg` / `playwright`）。
- 知乎回答（`api.zhihu.com/v4/answers/{id}`）与 NGA 论坛（`ngabbs.com/app_api.php`）均优先走免登录接口，失败且已配置 Cookie 时自动回退。知乎专栏文章仍建议配置 Cookie。
- B站视频仅下载渐进式单流 MP4（`durl`）；YouTube 以信息卡、封面与元数据为主；超大小/时长上限的视频自动跳过下载，仅保留信息卡与原链接。
- Twitter/X 与 YouTube 在开启 `network.enable_overseas_public_api` 时优先使用免登录公共接口（FxTwitter / VxTwitter / oEmbed），建议配合 `network.proxy` 使用。
- 小黑盒默认关闭 Playwright 后端（`network.enable_playwright_fallback: false`）；开启并手动安装 `playwright` + `Chromium`、填写完整 Cookie（`pkey` / `user_pkey` / `heybox_id` / `x_xhh_tokenid`）后，可通过被动监听页面正常响应解析图文、去重多图与主楼热评；不伪造 `hkey` 签名或绕过验证码。无浏览器时对 QQ 分享卡片自动降级为 `hint_*` 预览。
