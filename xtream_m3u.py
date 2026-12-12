"""Generate and validate TiviMate-compatible #EXTM3U playlists from paste.sh links."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional

_HTTP_LINE_RE = re.compile(r"^(?:https?|rtmp|rtsp)://\S+$", re.IGNORECASE)
_NAMED_STREAM_RE = re.compile(r"^([^,\r\n]{1,80})[,|]\s*((?:https?|rtmp|rtsp)://\S+)$", re.IGNORECASE)
_SKIP_SAMPLE_TITLE_RE = re.compile(r"(?:^#|NO EVENT|NO MATCH|---)", re.IGNORECASE)
_EXT_ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*"([^"]*)"')

PLAYER_HEADERS = {
    "User-Agent": "TiviMate/4.7.0 (Linux; Android 13)",
    "Accept": "*/*",
}


@dataclass(frozen=True)
class XtreamAccountInfo:
    """Account metadata returned by Xtream player_api.php."""

    status: str
    active_cons: int
    max_connections: int
    exp_date: Optional[int]

    @property
    def is_usable(self) -> bool:
        if self.status.lower() != "active":
            return False
        if self.max_connections > 0 and self.active_cons >= self.max_connections:
            return False
        if self.exp_date is not None and self.exp_date > 0 and self.exp_date < int(time.time()):
            return False
        return True

    def format_summary(self, lang: str = "es") -> str:
        if lang == "en":
            exp_str = "no expiry"
            if self.exp_date and self.exp_date > 0:
                exp_str = datetime.fromtimestamp(self.exp_date, tz=timezone.utc).strftime("%Y-%m-%d")
            return f"connections {self.active_cons}/{self.max_connections}, expires {exp_str}"
        exp_str = "sin caducidad"
        if self.exp_date and self.exp_date > 0:
            exp_str = datetime.fromtimestamp(self.exp_date, tz=timezone.utc).strftime("%Y-%m-%d")
        return f"conexiones {self.active_cons}/{self.max_connections}, caduca {exp_str}"


@dataclass(frozen=True)
class M3UChannel:
    """Single channel parsed from an #EXTM3U playlist."""

    index: int
    name: str
    group: str
    logo: str
    url: str


@dataclass(frozen=True)
class M3UPlaylistResult:
    """Validated TiviMate-compatible #EXTM3U playlist."""

    source_url: str
    content: str
    channel_count: int
    account_info: Optional[XtreamAccountInfo] = None


def is_valid_m3u_playlist(text: str) -> bool:
    """Return True if text contains real M3U playlist headers/entries (#EXTM3U / #EXTINF)."""
    if not text:
        return False
    stripped = text.lstrip("\ufeff \t\r\n")
    upper_head = stripped[:4096].upper()
    return upper_head.startswith("#EXTM3U") or "#EXTINF:" in upper_head


def count_m3u_channels(text: str) -> int:
    """Count the number of #EXTINF channel entries in an M3U playlist."""
    return len(re.findall(r"(?im)^#EXTINF:", text))


def normalize_m3u_for_tivimate(text: str) -> str:
    """
    Normalize an M3U playlist for TiviMate compatibility:
    - Strip UTF-8 BOM and leading blank lines.
    - Ensure #EXTM3U is on line 1.
    - Use Unix LF (\\n) line endings.
    """
    cleaned = text.lstrip("\ufeff \t\r\n").replace("\r\n", "\n").replace("\r", "\n")
    lines = [line.rstrip() for line in cleaned.splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    if not lines:
        return ""
    if not lines[0].upper().startswith("#EXTM3U"):
        lines.insert(0, "#EXTM3U")
    return "\n".join(lines) + "\n"


def is_playlist_endpoint_url(url: str) -> bool:
    """Return True if URL is an M3U/Xtream playlist download endpoint (e.g. get.php or .m3u)."""
    lower = url.lower()
    parsed = urllib.parse.urlparse(lower)
    path = parsed.path
    if "get.php" in path or "playlist" in path:
        return True
    if path.endswith(".m3u") or "type=m3u" in parsed.query:
        return True
    return False


def build_player_api_url(get_php_url: str) -> Optional[str]:
    """Derive player_api.php?username=...&password=... from an Xtream get.php URL."""
    try:
        parsed = urllib.parse.urlparse(get_php_url)
        if "get.php" not in parsed.path.lower():
            return None
        qs = urllib.parse.parse_qs(parsed.query)
        user = qs.get("username", [""])[0]
        pwd = qs.get("password", [""])[0]
        if not user or not pwd:
            return None
        api_path = re.sub(r"get\.php$", "player_api.php", parsed.path, flags=re.IGNORECASE)
        query = urllib.parse.urlencode({"username": user, "password": pwd})
        return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, api_path, "", query, ""))
    except Exception:
        return None


def parse_xtream_account_json(raw_json: str) -> Optional[XtreamAccountInfo]:
    """Parse Xtream player_api.php JSON payload into XtreamAccountInfo."""
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        return None
    ui = data.get("user_info")
    if not isinstance(ui, dict):
        return None
    if str(ui.get("auth", 1)) == "0":
        return XtreamAccountInfo(status="Invalid", active_cons=0, max_connections=0, exp_date=None)

    status = str(ui.get("status") or "Unknown")
    try:
        active_cons = int(ui.get("active_cons") or 0)
    except (TypeError, ValueError):
        active_cons = 0
    try:
        max_cons = int(ui.get("max_connections") or 1)
    except (TypeError, ValueError):
        max_cons = 1
    try:
        exp_raw = ui.get("exp_date")
        exp_date = int(exp_raw) if exp_raw not in (None, "", "null") else None
    except (TypeError, ValueError):
        exp_date = None

    return XtreamAccountInfo(
        status=status,
        active_cons=active_cons,
        max_connections=max_cons,
        exp_date=exp_date,
    )


def _account_dedupe_key(url: str) -> str:
    """Group type=m3u and type=m3u_plus for the same host+username+password."""
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        user = qs.get("username", [""])[0]
        pwd = qs.get("password", [""])[0]
        if user:
            return f"{parsed.netloc.lower()}|{user}|{pwd}"
    except Exception:
        pass
    return url


def _interleave_by_host(urls: list[str]) -> list[str]:
    """Round-robin URLs across different hosts so one dead host does not starve others."""
    buckets: dict[str, list[str]] = {}
    for u in urls:
        host = urllib.parse.urlparse(u).netloc.lower() or u
        buckets.setdefault(host, []).append(u)

    result: list[str] = []
    idx = 0
    while True:
        added = False
        for host_list in buckets.values():
            if idx < len(host_list):
                result.append(host_list[idx])
                added = True
        if not added:
            break
        idx += 1
    return result


def extract_m3u_source_urls(
    text: str,
    prefer_m3u_plus: bool = True,
    dedupe_accounts: bool = False,
) -> list[str]:
    """
    Extract M3U playlist download URLs (e.g. Xtream get.php?...) from a paste.sh block.
    """
    if is_valid_m3u_playlist(text):
        return []

    seen: set[str] = set()
    urls: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if _HTTP_LINE_RE.match(line) and is_playlist_endpoint_url(line) and line not in seen:
            seen.add(line)
            urls.append(line)

    if not urls:
        return []

    if prefer_m3u_plus:
        plus_urls = [u for u in urls if "type=m3u_plus" in u.lower()]
        other_urls = [u for u in urls if "type=m3u_plus" not in u.lower()]
        urls = plus_urls + other_urls

    if dedupe_accounts:
        seen_accounts: set[str] = set()
        unique: list[str] = []
        for u in urls:
            key = _account_dedupe_key(u)
            if key not in seen_accounts:
                seen_accounts.add(key)
                unique.append(u)
        urls = unique

    return _interleave_by_host(urls)


def build_m3u_from_direct_streams(text: str) -> Optional[M3UPlaylistResult]:
    """
    Build a TiviMate-compatible #EXTM3U playlist when a paste contains direct
    stream URLs (.ts, .m3u8, rtmp://, or 'Name,url') instead of get.php links.
    """
    if is_valid_m3u_playlist(text):
        return None

    entries: list[tuple[str, str]] = []
    seen_urls: set[str] = set()

    for idx, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        named = _NAMED_STREAM_RE.match(line)
        if named:
            name, url = named.group(1).strip(), named.group(2).strip()
            if not is_playlist_endpoint_url(url) and url not in seen_urls:
                seen_urls.add(url)
                entries.append((name, url))
            continue

        if _HTTP_LINE_RE.match(line) and not is_playlist_endpoint_url(line) and line not in seen_urls:
            seen_urls.add(line)
            tail = urllib.parse.urlparse(line).path.rstrip("/").split("/")[-1]
            label = tail or f"Canal {idx}"
            entries.append((label, line))

    if not entries:
        return None

    out_lines = ["#EXTM3U"]
    for name, url in entries:
        safe_name = name.replace(",", " ")
        out_lines.append(f'#EXTINF:-1 tvg-name="{safe_name}",{safe_name}')
        out_lines.append(url)

    content = "\n".join(out_lines) + "\n"
    return M3UPlaylistResult(
        source_url="paste.sh://direct-streams",
        content=content,
        channel_count=len(entries),
    )


def describe_m3u_source_url(url: str) -> str:
    """Return a short human-readable label (host + user + type) for an Xtream URL."""
    try:
        parsed = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(parsed.query)
        user = qs.get("username", [""])[0]
        m3u_type = qs.get("type", [""])[0]
        host = parsed.netloc or url
        parts = [host]
        if user:
            parts.append(f"user:{user}")
        if m3u_type:
            parts.append(m3u_type)
        return " | ".join(parts)
    except Exception:
        return url


def parse_m3u_channels(m3u_text: str) -> list[M3UChannel]:
    """Parse #EXTINF entries and their stream URLs from an #EXTM3U playlist."""
    channels: list[M3UChannel] = []
    lines = m3u_text.splitlines()
    n = len(lines)
    i = 0
    while i < n:
        line = lines[i].strip()
        if not line.upper().startswith("#EXTINF:"):
            i += 1
            continue

        attrs = {k.lower(): v.strip() for k, v in _EXT_ATTR_RE.findall(line)}
        # Display title comes after the comma outside quoted attributes.
        cleaned_no_quotes = _EXT_ATTR_RE.sub("", line)
        title = cleaned_no_quotes.split(",", 1)[1].strip() if "," in cleaned_no_quotes else ""
        name = title or attrs.get("tvg-name") or f"Canal {len(channels) + 1}"
        group = attrs.get("group-title") or "Sin grupo"
        logo = attrs.get("tvg-logo") or ""

        # Advance past optional #EXTGRP / #EXTVLCOPT lines until the stream URL.
        j = i + 1
        stream_url = ""
        while j < n:
            nxt = lines[j].strip()
            if not nxt:
                j += 1
                continue
            if nxt.upper().startswith("#EXTGRP:"):
                if group == "Sin grupo":
                    group = nxt.split(":", 1)[1].strip() or group
                j += 1
                continue
            if nxt.startswith("#"):
                if nxt.upper().startswith("#EXTINF:"):
                    break
                j += 1
                continue
            if _HTTP_LINE_RE.match(nxt):
                stream_url = nxt
            break

        if stream_url:
            channels.append(
                M3UChannel(
                    index=len(channels) + 1,
                    name=name,
                    group=group,
                    logo=logo,
                    url=stream_url,
                )
            )
            i = j + 1
        else:
            i += 1

    return channels


def extract_sample_stream_urls(m3u_text: str, limit: int = 3) -> list[str]:
    """Pick representative live channel stream URLs from an #EXTM3U playlist."""
    channels = parse_m3u_channels(m3u_text)
    preferred = [ch.url for ch in channels if not _SKIP_SAMPLE_TITLE_RE.search(ch.name)]
    fallback = [ch.url for ch in channels if _SKIP_SAMPLE_TITLE_RE.search(ch.name)]

    pool = preferred if preferred else fallback
    if not pool:
        return []
    if len(pool) <= limit:
        return pool
    step = max(1, len(pool) // limit)
    return [pool[idx] for idx in range(0, len(pool), step)][:limit]


def _fetch_m3u_bytes(url: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(url, headers=PLAYER_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return data.decode(charset, errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")


def _probe_stream_ok(stream_url: str, timeout: float = 5.0) -> bool:
    """Open a stream URL briefly to verify it does not immediately return 401/403."""
    req = urllib.request.Request(stream_url, headers=PLAYER_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        resp.read(256)
        return resp.status == 200


def verify_playlist_streams(
    m3u_text: str,
    stream_prober: Callable[[str], bool] = _probe_stream_ok,
) -> bool:
    """Verify at least one sampled stream in the playlist opens without 401/403."""
    samples = extract_sample_stream_urls(m3u_text, limit=3)
    if not samples:
        return False
    for stream_url in samples:
        try:
            if stream_prober(stream_url):
                return True
        except Exception:
            continue
    return False


def _probe_account_and_head(url: str, timeout: float = 5.0) -> tuple[bool, Optional[XtreamAccountInfo]]:
    """
    Check Xtream player_api.php (if available) and verify get.php returns #EXTM3U.
    Rejects expired or saturated (active_cons >= max_connections) accounts early.
    """
    acct_info: Optional[XtreamAccountInfo] = None
    api_url = build_player_api_url(url)
    if api_url is not None:
        raw_api = _fetch_m3u_bytes(api_url, timeout=timeout)
        acct_info = parse_xtream_account_json(raw_api)
        if acct_info is not None and not acct_info.is_usable:
            raise ValueError(f"Cuenta no usable ({acct_info.status}, {acct_info.format_summary()})")

    req = urllib.request.Request(url, headers=PLAYER_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        head = resp.read(4096).decode("utf-8", errors="replace")
        return is_valid_m3u_playlist(head), acct_info


def download_and_validate_m3u(
    url: str,
    fetcher: Callable[[str], str] = _fetch_m3u_bytes,
    account_info: Optional[XtreamAccountInfo] = None,
    stream_prober: Optional[Callable[[str], bool]] = None,
) -> M3UPlaylistResult:
    """Download an M3U URL and verify it contains #EXTM3U / #EXTINF channels."""
    body = fetcher(url)
    if not is_valid_m3u_playlist(body):
        raise ValueError(
            f"La URL no devolvió una lista #EXTM3U válida (cuenta caducada, bloqueada o vacía): {url}"
        )
    normalized = normalize_m3u_for_tivimate(body)
    channels = count_m3u_channels(normalized)
    if channels == 0:
        raise ValueError(
            f"La lista descargada tiene cabecera #EXTM3U pero 0 canales (#EXTINF): {url}"
        )
    if stream_prober is not None and not verify_playlist_streams(normalized, stream_prober=stream_prober):
        raise ValueError(
            f"La lista se descargó pero los canales devolvieron 401/error al reproducir: {url}"
        )
    return M3UPlaylistResult(
        source_url=url,
        content=normalized,
        channel_count=channels,
        account_info=account_info,
    )


def find_first_working_m3u(
    urls: list[str],
    max_attempts: int = 60,
    fetcher: Optional[Callable[[str], str]] = None,
    stream_prober: Optional[Callable[[str], bool]] = None,
    on_attempt: Optional[Callable[[int, int, str], None]] = None,
) -> M3UPlaylistResult:
    """
    Probe candidate Xtream/M3U URLs (deduplicated per account & interleaved by host)
    and return the first playlist whose channels actually stream (no 401/403).
    """
    if not urls:
        raise ValueError("No hay URLs M3U para probar.")

    seen_accounts: set[str] = set()
    deduped: list[str] = []
    for u in urls:
        key = _account_dedupe_key(u)
        if key not in seen_accounts:
            seen_accounts.add(key)
            deduped.append(u)

    candidates = _interleave_by_host(deduped)[:max_attempts]

    if fetcher is not None:
        host_errors: dict[str, str] = {}
        for idx, url in enumerate(candidates, start=1):
            if on_attempt is not None:
                on_attempt(idx, len(candidates), url)
            try:
                return download_and_validate_m3u(
                    url, fetcher=fetcher, stream_prober=stream_prober
                )
            except Exception as exc:
                host = urllib.parse.urlparse(url).netloc or url
                host_errors.setdefault(host, str(exc))
        summary = "; ".join(f"{h}: {err}" for h, err in list(host_errors.items())[:4])
        raise ValueError(
            f"Ninguna de las {len(candidates)} cuentas probadas devolvió una lista #EXTM3U válida.\nResumen: {summary}"
        )

    prober = stream_prober or _probe_stream_ok
    host_errors = {}
    fallback_single_conn: Optional[tuple[str, Optional[XtreamAccountInfo]]] = None
    batch_size = 8

    for offset in range(0, len(candidates), batch_size):
        batch = candidates[offset : offset + batch_size]
        if on_attempt is not None:
            on_attempt(offset + 1, len(candidates), batch[0])

        working_in_batch: list[tuple[str, Optional[XtreamAccountInfo]]] = []
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            future_map = {pool.submit(_probe_account_and_head, u): u for u in batch}
            for fut in as_completed(future_map):
                u = future_map[fut]
                try:
                    ok, acct = fut.result()
                    if ok:
                        working_in_batch.append((u, acct))
                except Exception as exc:
                    host = urllib.parse.urlparse(u).netloc or u
                    host_errors.setdefault(host, str(exc))

        # Prefer accounts with max_connections > 1 first to reduce 401 in TiviMate.
        working_in_batch.sort(
            key=lambda item: (item[1].max_connections if item[1] else 1),
            reverse=True,
        )
        for winner, acct in working_in_batch:
            if acct is not None and acct.max_connections <= 1 and fallback_single_conn is None:
                # Keep as fallback while checking if a multi-connection account exists in same batch.
                fallback_single_conn = (winner, acct)
                continue
            try:
                return download_and_validate_m3u(
                    winner, account_info=acct, stream_prober=prober
                )
            except Exception as exc:
                host = urllib.parse.urlparse(winner).netloc or winner
                host_errors[host] = str(exc)

        if fallback_single_conn is not None:
            winner, acct = fallback_single_conn
            fallback_single_conn = None
            try:
                return download_and_validate_m3u(
                    winner, account_info=acct, stream_prober=prober
                )
            except Exception as exc:
                host = urllib.parse.urlparse(winner).netloc or winner
                host_errors[host] = str(exc)

    summary = "\n".join(f"- {h}: {err}" for h, err in list(host_errors.items())[:5])
    raise ValueError(
        f"Ninguna de las {len(candidates)} cuentas probadas devolvió un #EXTM3U reproducible para TiviMate.\n\n"
        f"Detalle por servidor:\n{summary}"
    )
