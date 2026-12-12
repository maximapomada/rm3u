"""Unit tests for Base64 URL extraction and paste.sh AES-256-CBC decryption."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import numpy as np  # noqa: E402
from PySide6.QtCore import QPoint, QSize, Qt  # noqa: E402
from PySide6.QtMultimedia import QVideoFrame, QVideoFrameFormat  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from adb_uploader import (  # noqa: E402
    DEFAULT_ADB_PATH,
    DEFAULT_DEVICE_TARGET,
    DEFAULT_REMOTE_PATH,
    upload_m3u_content_via_adb,
)
from app import (  # noqa: E402
    ChannelTableModel,
    PasteM3UApp,
    _reexec_in_venv_if_needed,
    deinterlace_video_frame,
    sanitize_filename,
)
from paste_sh_client import (  # noqa: E402
    HttpResponseData,
    _aes256_decrypt_block,
    _aes256_encrypt_block,
    _expand_key_256,
    aes256_cbc_decrypt,
    aes256_cbc_encrypt,
    evp_bytes_to_key,
    fetch_and_resolve_paste,
    parse_paste_sh_url,
)
from reddit_parser import (  # noqa: E402
    build_reddit_json_url,
    fetch_reddit_posts,
    format_time_ago,
    format_time_ago_es,
    is_reddit_url,
    parse_copied_reddit_text,
    parse_reddit_html_fallback,
    parse_reddit_rss_payload,
)
from url_extractor import extract_target_url  # noqa: E402
from xtream_m3u import (  # noqa: E402
    XtreamAccountInfo,
    build_m3u_from_direct_streams,
    build_player_api_url,
    count_m3u_channels,
    describe_m3u_source_url,
    download_and_validate_m3u,
    extract_m3u_source_urls,
    extract_sample_stream_urls,
    find_first_working_m3u,
    is_valid_m3u_playlist,
    normalize_m3u_for_tivimate,
    parse_m3u_channels,
    parse_xtream_account_json,
)


SAMPLE_M3U = (
    "#EXTM3U\n"
    "#EXTINF:-1 tvg-id=\"Demo.es\",Canal Demo HD\n"
    "https://stream.example.com/live/demo.m3u8\n"
)


class TestAesAndPasteSh(unittest.TestCase):
    def test_fips_197_aes256_vector(self) -> None:
        # FIPS 197 Appendix C.3 AES-256 test vector
        key = bytes.fromhex(
            "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f"
        )
        pt = bytes.fromhex("00112233445566778899aabbccddeeff")
        expected_ct = bytes.fromhex("8ea2b7ca516745bfeafc49904b496089")

        rks = _expand_key_256(key)
        ct = _aes256_encrypt_block(pt, rks)
        self.assertEqual(ct, expected_ct)
        self.assertEqual(_aes256_decrypt_block(ct, rks), pt)

    def test_cbc_round_trip(self) -> None:
        key = hashlib.sha256(b"test-key").digest()
        iv = b"0123456789abcdef"
        data = SAMPLE_M3U.encode("utf-8")
        ct = aes256_cbc_encrypt(data, key, iv)
        self.assertEqual(aes256_cbc_decrypt(ct, key, iv), data)

    def test_parse_paste_sh_url(self) -> None:
        pid, raw_url, ckey = parse_paste_sh_url(
            "https://paste.sh/3eUAoqLI#2Y2h9dN7AGDYSXeKlaTpV0Y3"
        )
        self.assertEqual(pid, "3eUAoqLI")
        self.assertEqual(raw_url, "https://paste.sh/3eUAoqLI.txt")
        self.assertEqual(ckey, "2Y2h9dN7AGDYSXeKlaTpV0Y3")

    def test_fetch_plain_paste(self) -> None:
        def fake_fetch(url: str) -> HttpResponseData:
            self.assertEqual(url, "https://paste.sh/abc123.txt")
            return HttpResponseData(
                status=200,
                headers={"content-type": "text/plain; charset=utf-8"},
                body=SAMPLE_M3U,
            )

        res = fetch_and_resolve_paste("https://paste.sh/abc123", fetcher=fake_fetch)
        self.assertFalse(res.encrypted)
        self.assertEqual(res.content, SAMPLE_M3U)

    def _build_salted_payload(self, passphrase: str, mode: str) -> str:
        salt = b"12345678"
        pw = passphrase.encode("utf-8")
        if mode == "pbkdf2-1":
            derived = hashlib.pbkdf2_hmac("sha512", pw, salt, 1, 48)
            key, iv = derived[:32], derived[32:48]
        elif mode == "evp-md5":
            key, iv = evp_bytes_to_key(pw, salt, "md5")
        else:
            raise ValueError(mode)

        ct = aes256_cbc_encrypt(SAMPLE_M3U.encode("utf-8"), key, iv)
        blob = b"Salted__" + salt + ct
        return base64.b64encode(blob).decode("ascii")

    def test_fetch_encrypted_paste_with_header_server_key(self) -> None:
        paste_id = "3eUAoqLI"
        server_key = "ServerKeyXYZ"
        client_key = "2Y2h9dN7AGDYSXeKlaTpV0Y3"
        b64_ct = self._build_salted_payload(
            f"{paste_id}{server_key}{client_key}https://paste.sh",
            mode="pbkdf2-1",
        )

        def fake_fetch(url: str) -> HttpResponseData:
            self.assertEqual(url, f"https://paste.sh/{paste_id}.txt")
            return HttpResponseData(
                status=200,
                headers={
                    "content-type": "text/vnd.paste.sh-v3",
                    "x-server-key": server_key,
                },
                body=b64_ct,
            )

        res = fetch_and_resolve_paste(
            f"https://paste.sh/{paste_id}#{client_key}",
            fetcher=fake_fetch,
        )
        self.assertTrue(res.encrypted)
        self.assertEqual(res.content, SAMPLE_M3U)

    def test_fetch_encrypted_paste_with_line1_server_key_and_md5(self) -> None:
        paste_id = "xyz987"
        server_key = "Line1Key"
        client_key = "ClientFrag"
        b64_ct = self._build_salted_payload(
            f"{paste_id}{server_key}{client_key}https://paste.sh",
            mode="evp-md5",
        )

        def fake_fetch(_url: str) -> HttpResponseData:
            return HttpResponseData(
                status=200,
                headers={"content-type": "text/plain"},
                body=f"{server_key}\n{b64_ct}",
            )

        res = fetch_and_resolve_paste(
            f"https://paste.sh/{paste_id}#{client_key}",
            fetcher=fake_fetch,
        )
        self.assertTrue(res.encrypted)
        self.assertEqual(res.content, SAMPLE_M3U)

    def test_fetch_v3_paste_with_empty_html_serverkey_and_subject_header(self) -> None:
        paste_id = "3eUAoqLI"
        client_key = "2Y2h9dN7AGDYSXeKlaTpV0Y3"
        raw_with_subject = f"Subject: Demo Paste\n\n{SAMPLE_M3U}"

        salt = b"87654321"
        pw = f"{paste_id}{client_key}https://paste.sh".encode("utf-8")
        derived = hashlib.pbkdf2_hmac("sha512", pw, salt, 1, 48)
        ct = aes256_cbc_encrypt(raw_with_subject.encode("utf-8"), derived[:32], derived[32:48])
        b64_ct = base64.b64encode(b"Salted__" + salt + ct).decode("ascii")

        def fake_fetch(url: str) -> HttpResponseData:
            if url.endswith(".txt"):
                return HttpResponseData(
                    status=200,
                    headers={"content-type": "text/vnd.paste.sh-v3"},
                    body=b64_ct,
                )
            return HttpResponseData(
                status=200,
                headers={"content-type": "text/html"},
                body=(
                    '<script>serverkey = document.forms.bootstrap.serverkey.value;</script>'
                    '<input type="hidden" name="serverkey"value="">'
                ),
            )

        res = fetch_and_resolve_paste(
            f"https://paste.sh/{paste_id}#{client_key}",
            fetcher=fake_fetch,
        )
        self.assertTrue(res.encrypted)
        self.assertEqual(res.content, SAMPLE_M3U)


class TestUrlExtractor(unittest.TestCase):
    def test_extract_from_query_param_base64url(self) -> None:
        target = "https://paste.sh/3eUAoqLI#2Y2h9dN7AGDYSXeKlaTpV0Y3"
        encoded = base64.urlsafe_b64encode(target.encode("utf-8")).decode("ascii").rstrip("=")
        wrapper = f"https://redir.example.org/go?id=42&url={encoded}"

        res = extract_target_url(wrapper)
        self.assertEqual(res.target_url, target)
        self.assertEqual(res.source, "url_param")

    def test_extract_from_fragment(self) -> None:
        target = "https://paste.sh/test123"
        encoded = base64.b64encode(target.encode("utf-8")).decode("ascii")
        wrapper = f"https://example.com/view#{encoded}"

        res = extract_target_url(wrapper)
        self.assertEqual(res.target_url, target)
        self.assertEqual(res.source, "url_fragment")

    def test_extract_from_page_body_fallback(self) -> None:
        target = "https://paste.sh/fromBody#SecretKey123"
        encoded = base64.b64encode(target.encode("utf-8")).decode("ascii")
        other = base64.b64encode(b"https://other.example.com/skip").decode("ascii")
        html = f"<html><body><script>var a='{other}'; var b='{encoded}';</script></body></html>"

        res = extract_target_url("https://example.com/page/99", fetcher=lambda _u: html)
        self.assertEqual(res.target_url, target)
        self.assertEqual(res.source, "page_body")

    def test_direct_paste_sh_passthrough(self) -> None:
        target = "https://paste.sh/3eUAoqLI#2Y2h9dN7AGDYSXeKlaTpV0Y3"
        res = extract_target_url(target)
        self.assertEqual(res.target_url, target)
        self.assertEqual(res.source, "direct_paste_sh")

    def test_raw_base64_input(self) -> None:
        b64 = "aHR0cHM6Ly9wYXN0ZS5zaC92aDFLSjMwTCNlVVVJeUZFMWJLRlp4cDVOaWsyT1hNaVE="
        res = extract_target_url(b64)
        self.assertEqual(res.source, "raw_base64")
        self.assertTrue(res.target_url.startswith("https://paste.sh/"))

    def test_arbitrary_text_with_invisible_chars_and_wrapped_base64(self) -> None:
        b64 = "aHR0cHM6Ly9wYXN0ZS5zaC92aDFLSjMwTCNlVVVJeUZFMWJLRlp4cDVOaWsyT1hNaVE="
        messy = f"Aquí tienes el enlace:\n{b64[:20]}\u200b\n{b64[20:]}\nDisfrútalo!"
        res = extract_target_url(messy)
        self.assertEqual(res.source, "arbitrary_text")
        self.assertEqual(res.target_url, "https://paste.sh/vh1KJ30L#eUUIyFE1bKFZxp5Nik2OXMiQ")

    def test_arbitrary_text_with_nested_base64(self) -> None:
        inner = base64.b64encode(b"https://paste.sh/nested99#key99").decode("ascii")
        outer = base64.b64encode(inner.encode("ascii")).decode("ascii")
        res = extract_target_url(f"Post random -> {outer} fin")
        self.assertEqual(res.target_url, "https://paste.sh/nested99#key99")

    def test_arbitrary_text_with_direct_m3u_base64(self) -> None:
        m3u_b64 = base64.b64encode(SAMPLE_M3U.encode("utf-8")).decode("ascii")
        res = extract_target_url(f"Lista directa:\n{m3u_b64}")
        self.assertEqual(res.source, "direct_m3u_base64")
        self.assertEqual(res.decoded_text_content, SAMPLE_M3U.strip())


class TestRedditParser(unittest.TestCase):
    def test_reddit_url_detection_and_json_url(self) -> None:
        self.assertTrue(is_reddit_url("https://www.reddit.com/r/test/comments/abc123/post/"))
        self.assertTrue(is_reddit_url("https://redd.it/abc123"))
        self.assertFalse(is_reddit_url("https://paste.sh/abc123"))
        self.assertEqual(
            build_reddit_json_url("https://www.reddit.com/r/test/comments/abc123/post/"),
            "https://www.reddit.com/r/test/comments/abc123/post.json?raw_json=1",
        )

    def test_format_time_ago_es(self) -> None:
        now = 1_700_000_000.0
        self.assertEqual(format_time_ago_es(now - 45, now), "hace 45 s")
        self.assertEqual(format_time_ago_es(now - 15 * 60, now), "hace 15 min")
        self.assertEqual(format_time_ago_es(now - 4 * 3600, now), "hace 4 h")
        self.assertEqual(format_time_ago_es(now - 3 * 86400, now), "hace 3 d")

    def test_fetch_single_reddit_post_json(self) -> None:
        now = 1_700_000_000.0
        b64_body = "aHR0cHM6Ly9wYXN0ZS5zaC92aDFLSjMwTCNlVVVJeUZFMWJLRlp4cDVOaWsyT1hNaVE="
        mock_json = [
            {
                "kind": "Listing",
                "data": {
                    "children": [
                        {
                            "kind": "t3",
                            "data": {
                                "title": '"One More Saturday Night"',
                                "author": "capl66",
                                "link_flair_text": "Xtream",
                                "created_utc": now - 4 * 3600,
                                "selftext": b64_body,
                                "permalink": "/r/test/comments/abc123/one_more_saturday_night/",
                            },
                        }
                    ]
                },
            },
            {"kind": "Listing", "data": {"children": []}},
        ]

        posts = fetch_reddit_posts(
            "https://www.reddit.com/r/test/comments/abc123/one_more_saturday_night/",
            fetcher=lambda _u: json.dumps(mock_json),
            now_utc=now,
        )
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].time_ago, "hace 4 h")
        self.assertEqual(posts[0].author, "capl66")
        self.assertEqual(posts[0].flair, "Xtream")
        self.assertTrue(posts[0].extracted_url.target_url.startswith("https://paste.sh/"))

    def test_fetch_reddit_listing_multiple_posts(self) -> None:
        now = 1_700_000_000.0
        p1 = base64.b64encode(b"https://paste.sh/post1#key1").decode("ascii")
        p2 = base64.b64encode(b"https://paste.sh/post2#key2").decode("ascii")
        mock_listing = {
            "kind": "Listing",
            "data": {
                "children": [
                    {
                        "kind": "t3",
                        "data": {
                            "title": "Post sin base64",
                            "author": "other",
                            "created_utc": now - 600,
                            "selftext": "solo texto normal",
                        },
                    },
                    {
                        "kind": "t3",
                        "data": {
                            "title": "Lista Uno",
                            "author": "capl66",
                            "link_flair_text": "Xtream",
                            "created_utc": now - 2 * 3600,
                            "selftext": p1,
                        },
                    },
                    {
                        "kind": "t3",
                        "data": {
                            "title": "Lista Dos",
                            "author": "capl66",
                            "link_flair_text": "M3U",
                            "created_utc": now - 2 * 86400,
                            "selftext": p2,
                        },
                    },
                ]
            },
        }

        posts = fetch_reddit_posts(
            "https://www.reddit.com/r/test/",
            fetcher=lambda _u: json.dumps(mock_listing),
            now_utc=now,
        )
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0].time_ago, "hace 2 h")
        self.assertEqual(posts[0].extracted_url.target_url, "https://paste.sh/post1#key1")
        self.assertEqual(posts[1].time_ago, "hace 2 d")
        self.assertEqual(posts[1].extracted_url.target_url, "https://paste.sh/post2#key2")

    def test_parse_reddit_rss_payload(self) -> None:
        now = 1_700_000_000.0
        b64 = "aHR0cHM6Ly9wYXN0ZS5zaC92aDFLSjMwTCNlVVVJeUZFMWJLRlp4cDVOaWsyT1hNaVE="
        xml = f"""<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>One More Saturday Night</title>
            <author><name>/u/capl66</name></author>
            <updated>2023-11-14T18:13:20Z</updated>
            <link href="https://www.reddit.com/r/IPTV_ZONENEW/comments/abc/" />
            <content type="html">&lt;p&gt;{b64.replace('=', '&#61;')}&lt;/p&gt;</content>
          </entry>
        </feed>"""
        posts = parse_reddit_rss_payload(xml, now_utc=now)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].author, "capl66")
        self.assertEqual(posts[0].time_ago, "hace 4 h")
        self.assertTrue(posts[0].extracted_url.target_url.startswith("https://paste.sh/"))

    def test_parse_shreddit_html_with_escaped_base64(self) -> None:
        now = 1_700_000_000.0
        b64_escaped = "aHR0cHM6Ly9wYXN0ZS5zaC92aDFLSjMwTCNlVVVJeUZFMWJLRlp4cDVOaWsyT1hNaVE\\u003d"
        html_doc = f"""
        <shreddit-post post-title="One More" author="capl66"
          created-timestamp="2023-11-14T18:13:20Z"
          permalink="/r/IPTV_ZONENEW/comments/xyz/">
          <div>{b64_escaped}</div>
        </shreddit-post>
        """
        posts = parse_reddit_html_fallback(html_doc, "https://www.reddit.com/r/IPTV_ZONENEW/", now_utc=now)
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].time_ago, "hace 4 h")
        self.assertEqual(posts[0].author, "capl66")

    def test_parse_copied_reddit_text(self) -> None:
        copied = """
        u/capl66 Scraper • hace 4 h
        "One More Saturday Night"
        Xtream
        aHR0cHM6Ly9wYXN0ZS5zaC92aDFLSjMwTCNlVVVJeUZFMWJLRlp4cDVOaWsyT1hNaVE=
        28 4 Compartir

        u/other_user

        •

        2 hr. ago

        Second Playlist

        Xtream

        aHR0cHM6Ly9wYXN0ZS5zaC9zZWNvbmQxMjMja2V5NDU2
        """
        posts = parse_copied_reddit_text(copied)
        self.assertEqual(len(posts), 2)
        self.assertEqual(posts[0].time_ago, "hace 4 h")
        self.assertEqual(posts[0].author, "capl66")
        self.assertEqual(posts[0].title, '"One More Saturday Night"')
        self.assertTrue(posts[0].extracted_url.target_url.startswith("https://paste.sh/"))
        self.assertEqual(posts[1].time_ago, "hace 2 h")
        self.assertEqual(posts[1].author, "other_user")
        self.assertEqual(posts[1].title, "Second Playlist")

    def test_fetch_reddit_blocked_reports_advice(self) -> None:
        def blocked(_url: str) -> str:
            raise RuntimeError("HTTP Error 403: Blocked")

        with self.assertRaises(ValueError) as ctx:
            fetch_reddit_posts("https://www.reddit.com/r/IPTV_ZONENEW/", fetcher=blocked)
        self.assertIn("Reddit bloqueó", str(ctx.exception))
        self.assertIn("Ctrl+A", str(ctx.exception))


class TestAdbUploader(unittest.TestCase):
    def test_adb_connect_rm_and_push_sequence(self) -> None:
        calls: list[list[str]] = []
        pushed_payloads: list[str] = []

        with tempfile.TemporaryDirectory() as fake_dir:
            fake_adb = Path(fake_dir) / "adb.exe"
            fake_adb.write_text("", encoding="utf-8")

            def fake_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                calls.append(cmd)
                if cmd[1] == "connect":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=f"connected to {DEFAULT_DEVICE_TARGET}", stderr=""
                    )
                if len(cmd) >= 4 and cmd[3] == "push":
                    pushed_payloads.append(Path(cmd[4]).read_text(encoding="utf-8"))
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout="1 file pushed.", stderr=""
                    )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            res = upload_m3u_content_via_adb(
                m3u_content=SAMPLE_M3U,
                adb_path=str(fake_adb),
                device=DEFAULT_DEVICE_TARGET,
                remote_path=DEFAULT_REMOTE_PATH,
                runner=fake_runner,
            )

        self.assertEqual(res.device, "192.168.0.19:5555")
        self.assertEqual(res.remote_path, "/sdcard/Download/mvs_.m3u")
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][1:], ["connect", "192.168.0.19:5555"])
        self.assertEqual(
            calls[1][1:],
            ["-s", "192.168.0.19:5555", "shell", "rm", "-f", "/sdcard/Download/mvs_.m3u"],
        )
        self.assertEqual(calls[2][1:4], ["-s", "192.168.0.19:5555", "push"])
        self.assertEqual(Path(calls[2][4]).name, "mvs_.m3u")
        self.assertEqual(calls[2][5], "/sdcard/Download/mvs_.m3u")
        self.assertEqual(pushed_payloads, [SAMPLE_M3U])

    def test_adb_connect_failure_raises(self) -> None:
        with tempfile.TemporaryDirectory() as fake_dir:
            fake_adb = Path(fake_dir) / "adb.exe"
            fake_adb.write_text("", encoding="utf-8")

            def fail_connect(cmd: list[str]) -> subprocess.CompletedProcess[str]:
                return subprocess.CompletedProcess(
                    cmd, 0, stdout="unable to connect to 192.168.0.19:5555:10061", stderr=""
                )

            with self.assertRaises(RuntimeError):
                upload_m3u_content_via_adb(
                    m3u_content=SAMPLE_M3U,
                    adb_path=str(fake_adb),
                    runner=fail_connect,
                )


class TestXtreamM3u(unittest.TestCase):
    def test_extract_m3u_source_urls_prefers_m3u_plus(self) -> None:
        paste_body = (
            "http://example.com/get.php?username=u1&password=p1&type=m3u\n"
            "http://example.com/get.php?username=u1&password=p1&type=m3u_plus\n"
            "http://example.com/get.php?username=u2&password=p2&type=m3u\n"
        )
        urls = extract_m3u_source_urls(paste_body, prefer_m3u_plus=True)
        self.assertEqual(len(urls), 3)
        self.assertIn("type=m3u_plus", urls[0])
        self.assertEqual(describe_m3u_source_url(urls[0]), "example.com | user:u1 | m3u_plus")

        deduped = extract_m3u_source_urls(paste_body, prefer_m3u_plus=True, dedupe_accounts=True)
        self.assertEqual(len(deduped), 2)
        self.assertIn("type=m3u_plus", deduped[0])

    def test_validates_m3u_and_finds_first_working(self) -> None:
        self.assertFalse(is_valid_m3u_playlist("http://example.com/get.php?username=a"))
        self.assertTrue(is_valid_m3u_playlist("\ufeff#EXTM3U\n#EXTINF:-1,Ch1\nhttp://a/1"))
        self.assertEqual(count_m3u_channels(SAMPLE_M3U), 1)

        urls = [
            "http://dead.example/get.php?username=a&type=m3u_plus",
            "http://empty.example/get.php?username=b&type=m3u_plus",
            "http://live.example/get.php?username=c&type=m3u_plus",
        ]

        def fake_fetch(url: str) -> str:
            if "dead" in url:
                raise TimeoutError("timed out")
            if "empty" in url:
                return "#EXTM3U\n"
            return f"\ufeff{SAMPLE_M3U}"

        res = find_first_working_m3u(urls, fetcher=fake_fetch)
        self.assertEqual(res.source_url, urls[2])
        self.assertEqual(res.channel_count, 1)
        self.assertTrue(res.content.startswith("#EXTM3U"))

        with self.assertRaises(ValueError):
            download_and_validate_m3u(urls[1], fetcher=fake_fetch)

    def test_interleave_hosts_and_build_direct_streams_for_tivimate(self) -> None:
        paste_body = (
            "http://host1.example/get.php?username=a&password=1&type=m3u_plus\n"
            "http://host1.example/get.php?username=b&password=2&type=m3u_plus\n"
            "http://host2.example/get.php?username=c&password=3&type=m3u_plus\n"
        )
        urls = extract_m3u_source_urls(paste_body, prefer_m3u_plus=True, dedupe_accounts=True)
        self.assertIn("host1.example", urls[0])
        self.assertIn("host2.example", urls[1])
        self.assertIn("host1.example", urls[2])

        direct_paste = "Canal Uno,http://cdn.example/live/ch1.m3u8\nhttp://cdn.example/live/201.ts\n"
        res = build_m3u_from_direct_streams(direct_paste)
        self.assertIsNotNone(res)
        assert res is not None
        self.assertEqual(res.channel_count, 2)
        self.assertTrue(res.content.startswith("#EXTM3U\n#EXTINF:-1 tvg-name=\"Canal Uno\",Canal Uno\n"))

        normalized = normalize_m3u_for_tivimate("\ufeff\r\n#EXTINF:-1,Demo\r\nhttp://x/1\r\n")
        self.assertTrue(normalized.startswith("#EXTM3U\n#EXTINF:-1,Demo\nhttp://x/1\n"))
        self.assertNotIn("\r", normalized)

    def test_player_api_and_stream_401_filtering(self) -> None:
        self.assertEqual(
            build_player_api_url("http://s.example:80/get.php?username=u1&password=p1&type=m3u_plus"),
            "http://s.example:80/player_api.php?username=u1&password=p1",
        )
        active = parse_xtream_account_json(
            '{"user_info":{"auth":1,"status":"Active","active_cons":0,"max_connections":"2","exp_date":"2524608000"}}'
        )
        self.assertIsNotNone(active)
        assert active is not None
        self.assertTrue(active.is_usable)
        self.assertIn("0/2", active.format_summary())

        saturated = parse_xtream_account_json(
            '{"user_info":{"auth":1,"status":"Active","active_cons":1,"max_connections":"1","exp_date":"2524608000"}}'
        )
        assert saturated is not None
        self.assertFalse(saturated.is_usable)

        m3u_401 = "#EXTM3U\n#EXTINF:-1,##### SEP #####\nhttp://s.example/sep\n#EXTINF:-1,Canal 1\nhttp://s.example/bad/1\n"
        m3u_ok = "#EXTM3U\n#EXTINF:-1,Canal Bueno\nhttp://s.example/good/2\n"
        self.assertEqual(extract_sample_stream_urls(m3u_401, limit=2), ["http://s.example/bad/1"])

        urls = [
            "http://s.example/get.php?username=bad&password=1&type=m3u_plus",
            "http://s.example/get.php?username=good&password=2&type=m3u_plus",
        ]

        res = find_first_working_m3u(
            urls,
            fetcher=lambda u: m3u_401 if "bad" in u else m3u_ok,
            stream_prober=lambda s: "good" in s,
        )
        self.assertEqual(res.source_url, urls[1])
        self.assertEqual(res.channel_count, 1)

    def test_parse_m3u_channels_and_model_filter(self) -> None:
        m3u = (
            '#EXTM3U\n'
            '#EXTINF:-1 tvg-id="es1" tvg-name="La 1 HD" tvg-logo="http://img/1.png" group-title="SPAIN",La 1 HD\n'
            'http://s.example/live/1\n'
            '#EXTINF:-1 tvg-name="UFC 335" group-title="VIP | EVENTS",UFC 335\n'
            'http://s.example/live/2\n'
        )
        channels = parse_m3u_channels(m3u)
        self.assertEqual(len(channels), 2)
        self.assertEqual(channels[0].group, "SPAIN")
        self.assertEqual(channels[0].name, "La 1 HD")
        self.assertEqual(channels[0].logo, "http://img/1.png")
        self.assertEqual(channels[1].group, "VIP | EVENTS")

        model = ChannelTableModel()
        model.set_channels(channels)
        self.assertEqual(model.rowCount(), 2)
        self.assertEqual(model.apply_filter("SPAIN", ""), 1)
        self.assertEqual(model.channel_at(0).name, "La 1 HD")  # type: ignore[union-attr]
        self.assertEqual(model.apply_filter("Todos los grupos", "ufc"), 1)
        self.assertEqual(model.channel_at(0).name, "UFC 335")  # type: ignore[union-attr]


class TestGuiSmoke(unittest.TestCase):
    def test_gui_initializes_cleanly(self) -> None:
        self.assertEqual(sanitize_filename('hace 4 h - "One More"'), "hace 4 h - _One More_")
        qt_app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(qt_app)
        win = PasteM3UApp()
        try:
            self.assertEqual(win._get_input_text(), "")
            self.assertEqual(win.adb_device_edit.text(), DEFAULT_DEVICE_TARGET)
            self.assertEqual(win.adb_remote_edit.text(), DEFAULT_REMOTE_PATH)
            self.assertEqual(win.adb_path_edit.text(), DEFAULT_ADB_PATH)
            self.assertFalse(win.btn_check.isEnabled())
            self.assertFalse(win.btn_upload.isEnabled())

            self.assertEqual(win.btn_play_selected.text(), "▶")
            self.assertEqual(win.btn_stop.text(), "■")
            self.assertEqual(win.btn_mute.text(), "🔊")
            self.assertEqual(win.btn_deinterlace.text(), "DI")
            self.assertTrue(win.btn_deinterlace.isChecked())
            self.assertEqual(win.btn_detach.text(), "⧉")
            self.assertEqual(win.btn_fullscreen.text(), "⛶")

            win.btn_deinterlace.click()
            self.assertFalse(win._deinterlace_enabled)
            win.btn_deinterlace.click()
            self.assertTrue(win._deinterlace_enabled)

            # Detach into frameless always-on-top resizable floating window and reattach cleanly.
            win.btn_detach.click()
            self.assertIsNotNone(win._detached_window)
            assert win._detached_window is not None
            flags = win._detached_window.windowFlags()
            self.assertTrue(bool(flags & Qt.WindowStaysOnTopHint))
            self.assertTrue(bool(flags & Qt.FramelessWindowHint))
            self.assertTrue(win.btn_detach.isChecked())
            self.assertEqual(win._detached_window._controls.btn_min.text(), "_")
            self.assertEqual(win._detached_window._controls.btn_max.text(), "□")
            self.assertEqual(win._detached_window._controls.btn_close.text(), "✕")
            self.assertIs(win.video_widget.parent(), win._detached_window)
            self.assertEqual(win.video_widget.minimumHeight(), 0)
            win._detached_window.resize(240, 135)
            qt_app.processEvents()
            self.assertLessEqual(win.video_widget.height(), 135)
            # Verify generous corner tolerance (e.g. 20px inside bottom-right corner) & double-arrow cursor.
            corner_pt = QPoint(win.video_widget.viewport().width() - 20, win.video_widget.viewport().height() - 20)
            edges = win.video_widget._edges_at(corner_pt)
            self.assertEqual(edges, Qt.RightEdge | Qt.BottomEdge)
            win.video_widget._update_edge_cursor(edges)
            self.assertEqual(win.video_widget.viewport().cursor().shape(), Qt.SizeFDiagCursor)
            self.assertEqual(win._detached_window._hit_test_border(QPoint(10, 10)), 13)  # HTTOPLEFT
            self.assertEqual(win._detached_window._hit_test_border(QPoint(230, 125)), 17)  # HTBOTTOMRIGHT

            # Toggle fullscreen from detached and back cleanly.
            win.on_toggle_fullscreen()
            self.assertIsNotNone(win._fullscreen_window)
            self.assertIs(win.video_widget.parent(), win._fullscreen_window)
            win.on_toggle_fullscreen()
            self.assertIsNone(win._fullscreen_window)
            self.assertIs(win.video_widget.parent(), win._detached_window)

            win.btn_detach.click()
            self.assertIsNone(win._detached_window)
            self.assertFalse(win.btn_detach.isChecked())
            self.assertEqual(win.video_widget.minimumHeight(), 240)
            self.assertIsNot(win.video_widget.parent(), None)
        finally:
            win.close()

    def test_deinterlace_video_frame_nv12(self) -> None:
        _ = QApplication.instance() or QApplication([])
        fmt = QVideoFrameFormat(QSize(16, 8), QVideoFrameFormat.Format_NV12)
        frame = QVideoFrame(fmt)
        self.assertTrue(frame.map(QVideoFrame.ReadWrite))
        bpl = frame.bytesPerLine(0)
        arr = np.frombuffer(frame.bits(0), dtype=np.uint8, count=8 * bpl).reshape((8, bpl))
        # Left half: combed interlaced rows (200, 0, 200, 0).
        # Right half: monotonic progressive edge (0, 50, 150, 200) -> must remain untouched (no blur).
        arr[0::2, :8] = 200
        arr[1::2, :8] = 0
        arr[0, 8:] = 0
        arr[1, 8:] = 40
        arr[2, 8:] = 160
        arr[3, 8:] = 180
        arr[4, 8:] = 200
        frame.unmap()

        out = deinterlace_video_frame(frame)
        self.assertTrue(out.map(QVideoFrame.ReadOnly))
        out_arr = np.frombuffer(out.bits(0), dtype=np.uint8, count=8 * bpl).reshape((8, bpl))
        # Combed left half smoothed to 200; progressive right half stays untouched (40, 180).
        self.assertEqual(int(out_arr[1, 0]), 200)
        self.assertEqual(int(out_arr[3, 0]), 200)
        self.assertEqual(int(out_arr[1, 10]), 40)
        self.assertEqual(int(out_arr[3, 10]), 180)
        out.unmap()

    def test_english_generate_m3u_edition(self) -> None:
        _ = QApplication.instance() or QApplication([])
        win = PasteM3UApp(enable_adb=False, lang="en")
        try:
            self.assertEqual(win.windowTitle(), "M3U Playlist Generator")
            self.assertEqual(win.btn_process.text(), "Process & view lists")
            self.assertEqual(win.btn_check.text(), "Check list")
            self.assertEqual(win.btn_generate.text(), "Generate M3U")
            self.assertFalse(hasattr(win, "adb_device_edit"))
            self.assertEqual(win.group_combo.currentText(), "All groups")
        finally:
            win.close()

    def test_english_reddit_and_xtream_formatting(self) -> None:
        self.assertEqual(format_time_ago(0.0, now_utc=4 * 3600.0, lang="en"), "4 h ago")
        sample = (
            "u/capl66 Scraper • 4 hr. ago\n"
            '"Weekend Sports"\n'
            "aHR0cHM6Ly9wYXN0ZS5zaC8zZVVBb3FMSSNLRVkxMjM=\n"
        )
        posts = parse_copied_reddit_text(sample, lang="en")
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0].time_ago, "4 h ago")

        info = XtreamAccountInfo(
            status="Active",
            active_cons=1,
            max_connections=3,
            exp_date=1767225600,
        )
        summary = info.format_summary(lang="en")
        self.assertIn("connections 1/3", summary)
        self.assertIn("expires 2026-01-01", summary)

    def test_reexec_in_venv_if_needed(self) -> None:
        app_en_path = Path(PROJECT_ROOT) / "app_en.py"
        expected_venv = Path(PROJECT_ROOT) / ".venv" / "Scripts" / "python.exe"
        with (
            patch("app.importlib.util.find_spec", return_value=None),
            patch.dict(os.environ, {}, clear=False),
            patch.object(sys, "argv", [str(app_en_path)]),
            patch("app.subprocess.call", return_value=0) as mock_call,
        ):
            os.environ.pop("_PASTE_M3U_REEXEC", None)
            with self.assertRaises(SystemExit) as ctx:
                _reexec_in_venv_if_needed()
            self.assertEqual(ctx.exception.code, 0)
            mock_call.assert_called_once()
            called_cmd = mock_call.call_args.args[0]
            self.assertEqual(Path(called_cmd[0]), expected_venv)
            self.assertEqual(Path(called_cmd[1]), app_en_path.resolve())


if __name__ == "__main__":
    unittest.main()
