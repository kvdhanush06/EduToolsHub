"""External resource providers and conversion helpers used by views."""

import functools
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import requests
import wikipedia
from requests.adapters import HTTPAdapter
from requests.sessions import Session
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

# Older YouTube client versions pass ``proxies`` to httpx.post.
try:
    import httpx
except ImportError:
    httpx = None

if httpx is not None:
    try:
        _httpx_post_original = httpx.post

        def _httpx_post_compat(*args, **kwargs):
            proxies = kwargs.pop("proxies", None)
            if proxies:
                with httpx.Client(proxies=proxies) as client:
                    return client.post(*args, **kwargs)
            return _httpx_post_original(*args, **kwargs)

        httpx.post = _httpx_post_compat
    except (AttributeError, TypeError) as error:
        logger.warning("YouTube HTTP compatibility hook unavailable (%s)", type(error).__name__)

from youtubesearchpython import VideosSearch

def _provider_cache(maxsize, ttl_seconds=15 * 60):
    """Cache public provider results briefly without retaining old queries."""
    def decorate(function):
        cached_function = functools.lru_cache(maxsize=maxsize)(function)
        cache_lock = threading.Lock()
        expiry_timer = None

        def clear_expired_cache():
            nonlocal expiry_timer
            with cache_lock:
                cached_function.cache_clear()
                expiry_timer = None

        @functools.wraps(function)
        def wrapped(*args, **kwargs):
            nonlocal expiry_timer
            with cache_lock:
                if expiry_timer is None:
                    expiry_timer = threading.Timer(ttl_seconds, clear_expired_cache)
                    expiry_timer.daemon = True
                    expiry_timer.start()
            return cached_function(*args, **kwargs)

        wrapped.cache_clear = cached_function.cache_clear
        return wrapped

    return decorate


def _http_url(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = urlsplit(value.strip())
    except ValueError:
        return None
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    return value.strip()


DEFAULT_TIMEOUT = 5

# wikipedia 1.4.0 lacks a timeout parameter, so adapt its requests call.
from wikipedia import wikipedia as _wikipedia_client

class _WikipediaRequestAdapter:
    def get(self, *args, **kwargs):
        kwargs.pop("timeout", None)
        return requests.get(*args, timeout=DEFAULT_TIMEOUT, **kwargs)

_wikipedia_client.requests = _WikipediaRequestAdapter()
_wikipedia_requests = _wikipedia_client.requests

_session: Session = requests.Session()
retry_strategy = Retry(
    total=2, backoff_factor=0.3, status_forcelist=[429, 500, 502, 503, 504]
)
adapter = HTTPAdapter(max_retries=retry_strategy)
_session.mount("https://", adapter)
_session.mount("http://", adapter)


@_provider_cache(maxsize=256)
def search_youtube(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Return a simplified list of YouTube search results.

    The function normalizes the query, defends against invalid input and logs
    failures. It returns an empty list on error so callers can handle 'no
    results' uniformly.
    """
    if not isinstance(query, str):
        logger.debug("search_youtube called with non-str query: %r", query)
        return []

    normalized_query = query.strip()
    if not normalized_query:
        return []

    try:
        video_search = VideosSearch(
            normalized_query, limit=limit, timeout=DEFAULT_TIMEOUT
        )
        results: List[Dict[str, Any]] = []
        raw_results = video_search.result().get("result", [])
        for item in raw_results:
            title = item.get("title")
            duration = item.get("duration")
            thumbnails = item.get("thumbnails") or []
            thumbnail = thumbnails[0].get("url") if thumbnails else None
            channel = (item.get("channel") or {}).get("name")
            link = item.get("link")
            views = (item.get("viewCount") or {}).get("short")
            published = item.get("publishedTime")
            description = "".join(
                s.get("text", "") for s in (item.get("descriptionSnippet") or [])
            )

            results.append(
                {
                    "input": normalized_query,
                    "title": title,
                    "duration": duration,
                    "thumbnail": thumbnail,
                    "channel": channel,
                    "link": link,
                    "views": views,
                    "published": published,
                    "description": description,
                }
            )

        return results
    except Exception as error:  # library may raise various runtime errors
        logger.warning("YouTube search failed (%s)", type(error).__name__)
        return []


@_provider_cache(maxsize=256)
def search_books(
    query: str, limit: int = 10, timeout: int = DEFAULT_TIMEOUT
) -> List[Dict[str, Any]]:
    """Query Google Books and return simplified results.

    Uses a shared HTTP session and defensive checks to avoid raising for
    transient network failures.
    """
    if not isinstance(query, str):
        return []

    normalized_query = query.strip()
    if not normalized_query:
        return []

    url = f"https://www.googleapis.com/books/v1/volumes?q={normalized_query}"
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        items = payload.get("items", [])
        results: List[Dict[str, Any]] = []
        for item in items[:limit]:
            info = item.get("volumeInfo", {})
            results.append(
                {
                    "title": info.get("title"),
                    "subtitle": info.get("subtitle"),
                    "description": info.get("description"),
                    "count": info.get("pageCount"),
                    "categories": info.get("categories"),
                    "rating": info.get("averageRating"),
                    "thumbnail": (info.get("imageLinks") or {}).get("thumbnail"),
                    "preview": info.get("previewLink"),
                }
            )
        return results
    except (requests.RequestException, ValueError) as error:
        logger.warning("Books lookup failed (%s)", type(error).__name__)
        return []


@_provider_cache(maxsize=512)
def lookup_dictionary(word: str, timeout: int = DEFAULT_TIMEOUT) -> Dict[str, Any]:
    """Return dictionary details for `word` or an empty dict on failure."""
    if not isinstance(word, str):
        return {}

    normalized_word = word.strip()
    if not normalized_word:
        return {}

    url = f"https://api.dictionaryapi.dev/api/v2/entries/en_US/{normalized_word}"
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        entries = response.json()
        if not entries:
            return {}
        first_entry = entries[0]
        first_phonetic = (first_entry.get("phonetics") or [{}])[0]
        first_meaning = (first_entry.get("meanings") or [{}])[0]
        first_definition = (first_meaning.get("definitions") or [{}])[0]
        return {
            "phonetics": first_phonetic.get("text"),
            "audio": first_phonetic.get("audio"),
            "definition": first_definition.get("definition"),
            "example": first_definition.get("example"),
            "synonyms": first_definition.get("synonyms"),
        }
    except (requests.RequestException, ValueError) as error:
        logger.warning("Dictionary lookup failed (%s)", type(error).__name__)
        return {}


@_provider_cache(maxsize=512)
def lookup_wikipedia(term: str) -> Dict[str, Optional[str]]:
    """Return basic wikipedia info (title, url, summary) or Nones on failure."""
    if not isinstance(term, str):
        return {"title": None, "link": None, "details": None}

    normalized_term = term.strip()
    if not normalized_term:
        return {"title": None, "link": None, "details": None}

    try:
        page = wikipedia.page(normalized_term)
        return {"title": page.title, "link": page.url, "details": page.summary}
    except (
        wikipedia.exceptions.DisambiguationError,
        wikipedia.exceptions.PageError,
    ) as exc:
        logger.info("Wikipedia lookup yielded no exact page (%s)", type(exc).__name__)
        return {"title": None, "link": None, "details": None}
    except Exception as exc:
        logger.warning("Wikipedia lookup failed (%s)", type(exc).__name__)
        return {"title": None, "link": None, "details": None}


def search_all_resources(query: str, providers=None, limit: int = 5) -> List[Dict[str, Any]]:
    """Search selected learning providers concurrently and normalize results."""
    if not isinstance(query, str) or not query.strip():
        return []

    limit = max(1, min(int(limit), 10))
    provider_functions = {
        "wikipedia": ("Wikipedia", lambda: [lookup_wikipedia(query)]),
        "dictionary": ("Dictionary", lambda: [lookup_dictionary(query)]),
        "books": ("Google Books", lambda: search_books(query, limit=limit)),
        "youtube": ("YouTube", lambda: search_youtube(query, limit=limit)),
    }
    requested = set(provider_functions) if providers is None else set(providers)
    selected = [name for name in provider_functions if name in requested]
    if not selected:
        return []

    with ThreadPoolExecutor(max_workers=len(selected)) as executor:
        futures = {
            name: executor.submit(provider_functions[name][1]) for name in selected
        }
        results = []
        for name in selected:
            try:
                payload = futures[name].result()
            except Exception:
                logger.exception("Resource search provider failed: %s", name)
                continue
            if isinstance(payload, dict):
                payload = [payload]
            elif not isinstance(payload, (list, tuple)):
                logger.warning(
                    "Resource search provider returned an invalid payload: %s",
                    name,
                )
                continue
            label = provider_functions[name][0]
            provider_count = 0
            for item in payload or []:
                if not isinstance(item, dict):
                    continue
                try:
                    title = item.get("title") or item.get("word") or query
                    url = _http_url(
                        item.get("link") or item.get("preview") or item.get("url")
                    )
                    description = (
                        item.get("description")
                        or item.get("details")
                        or item.get("definition")
                        or ""
                    )
                except Exception:
                    logger.exception(
                        "Resource search result normalization failed: %s", name
                    )
                    continue
                if not (url or description):
                    continue
                results.append({
                    "provider": name,
                    "provider_label": label,
                    "title": title,
                    "url": url,
                    "description": description,
                    "thumbnail": item.get("thumbnail"),
                })
                provider_count += 1
                if provider_count >= limit:
                    break
    return results


@functools.lru_cache(maxsize=1024)
def convert_length(value: int, frm: str, to: str) -> Optional[str]:
    """Convert length between yard and foot.

    Returns a human-readable string or None if conversion is unsupported.
    Inputs are validated and non-integer values are rejected.
    """
    try:
        integer_value = int(value)
    except (TypeError, ValueError):
        logger.debug("convert_length received non-int value: %r", value)
        return None

    if frm == "yard" and to == "foot":
        return f"{integer_value} yard = {integer_value * 3} foot"
    if frm == "foot" and to == "yard":
        return f"{integer_value} foot = {integer_value / 3} yard"
    return None


@functools.lru_cache(maxsize=1024)
def convert_mass(value: int, frm: str, to: str) -> Optional[str]:
    """Convert mass between pound and kilogram. Returns string or None."""
    try:
        integer_value = int(value)
    except (TypeError, ValueError):
        logger.debug("convert_mass received non-int value: %r", value)
        return None

    if frm == "pound" and to == "kilogram":
        return f"{integer_value} pound = {integer_value * 0.453592} kilogram"
    if frm == "kilogram" and to == "pound":
        return f"{integer_value} kilogram = {integer_value * 2.20462} pound"
    return None
