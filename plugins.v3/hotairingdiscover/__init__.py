import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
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
HOT_ICON_URL = "https://raw.githubusercontent.com/hanshaojie18/MoviePilot-Plugins/main/icons/HotAiringDiscover.png"

MTYPE_OPTIONS = [
    ("all", "全部"),
    ("tv", "剧集"),
    ("movie", "电影"),
    ("anime", "动漫"),
    ("doc", "纪录片"),
]

WINDOW_OPTIONS = [
    ("week", "本周新播(7天)"),
    ("month", "本月热播(30天)"),
    ("on_air", "本周在播更新"),
    ("quarter", "近一季(90天)"),
]

SORT_OPTIONS = [
    ("popularity", "热度优先"),
    ("rating", "高分优先"),
    ("date_desc", "最新开播"),
]

WINDOW_DAYS = {"week": 7, "month": 30, "on_air": 30, "quarter": 90}
MIN_VOTES = {"week": 10, "month": 20, "on_air": 20, "quarter": 30}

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
    ("cn_all", "国产全部"),
    ("cn_tencent", "腾讯视频"),
    ("cn_iqiyi", "爱奇艺"),
    ("cn_youku", "优酷"),
    ("cn_mango", "芒果TV"),
    ("cn_tv", "央视/卫视"),
    ("netflix", "Netflix"),
    ("apple", "Apple TV+"),
    ("disney", "Disney+"),
    ("hbo", "HBO/Max"),
    ("prime", "Prime Video"),
    ("theater", "院线大片"),
    ("digital", "数字/流媒体"),
]

CN_NETWORKS = {
    "cn_tencent": "2007",
    "cn_iqiyi": "1330",
    "cn_youku": "1419",
    "cn_mango": "1631",
    "cn_tv": "1363|521|952|1056|989|455",
}
ALL_CN_NETWORKS = "|".join(CN_NETWORKS.values())

# Each pair contains TV networks and movie watch providers, respectively.
STREAMING_IDS = {
    "netflix": ("213", "8"),
    "apple": ("2552", "350"),
    "disney": ("2739", "337"),
    "hbo": ("49|3186", "1899|384"),
    "prime": ("1024", "9|119"),
}
DIGITAL_NETWORKS = "|".join(tv for tv, _ in STREAMING_IDS.values()) + "|" + ALL_CN_NETWORKS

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

TV_SCRIPTED_TYPES = "4|2"
TV_EXCLUDE_GENRES_BASE = ["10763", "10764", "10766", "10767"]
TV_SHORT_EXCLUDE_KEYWORDS = "263548|390807|309328|382841|381124|389889|381432|356974"
MOVIE_SHORT_EXCLUDE_KEYWORDS = "263548|390807|309328|381432"

NON_DRAMA_TITLE_RE = re.compile(
    r"微短剧|竖屏短剧|竖屏剧|短剧|泡面番|寒假班|暑假班|网课|公开课|教学视频|演讲与口才|晚会|春晚|跨年演唱会|颁奖典礼|颁奖礼|花絮|先导片|预告片|特别企划",
    re.IGNORECASE,
)

SHORT_KW_NAMES = {
    "short film",
    "short",
    "documentary short",
    "micro-drama",
    "microdrama",
    "tencent video micro-dramas",
    "vertical video",
    "web mini series",
    "mini-drama",
}

MAINSTREAM_NETS = {
    "netflix", "apple tv+", "disney+", "hbo", "max", "prime video", "amazon",
    "hulu", "paramount+", "peacock", "fx", "amc", "bbc one", "bbc two", "itv",
    "tvn", "jtbc", "sbs", "kbs2", "mbc", "ena", "ocn", "tvb jade",
    "youku", "tencent video", "iqiyi", "mango tv", "cctv",
    "hunan tv", "dragon tv", "zhejiang tv", "jiangsu tv", "beijing tv",
    "cctv-1", "cctv-8", "hunan television", "dragon television",
    "zhejiang television", "beijing television",
    "nhk", "fuji tv", "tbs", "tv asahi", "nippon tv", "pts",
}

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

_DISCOVER_CACHE: TTLCache = TTLCache(maxsize=256, ttl=1800)
_CACHE_LOCK = threading.Lock()
_DETAIL_CACHE: TTLCache = TTLCache(maxsize=1024, ttl=86400)
_DETAIL_CACHE_LOCK = threading.Lock()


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


def _date_params(window: str, today: date, is_movie: bool) -> Dict[str, str]:
    if window == "on_air" and not is_movie:
        return {
            "air_date.gte": (today - timedelta(days=7)).isoformat(),
            "air_date.lte": today.isoformat(),
            "first_air_date.gte": (today - timedelta(days=365)).isoformat(),
        }
    key = "primary_release_date" if is_movie else "first_air_date"
    start = today - timedelta(days=WINDOW_DAYS.get(window, 7))
    return {f"{key}.gte": start.isoformat(), f"{key}.lte": today.isoformat()}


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
    if channel in CN_NETWORKS or channel in ("cn_all", "cn_stream"):
        if is_movie:
            return False
        params["with_networks"] = CN_NETWORKS.get(channel, ALL_CN_NETWORKS)
    elif channel in STREAMING_IDS:
        networks, providers = STREAMING_IDS[channel]
        if is_movie:
            params["with_watch_providers"] = providers
            params["watch_region"] = watch_region
        else:
            params["with_networks"] = networks
    elif channel == "theater":
        if not is_movie:
            return False
        params["with_release_type"] = "2|3"
    elif channel == "digital":
        if is_movie:
            params["with_release_type"] = "4"
        else:
            params["with_networks"] = DIGITAL_NETWORKS
    return True


def _airing_badge(release_str: str, today: date, is_movie: bool, window: str) -> str:
    if window == "on_air" and not is_movie:
        return f"[本周更新 · 首播 {release_str} · 剧集]" if release_str else "[本周更新 · 剧集]"
    kind = "电影" if is_movie else "剧集"
    verb = "上映" if is_movie else "开播"
    try:
        days = (today - date.fromisoformat(release_str)).days
    except ValueError:
        return f"[正在热播 · {kind}]"
    status = f"今日{verb}" if days <= 0 else f"{verb} {days} 天"
    return f"[{status} · {release_str} · {kind}]"


class HotAiringDiscover(_PluginBase):
    """追踪近期首播、在播更新的剧集与热映电影。"""

    plugin_name = "正在热播"
    plugin_desc = "实时追踪本周（近7天）与本月（近30天）开播或正在连载更新的热门剧集与热映电影，默认过滤短剧与非正剧杂项，支持爱优腾芒/央视卫视/海外流媒体细分筛选，点击直达 TMDB 订阅。"
    plugin_icon = HOT_ICON_URL
    plugin_version = "1.0.1"
    plugin_author = "hansh"
    author_url = "https://github.com/hanshaojie18/MoviePilot-Plugins"
    plugin_config_prefix = "hotairingdiscover_"
    plugin_order = 96
    auth_level = 1

    _enabled: bool = True
    _hide_no_poster: bool = True
    _filter_short_dramas: bool = True
    _strict_cn_short_filter: bool = True
    _watch_region: str = "US"

    def init_plugin(self, config: dict = None):
        if config is not None:
            self._enabled = bool(config.get("enabled", True))
            self._hide_no_poster = bool(config.get("hide_no_poster", True))
            self._filter_short_dramas = bool(config.get("filter_short_dramas", True))
            self._strict_cn_short_filter = bool(config.get("strict_cn_short_filter", True))
            raw_region = str(config.get("watch_region") or "US").strip().upper()
            self._watch_region = raw_region if re.match(r"^[A-Z]{2}$", raw_region) else "US"
        else:
            self._enabled = True
            self._hide_no_poster = True
            self._filter_short_dramas = True
            self._strict_cn_short_filter = True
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
                "path": "/hot_airing_discover",
                "endpoint": self.hot_airing_discover,
                "methods": ["GET"],
                "summary": "正在热播探索数据源",
                "description": "获取近期首播或更新的剧集与热映电影",
            },
            {
                "path": "/health",
                "endpoint": self.health_endpoint,
                "methods": ["GET"],
                "summary": "正在热播插件健康检查",
                "description": "返回插件状态、日期、过滤配置及 DiscoverMediaSource 字段列表",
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
                                "props": {"cols": 12, "md": 3},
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
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "filter_short_dramas",
                                            "label": "过滤短剧与非正剧",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "strict_cn_short_filter",
                                            "label": "严格过滤无时长国产短剧",
                                        },
                                    }
                                ],
                            },
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 3},
                                "content": [
                                    {
                                        "component": "VSwitch",
                                        "props": {
                                            "model": "hide_no_poster",
                                            "label": "隐藏无海报条目",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                    {
                        "component": "VRow",
                        "content": [
                            {
                                "component": "VCol",
                                "props": {"cols": 12, "md": 4},
                                "content": [
                                    {
                                        "component": "VTextField",
                                        "props": {
                                            "model": "watch_region",
                                            "label": "流媒体默认地区（如 US/SG/HK）",
                                            "placeholder": "US",
                                        },
                                    }
                                ],
                            },
                        ],
                    },
                ],
            }
        ], {
            "enabled": True,
            "filter_short_dramas": True,
            "strict_cn_short_filter": True,
            "hide_no_poster": True,
            "watch_region": "US",
        }

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self):
        pass

    def _tmdb_get(self, path: str, params: dict, timeout: int = 12) -> Optional[dict]:
        api_key = getattr(settings, "TMDB_API_KEY", None)
        domain = getattr(settings, "TMDB_API_DOMAIN", "api.tmdb.org") or "api.tmdb.org"
        if not api_key:
            logger.error("HotAiringDiscover: TMDB_API_KEY 未配置")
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
                logger.warning(f"HotAiringDiscover TMDB 请求失败 {path}: HTTP {code}")
                return None
            return res.json()
        except Exception as err:
            logger.warning(f"HotAiringDiscover TMDB 请求异常 {path}: {type(err).__name__}")
            return None

    def _fetch_detail_meta(self, is_movie: bool, tmdb_id: int) -> Optional[dict]:
        cache_key = ("movie" if is_movie else "tv", tmdb_id)
        with _DETAIL_CACHE_LOCK:
            cached = _DETAIL_CACHE.get(cache_key)
        if cached is not None:
            return cached

        path = f"/movie/{tmdb_id}" if is_movie else f"/tv/{tmdb_id}"
        append_fields = "keywords" if is_movie else "keywords,season/1"
        data = self._tmdb_get(path, {"append_to_response": append_fields}, timeout=8)
        if not data:
            return None

        kw_block = data.get("keywords") or {}
        raw_kws = kw_block.get("keywords") if is_movie else kw_block.get("results")
        kw_names = {(k.get("name") or "").strip().lower() for k in (raw_kws or []) if k.get("name")}
        if is_movie:
            meta = {
                "runtime": data.get("runtime"),
                "kw_names": kw_names,
            }
        else:
            runtimes = [
                int(x)
                for x in (data.get("episode_run_time") or [])
                if isinstance(x, (int, float)) and x > 0
            ]
            for ep_key in ("last_episode_to_air", "next_episode_to_air"):
                ep_rt = (data.get(ep_key) or {}).get("runtime")
                if isinstance(ep_rt, (int, float)) and ep_rt > 0:
                    runtimes.append(int(ep_rt))
            for ep in ((data.get("season/1") or {}).get("episodes") or []):
                ep_rt = ep.get("runtime")
                if isinstance(ep_rt, (int, float)) and ep_rt > 0:
                    runtimes.append(int(ep_rt))
            meta = {
                "episode_run_time": runtimes,
                "type": (data.get("type") or "").strip().lower(),
                "networks": {(n.get("name") or "").strip().lower() for n in (data.get("networks") or []) if n.get("name")},
                "origin_country": {(c or "").strip().upper() for c in (data.get("origin_country") or []) if c},
                "vote_count": int(data.get("vote_count") or 0),
                "kw_names": kw_names,
            }

        with _DETAIL_CACHE_LOCK:
            _DETAIL_CACHE[cache_key] = meta
        return meta

    def _passes_detail_filter(self, item: dict, mtype: str, meta: Optional[dict]) -> bool:
        """Fail-open on missing runtime/meta so incomplete details alone do not exclude a title."""
        if meta is None:
            return True
        kw_names = meta.get("kw_names") or set()
        if kw_names & SHORT_KW_NAMES:
            return False

        if item["is_movie"]:
            rt = meta.get("runtime")
            if isinstance(rt, (int, float)) and 0 < rt < 55:
                return False
            return True

        # Reject short-drama networks even when runtime is missing.
        nets = meta.get("networks") or set()
        if any(term in net for net in nets for term in ("short drama", "micro-drama", "microdrama")):
            return False
        tv_type = meta.get("type") or ""
        if mtype in ("tv", "all") and tv_type and tv_type not in ("scripted", "miniseries"):
            return False
        runtimes = meta.get("episode_run_time") or []
        is_cn = "CN" in (meta.get("origin_country") or set())
        if runtimes:
            if mtype == "anime":
                min_ok = 10
            elif is_cn:
                min_ok = 25
            else:
                min_ok = 20
            if max(runtimes) < min_ok:
                return False
        elif self._strict_cn_short_filter and is_cn and mtype in ("tv", "all"):
            # Already-aired CN micro-dramas often omit all episode runtimes and have zero TMDB votes.
            if int(meta.get("vote_count") or 0) == 0:
                return False
        if "web series" in kw_names and not (nets & MAINSTREAM_NETS):
            return False
        return True

    def _filter_candidates_by_detail(self, items: List[dict], mtype: str) -> List[dict]:
        if not items:
            return items
        misses = []
        meta_map: Dict[Tuple[bool, int], Optional[dict]] = {}
        with _DETAIL_CACHE_LOCK:
            for it in items:
                ck = ("movie" if it["is_movie"] else "tv", it["tmdb_id"])
                if ck in _DETAIL_CACHE:
                    meta_map[(it["is_movie"], it["tmdb_id"])] = _DETAIL_CACHE[ck]
                else:
                    misses.append(it)

        if misses:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futures = [
                    (it, pool.submit(self._fetch_detail_meta, it["is_movie"], it["tmdb_id"]))
                    for it in misses
                ]
                for it, fut in futures:
                    try:
                        meta_map[(it["is_movie"], it["tmdb_id"])] = fut.result(timeout=10)
                    except Exception:
                        meta_map[(it["is_movie"], it["tmdb_id"])] = None

        kept: List[dict] = []
        for it in items:
            if self._passes_detail_filter(it, mtype, meta_map.get((it["is_movie"], it["tmdb_id"]))):
                kept.append(it)
        return kept

    def _fetch_kind(
        self,
        is_movie: bool,
        mtype: str,
        today: date,
        window: str,
        sort: str,
        region: str,
        channel: str,
        genre: Optional[str],
        page: int,
    ) -> List[dict]:
        endpoint = "/discover/movie" if is_movie else "/discover/tv"
        params: Dict[str, Any] = {
            "page": page,
            "include_adult": "false",
            "sort_by": "vote_average.desc" if sort == "rating" else "popularity.desc",
            **_date_params(window, today, is_movie),
        }
        if sort == "rating":
            params["vote_count.gte"] = MIN_VOTES.get(window, 10)

        if not _apply_channel_params(params, channel, is_movie, self._watch_region):
            return []

        if region and region != "ALL":
            origin_str = REGION_COUNTRY_MAP.get(region)
            if origin_str and "with_origin_country" not in params:
                params["with_origin_country"] = origin_str

        genre_ids = _resolve_genre_ids(mtype, is_movie, genre)
        if genre_ids:
            params["with_genres"] = ",".join(genre_ids)

        # Layer 1: TMDB server-side exclusion of non-drama types, non-scripted genres & short-drama keywords
        if self._filter_short_dramas:
            if is_movie:
                params["without_keywords"] = MOVIE_SHORT_EXCLUDE_KEYWORDS
            else:
                if mtype in ("tv", "all"):
                    params["with_type"] = TV_SCRIPTED_TYPES
                    excl_genres = list(TV_EXCLUDE_GENRES_BASE)
                    if mtype == "tv" and genre != "16":
                        excl_genres.append("16")
                    params["without_genres"] = "|".join(excl_genres)
                params["without_keywords"] = TV_SHORT_EXCLUDE_KEYWORDS

        data = self._tmdb_get(endpoint, params)
        raw_results = (data or {}).get("results") or []
        if sort == "rating" and data is not None and len(raw_results) < 5:
            retry = self._tmdb_get(endpoint, {**params, "vote_count.gte": 2})
            if retry is not None:
                raw_results = retry.get("results") or []
        out: List[dict] = []
        for entry in raw_results:
            tid = entry.get("id")
            if not tid:
                continue
            title = (entry.get("title") if is_movie else entry.get("name")) or ""
            orig = (entry.get("original_title") if is_movie else entry.get("original_name")) or ""
            rel_date = (entry.get("release_date") if is_movie else entry.get("first_air_date")) or ""
            overview = (entry.get("overview") or "").strip()

            # Layer 2: Drop unclassified empty-genre noise & explicit short-drama/course/promo text
            if self._filter_short_dramas:
                if not (entry.get("genre_ids") or []):
                    continue
                if NON_DRAMA_TITLE_RE.search(title) or NON_DRAMA_TITLE_RE.search(overview):
                    continue

            out.append(
                {
                    "is_movie": is_movie,
                    "tmdb_id": int(tid),
                    "title": title or orig,
                    "year": _extract_year(rel_date),
                    "release_date": rel_date,
                    "popularity": float(entry.get("popularity") or 0.0),
                    "poster_path": f"{TMDB_IMAGE_BASE}{entry['poster_path']}" if entry.get("poster_path") else None,
                    "vote_average": float(entry.get("vote_average") or 0.0),
                    "overview": overview,
                }
            )
        return out

    def hot_airing_discover(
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
                bool(self._filter_short_dramas),
                bool(self._strict_cn_short_filter),
                self._watch_region,
            )
            with _CACHE_LOCK:
                cached_items = _DISCOVER_CACHE.get(cache_key)
            if cached_items is not None:
                return Response(success=True, data=cached_items)

            raw_items: List[dict] = []
            for is_movie in (True, False):
                if (is_movie and mtype == "tv") or (not is_movie and mtype == "movie"):
                    continue
                raw_items.extend(self._fetch_kind(
                    is_movie, mtype, today, window, sort, region, channel, genre, page
                ))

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

            # Layers 3–4: Check cached types, runtimes, keywords and networks.
            if self._filter_short_dramas:
                dedup = self._filter_candidates_by_detail(dedup, mtype)

            if sort == "rating":
                dedup.sort(key=lambda x: (-x["vote_average"], -x["popularity"]))
            elif sort == "date_desc":
                dedup.sort(key=lambda x: (x["release_date"], x["popularity"]), reverse=True)
            else:
                dedup.sort(key=lambda x: (-x["popularity"], x["release_date"] or "9999-12-31"))

            results: List[MediaInfo] = []
            for it in dedup:
                badge = _airing_badge(it["release_date"], today, it["is_movie"], window)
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
                        vote_average=round(it["vote_average"], 1),
                        overview=ov,
                    )
                )

            if results:
                with _CACHE_LOCK:
                    _DISCOVER_CACHE[cache_key] = results
            return Response(success=True, data=results)
        except Exception as err:
            logger.error(f"HotAiringDiscover 查询异常: {type(err).__name__}")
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
                "filter_short_dramas": self._filter_short_dramas,
                "strict_cn_short_filter": self._strict_cn_short_filter,
                "watch_region": self._watch_region,
                "cache_size": cache_size,
                "discover_source_fields": list(DiscoverMediaSource.model_fields.keys()),
            },
        )

    @staticmethod
    def hot_airing_filter_ui() -> List[dict]:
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
        hot_airing_source = DiscoverMediaSource(
            name="正在热播",
            media_source=MediaSource.TMDB,
            mediaid_prefix="hotairing",
            api_path=f"plugin/HotAiringDiscover/hot_airing_discover?apikey={settings.API_TOKEN}",
            filter_params={
                "mtype": "all",
                "window": "week",
                "sort": "popularity",
                "region": "ALL",
                "channel": "all",
                "genre": None,
            },
            filter_ui=self.hot_airing_filter_ui(),
        )
        if not event_data.extra_sources:
            event_data.extra_sources = [hot_airing_source]
        else:
            event_data.extra_sources.append(hot_airing_source)
