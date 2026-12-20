# Netflix 探索 (`NetflixDiscover`)

为 MoviePilot v3「探索」页新增 **Netflix** 数据源，融合 **Netflix Tudum 官方每周 Top 10 榜单** 与 **TMDB 片库多维筛选**，点击海报直达原生 TMDB 详情与订阅。

## 主要功能

- **默认视图**：新加坡（`SG`）本周官方 Top 10 剧集（免登录、免 Cookie、零爬虫风控）
- **榜单与排序**：官方周榜 Top 10 / 最热正映 / Netflix 原创 / 最新上线 / 即将上线 / 高分好评
- **支持地区**：新加坡、全球、美国、中国香港、中国台湾、日本、韩国、英国
- **筛选维度**：种类（剧集 / 电影 / 动漫 / 纪录片 / 综艺真人秀）、出品国家、类型、年份
- **自动更新**：内置每日 `05:30`、`17:30` 定时任务自动抓取最新周榜并持久化缓存到 `/config/plugins/NetflixDiscover`

## 接口

- `GET /api/v1/plugin/NetflixDiscover/netflix_discover`
- `GET /api/v1/plugin/NetflixDiscover/refresh_top10`
- `GET /api/v1/plugin/NetflixDiscover/health`

## 更新记录

- **v1.0.1**：优化冒号副标题匹配精度（如 `Special Ops: Lioness`），引入匹配器版本缓存失效机制，适配 GitHub 插件市场安装。
- **v1.0.0**：首版上线。
