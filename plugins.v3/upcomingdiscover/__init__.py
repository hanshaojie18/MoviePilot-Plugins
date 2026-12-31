import re
import threading
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from cachetools import TTLCache

from app.plugins import _PluginBase
from app.schemas import DiscoverMediaSource, DiscoverSourceEventData, MediaInfo, Response
from app.schemas.types import ChainEventType, MediaSource, MediaType
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.network import RequestUtils

TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
CALENDAR_ICON_URL = "https://raw.githubusercontent.com/hanshaojie18/MoviePilot-Plugins/main/icons/UpcomingDiscover.png"

MTYPE_OPTIONS = [
    ("all", "全部"),
    ("movie", "电影"),
    ("tv", "剧集"),
    ("anime", "动漫"),
    ("doc", "纪录片"),
]

WINDOW_OPTIONS = [
    ("week", "本周内(7天)"),
    ("month", "近一月(30天)"),
    ("next_week", "下周(8-14天)"),
    ("quarter", "近三月(90天)"),
]

SORT_OPTIONS = [
    ("popularity", "按热度优先"),
    ("date_asc", "按上映时间(近→远)"),
]

REGION_OPTIONS = [
    ("ALL", "全部"),
    ("CN", "华语"),
    ("US", "欧美"),
    ("KR", "韩国"),
    ("JP", "日本"),
    ("EU", "欧洲"),
    ("SEA", "东南亚"),
]

REGION_COUNTRY_MAP = {
    "CN": "CN|HK|TW",
    "US": "US|GB|CA|AU",
    "KR": "KR",
    "JP": "JP",
    "EU": "FR|DE|ES|IT|SE|DK|NO|NL|PL|BE",
    "SEA": "TH|SG|ID|MY|PH|VN",
}

CHANNEL_OPTIONS = [
    ("all", "全部"),
    ("theater", "院线大片"),
    ("digital", "数字/流媒体"),
    ("netflix", "Netflix"),
    ("apple", "Apple TV+"),
    ("disney", "Disney+"),
    ("hbo", "HBO/Max"),
    ("prime", "Prime Video"),
    ("cn_stream", "国产网播"),
]

GENRE_OPTIONS = [
    ("action", "动作冒险"),
    ("scifi", "科幻奇幻"),
    ("18", "剧情"),
    ("35", "喜剧"),
    ("80", "犯罪"),
    ("9648", "悬疑惊悚"),
    ("10749", "爱情"),
    ("27", "恐怖"),
    ("16", "动画"),
    ("99", "纪录片"),
]

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

_DISCOVER_CACHE: TTLCache = TTLCache(maxsize=256, ttl=1800)
_CACHE_LOCK = threading.Lock()


def _build_chip_row(label: str, model: str, options: List[Tuple[str, str]]) -> dict:
    return {
        "component": "div",
        "props": {"class": "flex justify-start items-center"},
        "content": [
            {
                "component": "div",
                "props": {"class": "mr-5", "style": "min-width: 64px;"},
                "content": [{"component": "VLabel", "text": label}],
            },
            {
                "component": "VChipGroup",
                "props": {"model": model},
                "content": [
                    {
                        "component": "VChip",
                        "props": {"filter": True, "tile": True, "value": val},
                        "text": text,
                    }
                    for val, text in options
                ],
            },
        ],
    }


def _compute_window(window: str, today: date) -> Tuple[date, date]:
    if window == "next_week":
        return today + timedelta(days=8), today + timedelta(days=14)
    if window == "month":
        return today, today + timedelta(days=30)
    if window == "quarter":
        return today, today + timedelta(days=90)
    return today, today + timedelta(days=7)


def _extract_year(date_str: str) -> str:
    if date_str and len(date_str) >= 4:
        return date_str[:4]
    return ""


def _resolve_genre_ids(mtype: str, is_movie: bool, genre: Optional[str]) -> List[str]:
    ids: List[str] = []
    if mtype == "anime":
        ids.append("16")
    elif mtype == "doc":
        ids.append("99")

    if genre:
        if genre == "action":
            ids.append("28" if is_movie else "10759")
        elif genre == "scifi":
            ids.append("878" if is_movie else "10765")
        elif genre == "27" and not is_movie:
            ids.append("9648")
        elif genre == "10749" and not is_movie:
            ids.append("18")
        else:
            ids.append(str(genre))

    seen = set()
    out: List[str] = []
    for gid in ids:
        if gid not in seen:
            seen.add(gid)
            out.append(gid)
    return out


def _apply_channel_params(params: Dict[str, Any], channel: str, is_movie: bool, watch_region: str = "US") -> bool:
    """Apply channel/platform TMDB filters. Returns False if channel is unsupported for this media type."""
    if not channel or channel == "all":
        return True
    if channel == "theater":
        if not is_movie:
            return False
        params["with_release_type"] = "2|3"
        return True
    if channel == "digital":
        if is_movie:
            params["with_release_type"] = "4"
        else:
            params["with_networks"] = "213|2552|2739|49|3186|1024|2007|1330|1419|1631"
        return True
    if channel == "netflix":
        if is_movie:
            params["with_watch_providers"] = "8"
            params["watch_region"] = watch_region
        else:
            params["with_networks"] = "213"
        return True
    if channel == "apple":
        if is_movie:
            params["with_watch_providers"] = "350"
            params["watch_region"] = watch_region
        else:
            params["with_networks"] = "2552"
        return True
    if channel == "disney":
        if is_movie:
            params["with_watch_providers"] = "337"
            params["watch_region"] = watch_region
        else:
            params["with_networks"] = "2739"
        return True
    if channel == "hbo":
        if is_movie:
            params["with_watch_providers"] = "1899|384"
            params["watch_region"] = watch_region
        else:
            params["with_networks"] = "49|3186"
        return True
    if channel == "prime":
        if is_movie:
            params["with_watch_providers"] = "9|119"
            params["watch_region"] = watch_region
        else:
            params["with_networks"] = "1024"
        return True
    if channel == "cn_stream":
        if is_movie:
            params["with_origin_country"] = "CN|HK|TW"
            params["with_release_type"] = "4"
        else:
            params["with_networks"] = "2007|1330|1419|1631"
        return True
    return True


def _countdown_badge(release_str: str, today: date, is_movie: bool) -> str:
    kind = "电影" if is_movie else "剧集"
    if not release_str:
        return f"[即将上线 · {kind}]"
    try:
        rel_dt = datetime.strptime(release_str, "%Y-%m-%d").date()
        delta = (rel_dt - today).days
        if delta <= 0:
            return f"[今天上线 · {release_str} · {kind}]"
        return f"[还有 {delta} 天 · {release_str} {kind}上线]"
    except ValueError:
        return f"[{release_str} · {kind}]"


class UpcomingDiscover(_PluginBase):
    """即将上映探索插件：追踪本周内/下周/近一月/近三月电影与新首播剧集。"""

    plugin_name = "即将上映"
    plugin_desc = "实时追踪本周内、下周、近一月及近三月即将上映的电影与首播剧集，支持按院线/流媒体平台、地区、题材与热度/时间筛选，点击直达 TMDB 订阅。"
    plugin_icon = CALENDAR_ICON_URL
    plugin_version = "1.0.1"
    plugin_author = "hansh"
    author_url = "https://github.com/hanshaojie18/MoviePilot-Plugins"
    plugin_config_prefix = "upcomingdiscover_"
    plugin_order = 97
    auth_level = 1

    _enabled: bool = True
    _hide_no_poster: bool = True
    _watch_region: str = "US"

    def init_plugin(self, config: dict = None):
        if config is not None:
            self._enabled = bool(config.get("enabled", True))
            self._hide_no_poster = bool(config.get("hide_no_poster", True))
            raw_region = str(config.get("watch_region") or "US").strip().upper()
            self._watch_region = raw_region if re.match(r"^[A-Z]{2}$", raw_region) else "US"
        else:
            self._enabled = True
            self._hide_no_poster = True
            self._watch_region = "US"

        for domain in ("image.tmdb.org", "raw.githubusercontent.com"):
            if domain not in settings.SECURITY_IMAGE_DOMAINS:
                settings.SECURITY_IMAGE_DOMAINS.append(domain)

    def get_state(self) -> bool:
        return bool(self._enabled)

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {
                "path": "/upcoming_discover",
                "endpoint": self.upcoming_discover,
                "methods": ["GET"],
                "summary": "即将上映探索数据源",
                "description": "获取本周内/下周/近一月/近三月即将上映的电影与首播剧集",
            },
            {
                "path": "/health",
                "endpoint": self.health_endpoint,
                "methods": ["GET"],
                "summary": "即将上映插件健康检查",
                "description": "返回插件状态、日期、缓存规模及 DiscoverMediaSource 字段列表",
            },
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        return []

    def get_form(self) -> Tuple[List[dict], Dict[str, Any]]:
        return [
            {
                "component": "VForm",
                "content": [
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "enabled",
                                            "label": "启用插件",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "hide_no_poster",
                                            "label": "隐藏无海报冷门条目",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "watch_region",
                                            "label": "流媒体默认地区（如 US/SG/HK/TW）",
                                            "placeholder": "US",
                                        },
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        ], {"enabled": True, "hide_no_poster": True, "watch_region": "US"}

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self):
        pass

    def _tmdb_get(self, path: str, params: dict, timeout: int = 15) -> Optional[dict]:
        api_key = getattr(settings, "TMDB_API_KEY", None)
        domain = getattr(settings, "TMDB_API_DOMAIN", "api.tmdb.org") or "api.tmdb.org"
        if not api_key:
            logger.error("UpcomingDiscover: TMDB_API_KEY 未配置")
            return None
        full_params = {"api_key": api_key, "language": "zh-CN"}
        full_params.update(params)
        url = f"https://{domain}/3{path}"
        try:
            res = RequestUtils(headers=_HTTP_HEADERS, proxies=settings.PROXY, timeout=timeout).get_res(
                url, params=full_params
            )
            if res is None or res.status_code != 200:
                code = res.status_code if res is not None else "None"
                logger.warning(f"UpcomingDiscover TMDB 请求失败 {path}: HTTP {code}")
                return None
            return res.json()
        except Exception as err:
            logger.warning(f"UpcomingDiscover TMDB 请求异常 {path}: {err}")
            return None

    def _fetch_kind(
        self,
        is_movie: bool,
        mtype: str,
        start_dt: date,
        end_dt: date,
        region: str,
        channel: str,
        genre: Optional[str],
        page: int,
    ) -> List[dict]:
        endpoint = "/discover/movie" if is_movie else "/discover/tv"
        date_key = "primary_release_date" if is_movie else "first_air_date"
        params: Dict[str, Any] = {
            "page": page,
            "include_adult": "false",
            "sort_by": "popularity.desc",
            f"{date_key}.gte": start_dt.isoformat(),
            f"{date_key}.lte": end_dt.isoformat(),
        }

        if not _apply_channel_params(params, channel, is_movie, self._watch_region):
            return []

        if region and region != "ALL":
            origin_str = REGION_COUNTRY_MAP.get(region)
            if origin_str and "with_origin_country" not in params:
                params["with_origin_country"] = origin_str

        genre_ids = _resolve_genre_ids(mtype, is_movie, genre)
        if genre_ids:
            params["with_genres"] = ",".join(genre_ids)

        data = self._tmdb_get(endpoint, params)
        raw_results = (data or {}).get("results") or []
        out: List[dict] = []
        for entry in raw_results:
            tid = entry.get("id")
            if not tid:
                continue
            title = (entry.get("title") if is_movie else entry.get("name")) or ""
            orig = (entry.get("original_title") if is_movie else entry.get("original_name")) or ""
            rel_date = (entry.get("release_date") if is_movie else entry.get("first_air_date")) or ""
            out.append(
                {
                    "is_movie": is_movie,
                    "tmdb_id": int(tid),
                    "title": title or orig,
                    "year": _extract_year(rel_date),
                    "release_date": rel_date,
                    "popularity": float(entry.get("popularity") or 0.0),
                    "poster_path": f"{TMDB_IMAGE_BASE}{entry['poster_path']}" if entry.get("poster_path") else None,
                    "vote_average": round(float(entry.get("vote_average") or 0.0), 1),
                    "overview": (entry.get("overview") or "").strip(),
                }
            )
        return out

    def upcoming_discover(
        self,
        apikey: str = None,
        mtype: str = "all",
        window: str = "week",
        sort: str = "popularity",
        region: str = "ALL",
        channel: str = "all",
        genre: str = None,
        page: int = 1,
    ) -> Response:
        try:
            mtype = mtype or "all"
            window = window or "week"
            sort = sort or "popularity"
            region = (region or "ALL").upper()
            channel = channel or "all"
            page = int(page or 1)
            today = date.today()

            cache_key = (
                today.isoformat(),
                mtype,
                window,
                sort,
                region,
                channel,
                genre or "",
                page,
                bool(self._hide_no_poster),
                self._watch_region,
            )
            with _CACHE_LOCK:
                cached_items = _DISCOVER_CACHE.get(cache_key)
            if cached_items is not None:
                return Response(success=True, data=cached_items)

            start_dt, end_dt = _compute_window(window, today)

            raw_items: List[dict] = []
            if mtype == "movie":
                raw_items.extend(self._fetch_kind(True, mtype, start_dt, end_dt, region, channel, genre, page))
            elif mtype == "tv":
                raw_items.extend(self._fetch_kind(False, mtype, start_dt, end_dt, region, channel, genre, page))
            else:
                # all / anime / doc: merge movie + tv premieres
                raw_items.extend(self._fetch_kind(True, mtype, start_dt, end_dt, region, channel, genre, page))
                raw_items.extend(self._fetch_kind(False, mtype, start_dt, end_dt, region, channel, genre, page))

            # Deduplicate by (is_movie, tmdb_id)
            dedup: List[dict] = []
            seen = set()
            for it in raw_items:
                key = (it["is_movie"], it["tmdb_id"])
                if key in seen:
                    continue
                seen.add(key)
                dedup.append(it)

            if self._hide_no_poster:
                with_poster = [it for it in dedup if it.get("poster_path")]
                if len(with_poster) >= 5:
                    dedup = with_poster

            if sort == "date_asc":
                dedup.sort(key=lambda x: (x.get("release_date") or "9999-12-31", -x.get("popularity", 0.0)))
            else:
                dedup.sort(key=lambda x: (-x.get("popularity", 0.0), x.get("release_date") or "9999-12-31"))

            results: List[MediaInfo] = []
            for it in dedup:
                badge = _countdown_badge(it["release_date"], today, it["is_movie"])
                ov = f"{badge} {it['overview']}".strip()
                results.append(
                    MediaInfo(
                        type=MediaType.MOVIE if it["is_movie"] else MediaType.TV,
                        media_source=MediaSource.TMDB,
                        tmdb_id=it["tmdb_id"],
                        media_id=str(it["tmdb_id"]),
                        title=it["title"],
                        year=it["year"],
                        poster_path=it["poster_path"],
                        vote_average=it["vote_average"],
                        overview=ov,
                    )
                )

            if results:
                with _CACHE_LOCK:
                    _DISCOVER_CACHE[cache_key] = results
            return Response(success=True, data=results)
        except Exception as err:
            logger.error(f"UpcomingDiscover 查询异常: {err}")
            return Response(success=True, data=[])

    def health_endpoint(self, apikey: str = None) -> Response:
        with _CACHE_LOCK:
            cache_size = len(_DISCOVER_CACHE)
        return Response(
            success=True,
            data={
                "enabled": self.get_state(),
                "version": self.plugin_version,
                "today": date.today().isoformat(),
                "hide_no_poster": self._hide_no_poster,
                "watch_region": self._watch_region,
                "cache_size": cache_size,
                "discover_source_fields": list(DiscoverMediaSource.model_fields.keys()),
            },
        )

    @staticmethod
    def upcoming_filter_ui() -> List[dict]:
        return [
            _build_chip_row("种类", "mtype", MTYPE_OPTIONS),
            _build_chip_row("时间", "window", WINDOW_OPTIONS),
            _build_chip_row("排序", "sort", SORT_OPTIONS),
            _build_chip_row("地区", "region", REGION_OPTIONS),
            _build_chip_row("平台/渠道", "channel", CHANNEL_OPTIONS),
            _build_chip_row("题材", "genre", GENRE_OPTIONS),
        ]

    @eventmanager.register(ChainEventType.DiscoverSource)
    def discover_source(self, event: Event):
        if not self._enabled:
            return
        event_data: DiscoverSourceEventData = event.event_data
        upcoming_source = DiscoverMediaSource(
            name="即将上映",
            media_source=MediaSource.TMDB,
            mediaid_prefix="upcoming",
            api_path=f"plugin/UpcomingDiscover/upcoming_discover?apikey={settings.API_TOKEN}",
            filter_params={
                "mtype": "all",
                "window": "week",
                "sort": "popularity",
                "region": "ALL",
                "channel": "all",
                "genre": None,
            },
            filter_ui=self.upcoming_filter_ui(),
        )
        if not event_data.extra_sources:
            event_data.extra_sources = [upcoming_source]
        else:
            event_data.extra_sources.append(upcoming_source)
