"""Extract and decode Base64-encoded URLs (or direct M3U/text) from URLs or arbitrary text."""

from __future__ import annotations

import base64
import html as html_lib
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

_BASE64_TOKEN_RE = re.compile(r"[A-Za-z0-9+/_-]{12,}={0,2}")
_HTTP_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)
_INVISIBLE_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u00ad\u2060]")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
}


@dataclass(frozen=True)
class ExtractedUrlResult:
    """Result of locating and decoding the target URL or direct decoded content."""

    target_url: str
    source: str  # "direct_paste_sh" | "raw_base64" | "url_*" | "page_body" | "arbitrary_text" | "direct_m3u_base64"
    raw_base64: Optional[str] = None
    decoded_text_content: Optional[str] = None


def clean_invisible_chars(text: str) -> str:
    """Remove zero-width / soft-hyphen characters browsers insert when copying."""
    return _INVISIBLE_CHARS_RE.sub("", text)


def normalize_escaped_text(text: str) -> str:
    """Unescape HTML entities, JSON unicode escapes, and invisible characters."""
    if not text:
        return ""
    cleaned = clean_invisible_chars(html_lib.unescape(text))
    return (
        cleaned.replace("\\u003d", "=")
        .replace("\\u003D", "=")
        .replace("\\u002f", "/")
        .replace("\\u002F", "/")
        .replace("\\u002b", "+")
        .replace("\\u002B", "+")
        .replace("\\/", "/")
    )


def is_paste_sh_url(url: str) -> bool:
    """Return True if the URL points to paste.sh."""
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except ValueError:
        return False
    host = (parsed.hostname or "").lower()
    return host == "paste.sh" or host.endswith(".paste.sh")


def try_decode_base64_text(token: str, max_depth: int = 3) -> Optional[str]:
    """Decode a Base64 or Base64url token to readable UTF-8 text (supports nested Base64)."""
    current = clean_invisible_chars(urllib.parse.unquote(token.strip())).strip().strip("\"'")
    # Also allow wrapped Base64 with whitespace inside when decoding a candidate block.
    current = re.sub(r"\s+", "", current)
    if len(current) < 12:
        return None

    decoded_text: Optional[str] = None
    for _ in range(max_depth):
        normalized = current.replace("-", "+").replace("_", "/")
        pad_len = (-len(normalized)) % 4
        if pad_len == 3:
            break
        normalized += "=" * pad_len

        try:
            raw_bytes = base64.b64decode(normalized, validate=True)
        except Exception:
            break

        try:
            text = raw_bytes.decode("utf-8").strip()
        except UnicodeDecodeError:
            break

        if not text:
            break

        sample = text[:512]
        printable = sum(1 for ch in sample if ch.isprintable() or ch in "\r\n\t")
        if sample and (printable / len(sample)) < 0.85:
            break

        decoded_text = text
        # If the decoded text itself looks like another Base64 string, unwrap recursively.
        compact = re.sub(r"\s+", "", text)
        if _BASE64_TOKEN_RE.fullmatch(compact) and not _HTTP_URL_RE.search(text):
            current = compact
            continue
        break

    return decoded_text


def try_decode_base64_to_url(token: str) -> Optional[str]:
    """Try decoding a Base64 or Base64url token into an HTTP(S) URL."""
    text = try_decode_base64_text(token)
    if not text:
        return None

    # Do not treat a full M3U playlist encoded in Base64 as a single stream URL.
    upper = text.upper()
    if "#EXTM3U" in upper or "#EXTINF" in upper:
        return None

    # Handle URL-encoded inner URLs (e.g., https%3A%2F%2Fpaste.sh%2F...).
    if text.lower().startswith(("http%3a", "https%3a")):
        text = urllib.parse.unquote(text).strip()

    match = _HTTP_URL_RE.search(text)
    if not match:
        # Handle paste.sh links without scheme (e.g. paste.sh/abc#key)
        bare = re.search(r"(?:^|\s)(paste\.sh/[^\s\"'<>]+)", text, re.IGNORECASE)
        if bare:
            return f"https://{bare.group(1).rstrip('.,;)]}')}"
        return None

    candidate = match.group(0).rstrip(".,;)]}")
    parsed = urllib.parse.urlparse(candidate)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return candidate
    return None


def _pick_best_candidate(
    candidates: Iterable[tuple[str, str, str]],
) -> Optional[ExtractedUrlResult]:
    """Select the best decoded URL, preferring paste.sh links."""
    fallback: Optional[ExtractedUrlResult] = None
    for source, raw_token, decoded_url in candidates:
        result = ExtractedUrlResult(
            target_url=decoded_url,
            source=source,
            raw_base64=raw_token,
        )
        if is_paste_sh_url(decoded_url):
            return result
        if fallback is None:
            fallback = result
    return fallback


def extract_from_url_string(input_url: str) -> Optional[ExtractedUrlResult]:
    """Inspect query parameters, fragment, path, and embedded tokens in a URL."""
    url = clean_invisible_chars(input_url).strip()
    if not url:
        return None

    if is_paste_sh_url(url):
        return ExtractedUrlResult(target_url=url, source="direct_paste_sh")

    parsed = urllib.parse.urlparse(url)
    candidates: list[tuple[str, str, str]] = []

    for _, values in urllib.parse.parse_qs(parsed.query, keep_blank_values=True).items():
        for value in values:
            decoded = try_decode_base64_to_url(value)
            if decoded:
                candidates.append(("url_param", value, decoded))

    if parsed.fragment:
        decoded = try_decode_base64_to_url(parsed.fragment)
        if decoded:
            candidates.append(("url_fragment", parsed.fragment, decoded))
        for _, values in urllib.parse.parse_qs(parsed.fragment, keep_blank_values=True).items():
            for value in values:
                decoded = try_decode_base64_to_url(value)
                if decoded:
                    candidates.append(("url_fragment", value, decoded))

    for segment in parsed.path.split("/"):
        if segment:
            decoded = try_decode_base64_to_url(segment)
            if decoded:
                candidates.append(("url_path", segment, decoded))

    unquoted = urllib.parse.unquote(url)
    for match in _BASE64_TOKEN_RE.finditer(unquoted):
        token = match.group(0)
        decoded = try_decode_base64_to_url(token)
        if decoded:
            candidates.append(("url_token", token, decoded))

    return _pick_best_candidate(candidates)


def extract_from_arbitrary_text(raw_text: str, source: str = "arbitrary_text") -> Optional[ExtractedUrlResult]:
    """Scan any unstructured text (HTML, posts, paragraphs) for Base64 URLs, paste.sh links, or Base64 M3U."""
    normalized = normalize_escaped_text(raw_text)
    if not normalized.strip():
        return None

    candidates: list[tuple[str, str, str]] = []
    m3u_direct: Optional[ExtractedUrlResult] = None

    # 1. Scan line by line and across wrapped lines.
    texts_to_scan = [normalized]
    # Also join consecutive Base64-only lines in case long Base64 wrapped across lines.
    collapsed_lines = re.sub(r"([A-Za-z0-9+/_-])\r?\n([A-Za-z0-9+/_=-])", r"\1\2", normalized)
    if collapsed_lines != normalized:
        texts_to_scan.append(collapsed_lines)

    for text_variant in texts_to_scan:
        for match in _BASE64_TOKEN_RE.finditer(text_variant):
            token = match.group(0)
            decoded_url = try_decode_base64_to_url(token)
            if decoded_url:
                candidates.append((source, token, decoded_url))
                continue

            if m3u_direct is None:
                decoded_plain = try_decode_base64_text(token)
                if decoded_plain and (
                    "#EXTM3U" in decoded_plain.upper()
                    or "#EXTINF" in decoded_plain.upper()
                ):
                    m3u_direct = ExtractedUrlResult(
                        target_url="base64://m3u",
                        source="direct_m3u_base64",
                        raw_base64=token,
                        decoded_text_content=decoded_plain,
                    )

    picked = _pick_best_candidate(candidates)
    if picked is not None:
        return picked

    # 2. Direct paste.sh URLs embedded in text.
    for url_match in _HTTP_URL_RE.finditer(normalized):
        candidate = url_match.group(0).rstrip(".,;)]}")
        if is_paste_sh_url(candidate):
            return ExtractedUrlResult(target_url=candidate, source=source)

    if m3u_direct is not None:
        return m3u_direct

    return None


def fetch_url_text(url: str, timeout: float = 20.0) -> str:
    """Download text/HTML from a URL using UTF-8 with fallback decoding."""
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            return data.decode(charset, errors="replace")
        except LookupError:
            return data.decode("utf-8", errors="replace")


def extract_target_url(
    input_text: str,
    fetcher: Callable[[str], str] = fetch_url_text,
) -> ExtractedUrlResult:
    """
    Parse any input (URL, raw Base64, or arbitrary text) to extract a target URL or M3U.

    - If input is pure Base64 -> decodes directly.
    - If input is a single HTTP(S) URL -> inspects URL parts, else fetches page body.
    - Otherwise -> scans arbitrary text for Base64 URLs, paste.sh links, or Base64 M3U.
    """
    cleaned_input = clean_invisible_chars(input_text).strip()
    if not cleaned_input:
        raise ValueError("La entrada está vacía.")

    # 1. Pure Base64 input (URL or direct M3U).
    if "\n" not in cleaned_input and not cleaned_input.lower().startswith(("http://", "https://")):
        raw_b64_url = try_decode_base64_to_url(cleaned_input)
        if raw_b64_url is not None:
            return ExtractedUrlResult(
                target_url=raw_b64_url,
                source="raw_base64",
                raw_base64=cleaned_input,
            )
        raw_b64_text = try_decode_base64_text(cleaned_input)
        if raw_b64_text and ("#EXTM3U" in raw_b64_text.upper() or "#EXTINF" in raw_b64_text.upper()):
            return ExtractedUrlResult(
                target_url="base64://m3u",
                source="direct_m3u_base64",
                raw_base64=cleaned_input,
                decoded_text_content=raw_b64_text,
            )

    # 2. Single HTTP(S) URL.
    is_single_url = "\n" not in cleaned_input and cleaned_input.lower().startswith(
        ("http://", "https://")
    )
    if is_single_url:
        parsed_input = urllib.parse.urlparse(cleaned_input)
        if parsed_input.scheme.lower() in ("http", "https") and parsed_input.netloc:
            direct_match = extract_from_url_string(cleaned_input)
            if direct_match is not None:
                return direct_match

            body = fetcher(cleaned_input)
            page_match = extract_from_arbitrary_text(body, source="page_body")
            if page_match is not None:
                return page_match

            raise ValueError(
                "No se encontró ninguna URL en Base64 ni enlace de paste.sh en esa URL ni en su contenido."
            )

    # 3. Arbitrary text (posts, HTML snippets, paragraphs, etc.).
    text_match = extract_from_arbitrary_text(cleaned_input, source="arbitrary_text")
    if text_match is not None:
        return text_match

    raise ValueError(
        "No se encontró ningún texto en Base64, enlace paste.sh ni lista M3U válida en el texto introducido."
    )
