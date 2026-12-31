import csv
import io
import json
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from apscheduler.triggers.cron import CronTrigger
from cachetools import TTLCache

from app.plugins import _PluginBase
from app.schemas import DiscoverMediaSource, DiscoverSourceEventData, MediaInfo, Response
from app.schemas.types import ChainEventType, MediaSource, MediaType
from app.sdk.config import settings
from app.sdk.events import Event, eventmanager
from app.sdk.logging import logger
from app.sdk.network import RequestUtils

TUDUM_GLOBAL_URL = "https://www.netflix.com/tudum/top10/data/all-weeks-global.tsv"
TUDUM_COUNTRIES_URL = "https://www.netflix.com/tudum/top10/data/all-weeks-countries.tsv"
TMDB_IMAGE_BASE = "https://image.tmdb.org/t/p/w500"
NETFLIX_ICON_URL = "https://raw.githubusercontent.com/hanshaojie18/MoviePilot-Plugins/main/icons/NetflixDiscover.png"

DEFAULT_CACHE_DIR = Path("/config/plugins/NetflixDiscover")

TOP10_MAX_AGE_SEC = 12 * 3600
TMDB_MATCH_TTL_SEC = 7 * 24 * 3600
MATCHER_VERSION = 2

MTYPE_OPTIONS = [
    ("tv", "剧集"),
    ("movie", "电影"),
    ("anime", "动漫"),
    ("doc", "纪录片"),
    ("reality", "综艺/真人秀"),
]

SORT_OPTIONS = [
    ("top10", "官方周榜 Top 10"),
    ("popular", "最热正映"),
    ("original", "Netflix 原创"),
    ("newest", "最新上线"),
    ("upcoming", "即将上线"),
    ("top_rated", "高分好评"),
]

REGION_OPTIONS = [
    ("SG", "新加坡"),
    ("GLOBAL", "全球"),
    ("US", "美国"),
    ("HK", "中国香港"),
    ("TW", "中国台湾"),
    ("JP", "日本"),
    ("KR", "韩国"),
    ("GB", "英国"),
]

REGION_LABELS = dict(REGION_OPTIONS)
TARGET_COUNTRY_ISOS = [code for code, _ in REGION_OPTIONS if code != "GLOBAL"]

ORIGIN_OPTIONS = [
    ("US", "美国"),
    ("KR", "韩国"),
    ("JP", "日本"),
    ("GB", "英国"),
    ("CN", "华语"),
    ("ES", "西班牙"),
    ("FR", "法国"),
    ("TH", "泰国"),
    ("DE", "德国"),
]

GENRE_OPTIONS = [
    ("18", "剧情"),
    ("action", "动作冒险"),
    ("35", "喜剧"),
    ("scifi", "科幻奇幻"),
    ("80", "犯罪"),
    ("9648", "悬疑"),
    ("53", "惊悚"),
    ("16", "动画"),
    ("99", "纪录片"),
    ("10764", "真人秀"),
]

YEAR_OPTIONS = [
    ("2026", "2026"),
    ("2025", "2025"),
    ("2024", "2024"),
    ("2023", "2023"),
    ("2022", "2022"),
    ("2021", "2021"),
    ("2020-2016", "2020-2016"),
    ("earlier", "更早"),
]

_HTTP_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}

_DISCOVER_CACHE: TTLCache = TTLCache(maxsize=256, ttl=1800)
_DISCOVER_CACHE_LOCK = threading.Lock()
_REFRESH_LOCK = threading.Lock()
_REFRESH_IN_PROGRESS = False


def _normalize_title(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (text or "").lower())


def _build_chip_row(label: str, model: str, options: List[Tuple[str, str]]) -> dict:
    return {
        "component": "div",
        "props": {"class": "flex justify-start items-center"},
        "content": [
            {
                "component": "div",
                "props": {"class": "mr-5", "style": "min-width: 56px;"},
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


def _extract_year(date_str: str) -> str:
    if date_str and len(date_str) >= 4:
        return date_str[:4]
    return ""


def _resolve_genre_ids(mtype: str, genre: Optional[str]) -> List[str]:
    is_movie = mtype == "movie"
    ids: List[str] = []
    if mtype == "anime":
        ids.append("16")
    elif mtype == "doc":
        ids.append("99")
    elif mtype == "reality":
        ids.append("10764")

    if genre:
        if genre == "action":
            ids.append("28" if is_movie else "10759")
        elif genre == "scifi":
            ids.append("878" if is_movie else "10765")
        elif genre == "10764" and is_movie:
            ids.append("99")
        elif genre == "53" and not is_movie:
            ids.append("9648")
        else:
            ids.append(str(genre))
    seen = set()
    out = []
    for gid in ids:
        if gid not in seen:
            seen.add(gid)
            out.append(gid)
    return out


class NetflixDiscover(_PluginBase):
    """Netflix 探索插件：官方每周 Top 10 榜单（默认新加坡）+ TMDB 片库多维筛选。"""

    plugin_name = "Netflix 探索"
    plugin_desc = "支持 Netflix 官方每周 Top 10 榜单（新加坡/全球/美/港/台/日/韩/英）与按地区、原创、类型、年份探索浏览，点击直达 TMDB 订阅。"
    plugin_icon = NETFLIX_ICON_URL
    plugin_version = "1.0.2"
    plugin_author = "hansh"
    author_url = "https://github.com/hanshaojie18/MoviePilot-Plugins"
    plugin_config_prefix = "netflixdiscover_"
    plugin_order = 98
    auth_level = 1

    _enabled: bool = True
    _top10_cache: Dict[str, Any] = {}
    _tmdb_match_cache: Dict[str, Any] = {}

    def init_plugin(self, config: dict = None):
        if config is not None:
            self._enabled = bool(config.get("enabled", True))
            refresh_now = bool(config.get("refresh_now", False))
        else:
            self._enabled = True
            refresh_now = False

        for domain in ("image.tmdb.org", "raw.githubusercontent.com"):
            if domain not in settings.SECURITY_IMAGE_DOMAINS:
                settings.SECURITY_IMAGE_DOMAINS.append(domain)

        self._cache_dir().mkdir(parents=True, exist_ok=True)
        self._load_caches()

        if refresh_now:
            self.update_config({"enabled": self._enabled, "refresh_now": False})
            self._spawn_background_refresh()
        elif not self._top10_cache.get("regions"):
            self._spawn_background_refresh()

    def get_state(self) -> bool:
        return bool(self._enabled)

    @staticmethod
    def get_command() -> List[Dict[str, Any]]:
        return []

    def get_api(self) -> List[Dict[str, Any]]:
        return [
            {
                "path": "/netflix_discover",
                "endpoint": self.netflix_discover,
                "methods": ["GET"],
                "summary": "Netflix 探索数据源",
                "description": "获取 Netflix 官方每周 Top 10 榜单或 TMDB 片库多维筛选数据",
            },
            {
                "path": "/refresh_top10",
                "endpoint": self.refresh_top10_endpoint,
                "methods": ["GET"],
                "summary": "刷新 Netflix Top 10 缓存",
                "description": "同步抓取 Netflix Tudum 最新周榜并匹配 TMDB 中文元数据",
            },
            {
                "path": "/health",
                "endpoint": self.health_endpoint,
                "methods": ["GET"],
                "summary": "Netflix 探索健康检查",
                "description": "返回周榜缓存状态、各地区条目数及接口 schema 信息",
            },
        ]

    def get_service(self) -> List[Dict[str, Any]]:
        if not self.get_state():
            return []
        return [
            {
                "id": "NetflixDiscoverRefreshTop10",
                "name": "Netflix Top 10 周榜定时刷新",
                "trigger": CronTrigger.from_crontab("30 5,17 * * *"),
                "func": self._refresh_top10_sync,
                "kwargs": {},
            }
        ]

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
                                            "model": "refresh_now",
                                            "label": "立即后台刷新周榜缓存",
                                        },
                                    }
                                ],
                            },
                        ],
                    }
                ],
            }
        ], {"enabled": True, "refresh_now": False}

    def get_page(self) -> List[dict]:
        return []

    def stop_service(self):
        pass

    # ------------------------------------------------------------------
    # Cache I/O
    # ------------------------------------------------------------------
    def _cache_dir(self) -> Path:
        try:
            return Path(self.get_data_path())
        except Exception:
            DEFAULT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            return DEFAULT_CACHE_DIR

    def _top10_cache_file(self) -> Path:
        return self._cache_dir() / "top10_cache.json"

    def _tmdb_match_cache_file(self) -> Path:
        return self._cache_dir() / "tmdb_match_cache.json"

    def _load_caches(self):
        top10_file = self._top10_cache_file()
        match_file = self._tmdb_match_cache_file()
        if top10_file.is_file():
            try:
                self._top10_cache = json.loads(top10_file.read_text(encoding="utf-8"))
            except Exception as err:
                logger.warning(f"NetflixDiscover 读取 top10_cache.json 失败: {err}")
                self._top10_cache = {}
        if match_file.is_file():
            try:
                self._tmdb_match_cache = json.loads(match_file.read_text(encoding="utf-8"))
            except Exception as err:
                logger.warning(f"NetflixDiscover 读取 tmdb_match_cache.json 失败: {err}")
                self._tmdb_match_cache = {}

    def _save_json_atomic(self, path: Path, payload: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    # ------------------------------------------------------------------
    # TMDB Helpers
    # ------------------------------------------------------------------
    def _tmdb_get(self, path: str, params: dict, timeout: int = 15) -> Optional[dict]:
        api_key = getattr(settings, "TMDB_API_KEY", None)
        domain = getattr(settings, "TMDB_API_DOMAIN", "api.tmdb.org") or "api.tmdb.org"
        if not api_key:
            logger.error("NetflixDiscover: TMDB_API_KEY 未配置")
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
                logger.warning(f"NetflixDiscover TMDB 请求失败 {path}: HTTP {code}")
                return None
            return res.json()
        except Exception as err:
            logger.warning(f"NetflixDiscover TMDB 请求异常 {path}: {err}")
            return None

    def _match_tmdb(self, media_kind: str, show_title: str) -> Optional[dict]:
        """Resolve a Netflix Tudum title to a TMDB item dict (with 7-day cache)."""
        cache_key = f"{media_kind}:{show_title}"
        now = time.time()
        cached_entry = self._tmdb_match_cache.get(cache_key)
        if (
            cached_entry
            and cached_entry.get("v") == MATCHER_VERSION
            and (now - cached_entry.get("cached_at", 0) < TMDB_MATCH_TTL_SEC)
        ):
            return cached_entry.get("item")

        endpoint = "/search/movie" if media_kind == "movie" else "/search/tv"
        queries = [show_title]
        if ":" in show_title:
            before, after = show_title.split(":", 1)
            before, after = before.strip(), after.strip()
            if len(after) >= 3 and after not in queries:
                queries.append(after)
            if len(before) >= 3 and before not in queries:
                queries.append(before)
        if " - " in show_title:
            before = show_title.split(" - ", 1)[0].strip()
            if len(before) >= 3 and before not in queries:
                queries.append(before)

        best_item = None
        best_score = -1.0
        target_norm = _normalize_title(show_title)
        current_year = date.today().year

        for q in queries:
            data = self._tmdb_get(endpoint, {"query": q, "page": 1, "include_adult": "false"})
            results = (data or {}).get("results") or []
            if not results:
                continue
            q_norm = _normalize_title(q)
            is_exact_query = (q == show_title)
            for cand in results[:10]:
                if media_kind == "movie":
                    c_title = cand.get("title") or ""
                    c_orig = cand.get("original_title") or ""
                    c_date = cand.get("release_date") or ""
                else:
                    c_title = cand.get("name") or ""
                    c_orig = cand.get("original_name") or ""
                    c_date = cand.get("first_air_date") or ""
                c_norms = {_normalize_title(c_title), _normalize_title(c_orig)}
                pop = float(cand.get("popularity") or 0.0)
                vote_count = float(cand.get("vote_count") or 0.0)
                score = min(pop, 200.0) * 0.6 + min(vote_count, 500.0) * 0.1
                if target_norm in c_norms:
                    score += 150.0
                elif any(target_norm and (target_norm in n or n in target_norm) for n in c_norms if n):
                    score += 55.0
                elif not is_exact_query and q_norm in c_norms:
                    score += 35.0
                if cand.get("poster_path"):
                    score += 40.0
                if c_date and len(c_date) >= 4:
                    try:
                        yr = int(c_date[:4])
                        if current_year - 2 <= yr <= current_year + 1:
                            score += 20.0
                    except ValueError:
                        pass
                if score > best_score:
                    best_score = score
                    best_item = {
                        "tmdb_id": int(cand["id"]),
                        "title": c_title or c_orig or show_title,
                        "original_title": c_orig or show_title,
                        "year": _extract_year(c_date),
                        "poster_path": f"{TMDB_IMAGE_BASE}{cand['poster_path']}" if cand.get("poster_path") else None,
                        "vote_average": round(float(cand.get("vote_average") or 0.0), 1),
                        "overview": (cand.get("overview") or "").strip(),
                    }
            if best_item and best_score >= 180.0:
                break

        self._tmdb_match_cache[cache_key] = {"v": MATCHER_VERSION, "cached_at": now, "item": best_item}
        return best_item

    # ------------------------------------------------------------------
    # Tudum Top 10 Fetching (Strictly UTF-8)
    # ------------------------------------------------------------------
    def _fetch_global_top10(self) -> Tuple[str, Dict[str, List[dict]]]:
        resp = requests.get(
            TUDUM_GLOBAL_URL,
            headers=_HTTP_HEADERS,
            proxies=settings.PROXY,
            timeout=30,
        )
        resp.raise_for_status()
        text = resp.content.decode("utf-8", errors="replace")
        rows = list(csv.DictReader(io.StringIO(text), delimiter="\t"))
        if not rows:
            raise ValueError("global TSV returned empty rows")
        latest_week = max((r.get("week") or "") for r in rows)
        tv_en, tv_non, mv_en, mv_non = [], [], [], []
        for r in rows:
            if r.get("week") != latest_week:
                continue
            cat = (r.get("category") or "").strip()
            entry = {
                "rank": int(r.get("weekly_rank") or 99),
                "show_title": (r.get("show_title") or "").strip(),
                "season_title": (r.get("season_title") or "").strip(),
                "weeks": int(r.get("cumulative_weeks_in_top_10") or 1),
                "category": cat,
                "week": latest_week,
            }
            if not entry["show_title"]:
                continue
            if cat == "TV (English)":
                tv_en.append(entry)
            elif cat == "TV (Non-English)":
                tv_non.append(entry)
            elif cat == "Films (English)":
                mv_en.append(entry)
            elif cat == "Films (Non-English)":
                mv_non.append(entry)

        tv_en.sort(key=lambda x: x["rank"])
        tv_non.sort(key=lambda x: x["rank"])
        mv_en.sort(key=lambda x: x["rank"])
        mv_non.sort(key=lambda x: x["rank"])

        def _interleave(a: List[dict], b: List[dict]) -> List[dict]:
            out = []
            for i in range(max(len(a), len(b))):
                if i < len(a):
                    out.append(a[i])
                if i < len(b):
                    out.append(b[i])
            return out

        return latest_week, {
            "tv": _interleave(tv_en, tv_non),
            "movie": _interleave(mv_en, mv_non),
        }

    def _fetch_countries_top10(self) -> Tuple[str, Dict[str, Dict[str, List[dict]]]]:
        latest_per_iso: Dict[str, str] = {}
        rows_per_iso: Dict[str, List[dict]] = {iso: [] for iso in TARGET_COUNTRY_ISOS}
        target_set = set(TARGET_COUNTRY_ISOS)

        with requests.get(
            TUDUM_COUNTRIES_URL,
            headers=_HTTP_HEADERS,
            proxies=settings.PROXY,
            timeout=60,
            stream=True,
        ) as resp:
            resp.raise_for_status()
            header: Optional[List[str]] = None
            for raw_line in resp.iter_lines(decode_unicode=False):
                if not raw_line:
                    continue
                line = raw_line.decode("utf-8", errors="replace")
                cols = line.split("\t")
                if header is None:
                    header = cols
                    continue
                if len(cols) < 8:
                    continue
                iso = cols[1].strip()
                if iso not in target_set:
                    continue
                wk = cols[2].strip()
                prev = latest_per_iso.get(iso)
                if prev is None or wk > prev:
                    latest_per_iso[iso] = wk
                    rows_per_iso[iso] = []
                if wk == latest_per_iso[iso]:
                    try:
                        rank = int(cols[4].strip())
                    except ValueError:
                        rank = 99
                    try:
                        weeks = int(cols[7].strip())
                    except ValueError:
                        weeks = 1
                    rows_per_iso[iso].append(
                        {
                            "rank": rank,
                            "category": cols[3].strip(),
                            "show_title": cols[5].strip(),
                            "season_title": cols[6].strip(),
                            "weeks": weeks,
                            "week": wk,
                        }
                    )

        overall_latest = max(latest_per_iso.values()) if latest_per_iso else ""
        structured: Dict[str, Dict[str, List[dict]]] = {}
        for iso, items in rows_per_iso.items():
            tv_items = sorted(
                [x for x in items if x["category"].lower().startswith("tv") and x["show_title"]],
                key=lambda x: x["rank"],
            )
            mv_items = sorted(
                [x for x in items if x["category"].lower().startswith("film") and x["show_title"]],
                key=lambda x: x["rank"],
            )
            structured[iso] = {"tv": tv_items, "movie": mv_items}
        return overall_latest, structured

    def _resolve_raw_list(self, region: str, media_kind: str, raw_items: List[dict]) -> List[dict]:
        region_name = REGION_LABELS.get(region, region)
        resolved: List[dict] = []
        seen_ids = set()
        for entry in raw_items:
            matched = self._match_tmdb(media_kind, entry["show_title"])
            if not matched:
                logger.debug(f"NetflixDiscover 未匹配 TMDB: {media_kind} {entry['show_title']}")
                continue
            tid = matched["tmdb_id"]
            if tid in seen_ids:
                continue
            seen_ids.add(tid)
            cat_note = ""
            if region == "GLOBAL":
                cat_note = " · 英语" if "Non-English" not in entry["category"] else " · 非英语"
            badge = f"[{region_name} Top 10 第{entry['rank']}名 · 累计{entry['weeks']}周{cat_note}]"
            ov = matched.get("overview") or ""
            resolved.append(
                {
                    "tmdb_id": tid,
                    "title": matched["title"],
                    "original_title": matched["original_title"],
                    "year": matched["year"],
                    "poster_path": matched["poster_path"],
                    "vote_average": matched["vote_average"],
                    "overview": f"{badge} {ov}".strip(),
                    "rank": entry["rank"],
                    "weeks": entry["weeks"],
                    "category": entry["category"],
                    "week": entry["week"],
                }
            )
        return resolved

    def _refresh_top10_sync(self) -> dict:
        global _REFRESH_IN_PROGRESS
        with _REFRESH_LOCK:
            _REFRESH_IN_PROGRESS = True
            try:
                started = time.time()
                logger.info("NetflixDiscover: 开始刷新 Netflix 官方 Tudum Top 10 缓存...")
                g_week, g_data = self._fetch_global_top10()
                c_week, c_data = self._fetch_countries_top10()
                latest_week = max(g_week or "", c_week or "")

                regions_resolved: Dict[str, Dict[str, List[dict]]] = {}
                counts: Dict[str, Dict[str, int]] = {}

                regions_resolved["GLOBAL"] = {
                    "tv": self._resolve_raw_list("GLOBAL", "tv", g_data["tv"]),
                    "movie": self._resolve_raw_list("GLOBAL", "movie", g_data["movie"]),
                }
                counts["GLOBAL"] = {
                    "tv": len(regions_resolved["GLOBAL"]["tv"]),
                    "movie": len(regions_resolved["GLOBAL"]["movie"]),
                }

                for iso in TARGET_COUNTRY_ISOS:
                    raw = c_data.get(iso) or {"tv": [], "movie": []}
                    regions_resolved[iso] = {
                        "tv": self._resolve_raw_list(iso, "tv", raw["tv"]),
                        "movie": self._resolve_raw_list(iso, "movie", raw["movie"]),
                    }
                    counts[iso] = {
                        "tv": len(regions_resolved[iso]["tv"]),
                        "movie": len(regions_resolved[iso]["movie"]),
                    }

                now = time.time()
                self._tmdb_match_cache = {
                    k: v
                    for k, v in self._tmdb_match_cache.items()
                    if now - v.get("cached_at", 0) < TMDB_MATCH_TTL_SEC
                }
                self._save_json_atomic(self._tmdb_match_cache_file(), self._tmdb_match_cache)

                payload = {
                    "updated_at": now,
                    "updated_at_iso": datetime.now().isoformat(timespec="seconds"),
                    "week": latest_week,
                    "regions": regions_resolved,
                }
                self._save_json_atomic(self._top10_cache_file(), payload)
                self._top10_cache = payload

                elapsed = round(time.time() - started, 1)
                logger.info(f"NetflixDiscover: 周榜刷新完成 week={latest_week} 耗时={elapsed}s counts={counts}")
                return {
                    "success": True,
                    "week": latest_week,
                    "updated_at": payload["updated_at_iso"],
                    "elapsed_sec": elapsed,
                    "counts": counts,
                }
            except Exception as err:
                logger.error(f"NetflixDiscover: 刷新周榜失败: {err}")
                return {"success": False, "error": str(err)}
            finally:
                _REFRESH_IN_PROGRESS = False

    def _spawn_background_refresh(self):
        if _REFRESH_IN_PROGRESS:
            return

        def _runner():
            self._refresh_top10_sync()

        t = threading.Thread(target=_runner, name="netflix-top10-refresh", daemon=True)
        t.start()

    # ------------------------------------------------------------------
    # TMDB Discover Query
    # ------------------------------------------------------------------
    def _discover_tmdb(
        self,
        mtype: str,
        sort: str,
        region: str,
        origin: Optional[str],
        genre: Optional[str],
        year: Optional[str],
        page: int,
    ) -> List[MediaInfo]:
        cache_key = (mtype, sort, region, origin or "", genre or "", year or "", page)
        with _DISCOVER_CACHE_LOCK:
            cached_res = _DISCOVER_CACHE.get(cache_key)
        if cached_res is not None:
            return cached_res

        is_movie = mtype == "movie"
        endpoint = "/discover/movie" if is_movie else "/discover/tv"
        media_type = MediaType.MOVIE if is_movie else MediaType.TV
        watch_region = region if region and region != "GLOBAL" else "US"
        today_str = date.today().isoformat()

        params: Dict[str, Any] = {"page": page, "include_adult": "false"}

        effective_sort = "popular" if sort == "top10" else sort
        if effective_sort == "original":
            if is_movie:
                params["with_watch_providers"] = "8"
                params["with_watch_monetization_types"] = "flatrate"
                params["watch_region"] = watch_region
            else:
                params["with_networks"] = "213"
            params["sort_by"] = "popularity.desc"
        elif effective_sort == "newest":
            params["with_watch_providers"] = "8"
            params["watch_region"] = watch_region
            if is_movie:
                params["sort_by"] = "primary_release_date.desc"
                params["primary_release_date.lte"] = today_str
            else:
                params["sort_by"] = "first_air_date.desc"
                params["first_air_date.lte"] = today_str
            params["vote_count.gte"] = 5
        elif effective_sort == "upcoming":
            if is_movie:
                params["with_watch_providers"] = "8"
                params["watch_region"] = watch_region
                params["primary_release_date.gte"] = today_str
            else:
                params["with_networks"] = "213"
                params["first_air_date.gte"] = today_str
            params["sort_by"] = "popularity.desc"
        elif effective_sort == "top_rated":
            params["with_watch_providers"] = "8"
            params["watch_region"] = watch_region
            params["sort_by"] = "vote_average.desc"
            params["vote_count.gte"] = 150
        else:
            params["with_watch_providers"] = "8"
            params["watch_region"] = watch_region
            params["sort_by"] = "popularity.desc"

        genre_ids = _resolve_genre_ids(mtype, genre)
        if genre_ids:
            params["with_genres"] = ",".join(genre_ids)

        if origin:
            params["with_origin_country"] = "CN|HK|TW" if origin == "CN" else origin

        if year and effective_sort != "upcoming":
            date_key = "primary_release_date" if is_movie else "first_air_date"
            if year == "2020-2016":
                params[f"{date_key}.gte"] = "2016-01-01"
                params[f"{date_key}.lte"] = "2020-12-31"
            elif year == "earlier":
                params[f"{date_key}.lte"] = "2015-12-31"
            elif re.match(r"^\d{4}$", year):
                params[f"{date_key}.gte"] = f"{year}-01-01"
                params[f"{date_key}.lte"] = f"{year}-12-31"

        data = self._tmdb_get(endpoint, params)
        raw_results = (data or {}).get("results") or []
        items: List[MediaInfo] = []
        for entry in raw_results:
            if not entry.get("id"):
                continue
            title = (entry.get("title") if is_movie else entry.get("name")) or ""
            orig = (entry.get("original_title") if is_movie else entry.get("original_name")) or ""
            d_str = (entry.get("release_date") if is_movie else entry.get("first_air_date")) or ""
            poster = entry.get("poster_path")
            items.append(
                MediaInfo(
                    type=media_type,
                    media_source=MediaSource.TMDB,
                    tmdb_id=int(entry["id"]),
                    media_id=str(entry["id"]),
                    title=title or orig,
                    year=_extract_year(d_str),
                    poster_path=f"{TMDB_IMAGE_BASE}{poster}" if poster else None,
                    vote_average=round(float(entry.get("vote_average") or 0.0), 1),
                    overview=(entry.get("overview") or "").strip(),
                )
            )

        if items:
            with _DISCOVER_CACHE_LOCK:
                _DISCOVER_CACHE[cache_key] = items
        return items

    # ------------------------------------------------------------------
    # API Endpoints
    # ------------------------------------------------------------------
    def netflix_discover(
        self,
        apikey: str = None,
        mtype: str = "tv",
        sort: str = "top10",
        region: str = "SG",
        origin: str = None,
        genre: str = None,
        year: str = None,
        page: int = 1,
    ) -> Response:
        try:
            mtype = mtype or "tv"
            sort = sort or "top10"
            region = (region or "SG").upper()
            page = int(page or 1)

            use_top10 = (
                sort == "top10"
                and mtype in ("tv", "movie")
                and not origin
                and not genre
                and not year
            )

            if use_top10:
                if page > 1:
                    return Response(success=True, data=[])

                updated_at = float(self._top10_cache.get("updated_at") or 0.0)
                if time.time() - updated_at > TOP10_MAX_AGE_SEC:
                    self._spawn_background_refresh()

                regions = self._top10_cache.get("regions") or {}
                region_bucket = regions.get(region) or {}
                cached_items = region_bucket.get(mtype) or []
                if cached_items:
                    media_type = MediaType.MOVIE if mtype == "movie" else MediaType.TV
                    results = [
                        MediaInfo(
                            type=media_type,
                            media_source=MediaSource.TMDB,
                            tmdb_id=int(it["tmdb_id"]),
                            media_id=str(it["tmdb_id"]),
                            title=it["title"],
                            year=it.get("year") or "",
                            poster_path=it.get("poster_path"),
                            vote_average=float(it.get("vote_average") or 0.0),
                            overview=it.get("overview") or "",
                        )
                        for it in cached_items
                        if it.get("tmdb_id")
                    ]
                    return Response(success=True, data=results)

                self._spawn_background_refresh()
                fallback = self._discover_tmdb(mtype, "popular", region, None, None, None, page)
                return Response(success=True, data=fallback)

            items = self._discover_tmdb(mtype, sort, region, origin, genre, year, page)
            return Response(success=True, data=items)
        except Exception as err:
            logger.error(f"NetflixDiscover 查询异常: {err}")
            return Response(success=True, data=[])

    def refresh_top10_endpoint(self, apikey: str = None) -> Response:
        result = self._refresh_top10_sync()
        return Response(success=bool(result.get("success")), data=result, message=result.get("error") or "ok")

    def health_endpoint(self, apikey: str = None) -> Response:
        regions = self._top10_cache.get("regions") or {}
        counts = {
            r: {"tv": len(v.get("tv") or []), "movie": len(v.get("movie") or [])}
            for r, v in regions.items()
        }
        updated_at = float(self._top10_cache.get("updated_at") or 0.0)
        return Response(
            success=True,
            data={
                "enabled": self.get_state(),
                "version": self.plugin_version,
                "week": self._top10_cache.get("week"),
                "updated_at": self._top10_cache.get("updated_at_iso"),
                "cache_age_sec": round(time.time() - updated_at, 1) if updated_at else None,
                "refresh_in_progress": _REFRESH_IN_PROGRESS,
                "counts": counts,
                "discover_source_fields": list(DiscoverMediaSource.model_fields.keys()),
            },
        )

    # ------------------------------------------------------------------
    # Discover Source Registration
    # ------------------------------------------------------------------
    @staticmethod
    def netflix_filter_ui() -> List[dict]:
        return [
            _build_chip_row("种类", "mtype", MTYPE_OPTIONS),
            _build_chip_row("榜单/排序", "sort", SORT_OPTIONS),
            _build_chip_row("地区", "region", REGION_OPTIONS),
            _build_chip_row("出品国家", "origin", ORIGIN_OPTIONS),
            _build_chip_row("类型", "genre", GENRE_OPTIONS),
            _build_chip_row("年份", "year", YEAR_OPTIONS),
        ]

    @eventmanager.register(ChainEventType.DiscoverSource)
    def discover_source(self, event: Event):
        if not self._enabled:
            return
        event_data: DiscoverSourceEventData = event.event_data
        netflix_source = DiscoverMediaSource(
            name="Netflix",
            media_source=MediaSource.TMDB,
            mediaid_prefix="netflix",
            api_path=f"plugin/NetflixDiscover/netflix_discover?apikey={settings.API_TOKEN}",
            filter_params={
                "mtype": "tv",
                "sort": "top10",
                "region": "SG",
                "origin": None,
                "genre": None,
                "year": None,
            },
            filter_ui=self.netflix_filter_ui(),
        )
        if not event_data.extra_sources:
            event_data.extra_sources = [netflix_source]
        else:
            event_data.extra_sources.append(netflix_source)
