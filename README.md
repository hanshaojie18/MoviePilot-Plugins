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
| [即将上映 (`UpcomingDiscover`)](./plugins.v3/upcomingdiscover/README.md) | `v1.0.2` | 本周内 / 下周 / 近一月 / 近三月即将上映电影与新首播正剧，默认过滤短剧与非正剧杂项，含倒计时及平台筛选 |

## 声明

- 两款插件均仅使用公开数据源（Netflix Tudum 公开榜单 TSV、TMDB API），无需账号 Cookie 或登录凭据。
- 本仓库与 Netflix、TMDB、MoviePilot 官方无隶属关系，仅供学习交流与个人媒体库管理使用。
