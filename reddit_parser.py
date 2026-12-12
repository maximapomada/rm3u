"""Parse Reddit URLs (.json, .rss, SSR HTML, post permalinks) and copied post text."""

from __future__ import annotations

import html as html_lib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

from url_extractor import (
    ExtractedUrlResult,
    extract_from_arbitrary_text,
    is_paste_sh_url,
    normalize_escaped_text,
    try_decode_base64_to_url,
)

_BASE64_TOKEN_RE = re.compile(r"[A-Za-z0-9+/_-]{12,}={0,2}")
_HACE_TEXT_RE = re.compile(
    r"\bhace\s+\d+\s*(?:s|seg|segundos?|min|minutos?|h|horas?|d|d[ií]as?|mes(?:es)?|a[ñn]os?)\b",
    re.IGNORECASE,
)
_EN_AGO_RE = re.compile(
    r"\b(\d+)\s*(s|sec(?:ond)?s?|m|min(?:ute)?s?|h|hr\.?|hours?|d|days?|mo(?:nth)?s?|y|yr\.?|years?)\s+ago\b",
    re.IGNORECASE,
)
_SHREDDIT_POST_RE = re.compile(
    r"<shreddit-post\b([^>]*)>(.*?)</shreddit-post>",
    re.IGNORECASE | re.DOTALL,
)
_COMMENT_PERMALINK_RE = re.compile(
    r"(?:https?://(?:www\.|old\.)?reddit\.com)?(/r/[^/\"'\s<>]+/comments/[A-Za-z0-9]+(?:/[^\"'\s<>]*)?)",
    re.IGNORECASE,
)

REDDIT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-ES,es;q=0.9,en;q=0.8",
}


@dataclass(frozen=True)
class RedditPostInfo:
    """Extracted metadata and target URL from a Reddit post."""

    title: str
    author: str
    flair: str
    time_ago: str
    created_utc: Optional[float]
    permalink: str
    extracted_url: ExtractedUrlResult


def is_reddit_url(url: str) -> bool:
    """Return True if the URL belongs to Reddit."""
    try:
        host = (urllib.parse.urlparse(url.strip()).hostname or "").lower()
    except ValueError:
        return False
    return host == "reddit.com" or host.endswith(".reddit.com") or host == "redd.it"


def format_time_ago(created_utc: float, now_utc: Optional[float] = None, lang: str = "es") -> str:
    """Format a UTC timestamp as relative time ('hace 4 h' or '4 h ago')."""
    now = time.time() if now_utc is None else now_utc
    diff = max(0, int(now - created_utc))
    en = lang == "en"

    if diff < 60:
        if diff > 0:
            return f"{diff} s ago" if en else f"hace {diff} s"
        return "just now" if en else "hace unos segundos"
    minutes = diff // 60
    if minutes < 60:
        return f"{minutes} min ago" if en else f"hace {minutes} min"
    hours = minutes // 60
    if hours < 24:
        return f"{hours} h ago" if en else f"hace {hours} h"
    days = hours // 24
    if days < 30:
        return f"{days} d ago" if en else f"hace {days} d"
    months = days // 30
    if months < 12:
        if en:
            return "1 mo ago" if months == 1 else f"{months} mo ago"
        return "hace 1 mes" if months == 1 else f"hace {months} meses"
    years = days // 365
    if en:
        return "1 yr ago" if years == 1 else f"{years} yr ago"
    return "hace 1 año" if years == 1 else f"hace {years} años"


def format_time_ago_es(created_utc: float, now_utc: Optional[float] = None) -> str:
    """Format a UTC timestamp as Spanish relative time like Reddit ('hace 4 h')."""
    return format_time_ago(created_utc, now_utc=now_utc, lang="es")


def build_reddit_json_url(url: str) -> str:
    """Convert a Reddit post or listing URL into its .json API URL."""
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()

    if host == "redd.it":
        post_id = parsed.path.strip("/").split("/")[0]
        return f"https://www.reddit.com/comments/{post_id}.json?raw_json=1"

    netloc = "www.reddit.com" if host in ("reddit.com", "new.reddit.com", "old.reddit.com") else parsed.netloc
    path = parsed.path.rstrip("/") or "/"
    if not path.endswith(".json"):
        path = f"{path}.json" if path != "/" else "/.json"

    query_params = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    query_params["raw_json"] = ["1"]
    query = urllib.parse.urlencode(query_params, doseq=True)
    return urllib.parse.urlunparse(("https", netloc, path, "", query, ""))


def build_reddit_rss_url(url: str) -> str:
    """Convert a Reddit post or listing URL into its .rss Atom feed URL."""
    parsed = urllib.parse.urlparse(url.strip())
    host = (parsed.hostname or "").lower()
    if host == "redd.it":
        post_id = parsed.path.strip("/").split("/")[0]
        return f"https://www.reddit.com/comments/{post_id}.rss"

    netloc = "www.reddit.com" if host in ("reddit.com", "new.reddit.com", "old.reddit.com") else parsed.netloc
    path = parsed.path.rstrip("/") or ""
    if not path.endswith(".rss"):
        path = f"{path}.rss" if path else "/.rss"
    return urllib.parse.urlunparse(("https", netloc, path, "", "", ""))


def _fetch_reddit_text(url: str, timeout: float = 20.0) -> str:
    req = urllib.request.Request(url, headers=REDDIT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return data.decode(charset, errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")


def _extract_url_from_text_blob(text: str, source: str) -> Optional[ExtractedUrlResult]:
    return extract_from_arbitrary_text(text, source=source)


def _extract_post_from_data(
    post_data: dict,
    extra_texts: Optional[list[str]] = None,
    now_utc: Optional[float] = None,
) -> Optional[RedditPostInfo]:
    texts_to_scan = [
        str(post_data.get("selftext") or ""),
        str(post_data.get("selftext_html") or ""),
        str(post_data.get("url_overridden_by_dest") or ""),
        str(post_data.get("url") or ""),
        str(post_data.get("title") or ""),
    ]
    if extra_texts:
        texts_to_scan.extend(extra_texts)

    extracted: Optional[ExtractedUrlResult] = None
    for blob in texts_to_scan:
        extracted = _extract_url_from_text_blob(blob, source="reddit_post")
        if extracted is not None:
            break

    if extracted is None:
        return None

    created_raw = post_data.get("created_utc")
    created_utc = float(created_raw) if isinstance(created_raw, (int, float)) else None
    time_ago = format_time_ago_es(created_utc, now_utc=now_utc) if created_utc is not None else "desconocido"

    permalink_path = str(post_data.get("permalink") or "")
    permalink = (
        f"https://www.reddit.com{permalink_path}"
        if permalink_path.startswith("/")
        else permalink_path
    )

    return RedditPostInfo(
        title=str(post_data.get("title") or "(Sin título)").strip(),
        author=str(post_data.get("author") or "desconocido").strip(),
        flair=str(post_data.get("link_flair_text") or "").strip(),
        time_ago=time_ago,
        created_utc=created_utc,
        permalink=permalink,
        extracted_url=extracted,
    )


def parse_reddit_json_payload(
    payload: object,
    now_utc: Optional[float] = None,
) -> list[RedditPostInfo]:
    """Parse a decoded Reddit JSON object (single post or listing) into RedditPostInfo items."""
    posts: list[RedditPostInfo] = []

    if isinstance(payload, list) and payload:
        post_children = (
            payload[0].get("data", {}).get("children", [])
            if isinstance(payload[0], dict)
            else []
        )
        comment_texts: list[str] = []
        if len(payload) > 1 and isinstance(payload[1], dict):
            for child in payload[1].get("data", {}).get("children", []):
                if isinstance(child, dict):
                    body = child.get("data", {}).get("body")
                    if body:
                        comment_texts.append(str(body))

        for child in post_children:
            if isinstance(child, dict) and isinstance(child.get("data"), dict):
                info = _extract_post_from_data(
                    child["data"],
                    extra_texts=comment_texts,
                    now_utc=now_utc,
                )
                if info is not None:
                    posts.append(info)
        return posts

    if isinstance(payload, dict):
        children = payload.get("data", {}).get("children", [])
        for child in children:
            if not isinstance(child, dict):
                continue
            data = child.get("data")
            if not isinstance(data, dict):
                continue
            extra = [str(data["body"])] if data.get("body") else None
            info = _extract_post_from_data(data, extra_texts=extra, now_utc=now_utc)
            if info is not None:
                posts.append(info)

    return posts


def parse_reddit_rss_payload(
    xml_text: str,
    now_utc: Optional[float] = None,
) -> list[RedditPostInfo]:
    """Parse Reddit Atom XML (.rss) entries into RedditPostInfo items."""
    root = ET.fromstring(xml_text)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    posts: list[RedditPostInfo] = []

    for entry in root.findall("atom:entry", ns):
        title = (entry.findtext("atom:title", default="", namespaces=ns) or "").strip() or "(Sin título)"
        author = (
            entry.findtext("atom:author/atom:name", default="", namespaces=ns) or "desconocido"
        ).strip()
        if author.startswith("/u/"):
            author = author[3:]
        elif author.startswith("u/"):
            author = author[2:]

        content = entry.findtext("atom:content", default="", namespaces=ns) or ""
        extracted = _extract_url_from_text_blob(content, source="reddit_rss")
        if extracted is None:
            continue

        updated_str = (
            entry.findtext("atom:published", default="", namespaces=ns)
            or entry.findtext("atom:updated", default="", namespaces=ns)
            or ""
        ).strip()
        created_utc: Optional[float] = None
        time_ago = "desconocido"
        if updated_str:
            try:
                created_utc = datetime.fromisoformat(updated_str.replace("Z", "+00:00")).timestamp()
                time_ago = format_time_ago_es(created_utc, now_utc=now_utc)
            except ValueError:
                pass

        link_el = entry.find("atom:link", ns)
        permalink = link_el.attrib.get("href", "") if link_el is not None else ""

        posts.append(
            RedditPostInfo(
                title=title,
                author=author,
                flair="",
                time_ago=time_ago,
                created_utc=created_utc,
                permalink=permalink,
                extracted_url=extracted,
            )
        )

    return posts


def _extract_attr(attrs: str, name: str) -> str:
    match = re.search(rf'\b{re.escape(name)}="([^"]*)"', attrs, re.IGNORECASE)
    return html_lib.unescape(match.group(1)).strip() if match else ""


def parse_reddit_html_fallback(
    html_text: str,
    source_url: str,
    now_utc: Optional[float] = None,
) -> list[RedditPostInfo]:
    """Parse modern Reddit SSR HTML (<shreddit-post>) or generic HTML for posts."""
    posts: list[RedditPostInfo] = []

    for match in _SHREDDIT_POST_RE.finditer(html_text):
        attrs, inner = match.group(1), match.group(2)
        extracted = _extract_url_from_text_blob(inner, source="reddit_html")
        if extracted is None:
            extracted = _extract_url_from_text_blob(attrs, source="reddit_html")
        if extracted is None:
            continue

        title = _extract_attr(attrs, "post-title") or "(Sin título)"
        author = _extract_attr(attrs, "author") or "desconocido"
        permalink = _extract_attr(attrs, "permalink")
        if permalink.startswith("/"):
            permalink = f"https://www.reddit.com{permalink}"
        elif not permalink:
            permalink = source_url

        ts_str = _extract_attr(attrs, "created-timestamp")
        created_utc: Optional[float] = None
        time_ago = "desconocido"
        if ts_str:
            try:
                created_utc = datetime.fromisoformat(ts_str.replace("Z", "+00:00")).timestamp()
                time_ago = format_time_ago_es(created_utc, now_utc=now_utc)
            except ValueError:
                pass
        else:
            hace_match = _HACE_TEXT_RE.search(inner)
            if hace_match:
                time_ago = hace_match.group(0).lower()

        posts.append(
            RedditPostInfo(
                title=title,
                author=author,
                flair="",
                time_ago=time_ago,
                created_utc=created_utc,
                permalink=permalink,
                extracted_url=extracted,
            )
        )

    if posts:
        return posts

    # Generic HTML fallback when <shreddit-post> tags are absent (e.g. old.reddit.com).
    normalized = normalize_escaped_text(html_text)
    seen_urls: set[str] = set()
    for token_match in _BASE64_TOKEN_RE.finditer(normalized):
        decoded = try_decode_base64_to_url(token_match.group(0))
        if not decoded or decoded in seen_urls:
            continue
        if not is_paste_sh_url(decoded):
            continue
        seen_urls.add(decoded)

        window_start = max(0, token_match.start() - 1200)
        context = normalized[window_start : token_match.start()]
        time_ago = "desconocido"
        ts_matches = re.findall(r'created-timestamp="([^"]+)"', context)
        if ts_matches:
            try:
                created_utc = datetime.fromisoformat(ts_matches[-1].replace("Z", "+00:00")).timestamp()
                time_ago = format_time_ago_es(created_utc, now_utc=now_utc)
            except ValueError:
                pass
        else:
            hace_matches = _HACE_TEXT_RE.findall(context)
            if hace_matches:
                time_ago = hace_matches[-1].lower()

        title_match = re.search(r"<title>(.*?)</title>", normalized, re.IGNORECASE | re.DOTALL)
        title = title_match.group(1).strip() if title_match else "Post de Reddit"

        posts.append(
            RedditPostInfo(
                title=title,
                author="desconocido",
                flair="",
                time_ago=time_ago,
                created_utc=None,
                permalink=source_url,
                extracted_url=ExtractedUrlResult(
                    target_url=decoded,
                    source="reddit_html",
                    raw_base64=token_match.group(0),
                ),
            )
        )

    return posts


def _format_unit(num: str, unit_code: str, lang: str) -> str:
    if lang == "en":
        return f"{num} {unit_code} ago"
    if unit_code == "mo":
        return f"hace {num} {'mes' if num == '1' else 'meses'}"
    if unit_code == "yr":
        return f"hace {num} {'año' if num == '1' else 'años'}"
    return f"hace {num} {unit_code}"


def _extract_relative_time(text: str, lang: str = "es") -> Optional[str]:
    best_pos = -1
    best_label: Optional[str] = None

    for m in _HACE_TEXT_RE.finditer(text):
        if m.end() >= best_pos:
            best_pos = m.end()
            if lang == "en":
                num_m = re.search(r"\d+", m.group(0))
                num = num_m.group(0) if num_m else "1"
                raw_u = m.group(0).lower()
                if "mes" in raw_u:
                    code = "mo"
                elif "a" in raw_u and ("año" in raw_u or "ano" in raw_u):
                    code = "yr"
                elif "min" in raw_u:
                    code = "min"
                elif "s" in raw_u:
                    code = "s"
                elif "h" in raw_u:
                    code = "h"
                else:
                    code = "d"
                best_label = _format_unit(num, code, "en")
            else:
                best_label = m.group(0).lower()

    for m in _EN_AGO_RE.finditer(text):
        if m.end() >= best_pos:
            best_pos = m.end()
            num, unit = m.group(1), m.group(2)
            u = unit.lower().rstrip(".")
            if u.startswith("s"):
                best_label = _format_unit(num, "s", lang)
            elif u.startswith("mo"):
                best_label = _format_unit(num, "mo", lang)
            elif u.startswith("m"):
                best_label = _format_unit(num, "min", lang)
            elif u.startswith("h"):
                best_label = _format_unit(num, "h", lang)
            elif u.startswith("d"):
                best_label = _format_unit(num, "d", lang)
            elif u.startswith("y"):
                best_label = _format_unit(num, "yr", lang)

    return best_label


def parse_copied_reddit_text(raw_text: str, lang: str = "es") -> list[RedditPostInfo]:
    """
    Parse text copied directly from Reddit in a browser (supports single or multiple posts).

    Looks for Base64/paste.sh links and associates the nearest preceding
    author ('u/...'), relative time ('hace X h' or 'X hr. ago'), and title line.
    """
    text = normalize_escaped_text(raw_text)
    if not text.strip():
        return []

    # Rejoin Base64 tokens wrapped across line breaks without spaces.
    text = re.sub(r"([A-Za-z0-9+/_-]{10,})\r?\n([A-Za-z0-9+/_=-]{4,})", r"\1\2", text)
    lines = [line.strip() for line in text.splitlines()]
    posts: list[RedditPostInfo] = []
    seen_targets: set[str] = set()
    last_match_idx = -1

    for idx, line in enumerate(lines):
        extracted = _extract_url_from_text_blob(line, source="copied_reddit_text")
        if extracted is None or extracted.target_url in seen_targets:
            continue
        seen_targets.add(extracted.target_url)

        start = max(last_match_idx + 1, idx - 25)
        last_match_idx = idx
        non_empty_lookback = [l for l in lines[start:idx] if l][-12:]
        block = "\n".join(non_empty_lookback)

        unknown = "unknown" if lang == "en" else "desconocido"
        time_ago = _extract_relative_time(block, lang=lang) or unknown

        author_matches = re.findall(r"\bu/([A-Za-z0-9_-]+)", block)
        author = author_matches[-1] if author_matches else unknown

        title = "(Pasted post)" if lang == "en" else "(Post pegado)"
        for prev in reversed(non_empty_lookback):
            if prev in ("•", "-", "|"):
                continue
            if prev.startswith("u/") or _extract_relative_time(prev, lang=lang):
                continue
            if prev.lower() in ("compartir", "share", "xtream", "m3u", "scraper", "responder", "reply"):
                continue
            if re.fullmatch(r"\d+", prev):
                continue
            title = prev
            break

        posts.append(
            RedditPostInfo(
                title=title,
                author=author,
                flair="",
                time_ago=time_ago,
                created_utc=None,
                permalink="",
                extracted_url=extracted,
            )
        )

    return posts


def _extract_post_permalinks(html_text: str, limit: int = 8) -> list[str]:
    seen: set[str] = set()
    urls: list[str] = []
    for match in _COMMENT_PERMALINK_RE.finditer(html_text):
        path = match.group(1)
        full = f"https://www.reddit.com{path}"
        if full not in seen:
            seen.add(full)
            urls.append(full)
            if len(urls) >= limit:
                break
    return urls


def fetch_reddit_posts(
    url: str,
    fetcher: Callable[[str], str] = _fetch_reddit_text,
    now_utc: Optional[float] = None,
) -> list[RedditPostInfo]:
    """Fetch a Reddit post or listing via .json, .rss, or HTML and extract Base64/paste.sh posts."""
    errors: list[str] = []

    # 1. Try .json endpoint.
    json_url = build_reddit_json_url(url)
    try:
        raw_json = fetcher(json_url)
        data = json.loads(raw_json)
        posts = parse_reddit_json_payload(data, now_utc=now_utc)
        if posts:
            return posts
    except Exception as exc:
        errors.append(f".json: {exc}")

    # 2. Try .rss Atom feed.
    rss_url = build_reddit_rss_url(url)
    try:
        raw_rss = fetcher(rss_url)
        if "<feed" in raw_rss:
            posts = parse_reddit_rss_payload(raw_rss, now_utc=now_utc)
            if posts:
                return posts
    except Exception as exc:
        errors.append(f".rss: {exc}")

    # 3. Try HTML page directly (and follow post permalinks if feed hides bodies).
    html_text = ""
    try:
        html_text = fetcher(url)
        posts = parse_reddit_html_fallback(html_text, source_url=url, now_utc=now_utc)
        if posts:
            return posts
    except Exception as exc:
        errors.append(f"HTML: {exc}")

    if html_text and "/comments/" not in url:
        permalinks = _extract_post_permalinks(html_text, limit=8)
        found: list[RedditPostInfo] = []
        for post_url in permalinks:
            try:
                post_html = fetcher(post_url)
                found.extend(parse_reddit_html_fallback(post_html, source_url=post_url, now_utc=now_utc))
            except Exception:
                continue
        if found:
            return found

    joined_errors = " | ".join(errors)
    if "403" in joined_errors or "429" in joined_errors or "blocked" in joined_errors.lower():
        raise ValueError(
            "Reddit bloqueó la descarga automática de esa URL ("
            + joined_errors
            + ").\n\n"
            "Cómo hacerlo en 5 segundos:\n"
            "1. En tu navegador (donde ves los posts de Reddit), pulsa Ctrl+A y Ctrl+C.\n"
            "2. En este programa pulsa 'Pegar' y luego 'Procesar y ver Raw' o 'Procesar y subir por ADB'."
        )

    raise ValueError(
        "No se encontró ningún texto en Base64 ni enlace de paste.sh en ese post/listado de Reddit."
    )
