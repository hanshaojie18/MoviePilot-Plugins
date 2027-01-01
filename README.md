# MoviePilot-Plugins

个人维护的 MoviePilot v3 第三方插件仓库（MIT License）。

## 添加到插件市场

在 MoviePilot **设定 → 系统 → 插件市场仓库**（`PLUGIN_MARKET`）中添加：

```text
https://github.com/hanshaojie18/MoviePilot-Plugins
```

## 插件列表

| 插件 | 版本 | 说明 |
| --- | --- | --- |
| [Netflix 探索 (`NetflixDiscover`)](./plugins.v3/netflixdiscover/README.md) | `v1.0.2` | Netflix Tudum 官方每周 Top 10 榜单（默认新加坡）+ TMDB 多维筛选 |
| [即将上映 (`UpcomingDiscover`)](./plugins.v3/upcomingdiscover/README.md) | `v1.0.4` | 查看即将上映的电影和首播剧集，显示倒计时，支持按国内平台、央视卫视、院线和海外流媒体筛选 |
| [正在热播 (`HotAiringDiscover`)](./plugins.v3/hotairingdiscover/README.md) | `v1.0.1` | 查看近 7、30、90 天新片新剧及本周在播更新，按热度、评分或日期排序，默认深度过滤短剧与非正剧 |

## 声明

- 三款插件使用 TMDB API，Netflix 探索还使用 Netflix Tudum 公开榜单 TSV。请在 MoviePilot 中配置 TMDB API，无需提供流媒体账号或 Cookie。
- 本仓库与 Netflix、TMDB、MoviePilot 官方无隶属关系，仅供学习交流与个人媒体库管理使用。
