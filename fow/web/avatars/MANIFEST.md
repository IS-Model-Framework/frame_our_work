# FOW Bot 离线卡通头像清单（MANIFEST）

本目录包含 Frame Our Work v0.12 内置的 **20 套离线矢量卡通头像**（`avatar-01` 至 `avatar-20`），由 `fow/web/avatars.js` 统一索引并提供 `window.FOW_AVATARS`、`window.resolveBotAvatar(bot)` 与 `window.botAvatarHtml(bot, size, extraClass)`。

- **存储与传输约定**：API 与持久化数据仅传输资产 ID（`"avatar-01"` .. `"avatar-20"` 或 `null`），禁止传输文件路径或外部链接；当 `avatar` 为 `null` 时由前端按 `bot_id` 确定性映射到本清单中的固定头像。
- **离线自包含**：所有 SVG 均无外部图片引用、无第三方字体与 CDN 依赖，适配浅色/深色主题及 `28px`–`64px` 展示尺寸。

| `avatar_id` | 名称 | 文件路径 | 来源 | 许可与再分发说明 |
| --- | --- | --- | --- | --- |
| `avatar-01` | 三花猫 | `fow/web/avatars/avatar-01.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-02` | 小狐狸 | `fow/web/avatars/avatar-02.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-03` | 猫头鹰 | `fow/web/avatars/avatar-03.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-04` | 小企鹅 | `fow/web/avatars/avatar-04.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-05` | 柯基 | `fow/web/avatars/avatar-05.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-06` | 熊猫 | `fow/web/avatars/avatar-06.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-07` | 棕熊 | `fow/web/avatars/avatar-07.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-08` | 小兔 | `fow/web/avatars/avatar-08.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-09` | 考拉 | `fow/web/avatars/avatar-09.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-10` | 小浣熊 | `fow/web/avatars/avatar-10.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-11` | 青蛙 | `fow/web/avatars/avatar-11.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-12` | 小鸭 | `fow/web/avatars/avatar-12.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-13` | 蓝鲸 | `fow/web/avatars/avatar-13.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-14` | 小章鱼 | `fow/web/avatars/avatar-14.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-15` | 小熊猫 | `fow/web/avatars/avatar-15.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-16` | 小老虎 | `fow/web/avatars/avatar-16.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-17` | 刺猬 | `fow/web/avatars/avatar-17.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-18` | 梅花鹿 | `fow/web/avatars/avatar-18.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-19` | 树懒 | `fow/web/avatars/avatar-19.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
| `avatar-20` | 小机器人 | `fow/web/avatars/avatar-20.svg` | 项目原创矢量 SVG（灵感参考扁平卡通风格，无第三方外部抓取素材） | 随 Frame Our Work 仓库及离线安装包随附分发，无外部 CDN 或第三方归属限制 |
