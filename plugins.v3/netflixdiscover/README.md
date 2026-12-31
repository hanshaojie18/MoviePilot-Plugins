# Netflix 探索 (`NetflixDiscover`)

为 MoviePilot v3「探索」页新增 **Netflix** 数据源，融合 **Netflix Tudum 官方每周 Top 10 榜单** 与 **TMDB 片库多维筛选**，点击海报直达原生 TMDB 详情与订阅。

## 主要功能

- **默认视图**：新加坡（`SG`）本周官方 Top 10 剧集（免登录、免 Cookie）
- **榜单与排序**：官方周榜 Top 10 / 最热正映 / Netflix 原创 / 最新上线 / 即将上线 / 高分好评
- **支持地区**：新加坡、全球、美国、中国香港、中国台湾、日本、韩国、英国
- **筛选维度**：种类（剧集 / 电影 / 动漫 / 纪录片 / 综艺真人秀）、出品国家、类型、年份
- **多用户兼容**：缓存路径使用宿主标准 `self.get_data_path()`，适配不同容器挂载目录
- **自动更新**：内置每日 `05:30`、`17:30` 定时任务自动抓取最新周榜

## 安装与依赖

1. 将仓库 `https://github.com/hanshaojie18/MoviePilot-Plugins` 添加至 `PLUGIN_MARKET`；
2. 在插件市场搜索 **Netflix 探索** 安装并启用；
3. 依赖：MoviePilot 实例可正常访问 TMDB API 与 `www.netflix.com/tudum/top10/data/`。

## 接口

- `GET /api/v1/plugin/NetflixDiscover/netflix_discover`
- `GET /api/v1/plugin/NetflixDiscover/refresh_top10`
- `GET /api/v1/plugin/NetflixDiscover/health`

## 更新记录

- **v1.0.2**：改用唯一标签标识 `mediaid_prefix="netflix"` 避免与其它探索插件冲突；缓存路径改为宿主标准 `get_data_path()`；改用仓库自托管图标。
- **v1.0.1**：优化冒号副标题匹配精度（如 `Special Ops: Lioness`），适配 GitHub 插件市场安装。
- **v1.0.0**：首版上线。
