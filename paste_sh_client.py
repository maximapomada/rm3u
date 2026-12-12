"""Fetch and decrypt paste.sh URLs (encrypted or plain text) into M3U content."""

from __future__ import annotations

import base64
import hashlib
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Callable, Optional

from url_extractor import DEFAULT_HEADERS, is_paste_sh_url

try:
    from cryptography.hazmat.primitives import padding as _crypto_padding
    from cryptography.hazmat.primitives.ciphers import (
        Cipher as _CryptoCipher,
        algorithms as _crypto_algorithms,
        modes as _crypto_modes,
    )

    _HAS_CRYPTOGRAPHY = True
except ImportError:
    _HAS_CRYPTOGRAPHY = False


# --- Pure-Python AES-256-CBC fallback (no external dependencies required) ---

_SBOX = (
    0x63, 0x7C, 0x77, 0x7B, 0xF2, 0x6B, 0x6F, 0xC5, 0x30, 0x01, 0x67, 0x2B, 0xFE, 0xD7, 0xAB, 0x76,
    0xCA, 0x82, 0xC9, 0x7D, 0xFA, 0x59, 0x47, 0xF0, 0xAD, 0xD4, 0xA2, 0xAF, 0x9C, 0xA4, 0x72, 0xC0,
    0xB7, 0xFD, 0x93, 0x26, 0x36, 0x3F, 0xF7, 0xCC, 0x34, 0xA5, 0xE5, 0xF1, 0x71, 0xD8, 0x31, 0x15,
    0x04, 0xC7, 0x23, 0xC3, 0x18, 0x96, 0x05, 0x9A, 0x07, 0x12, 0x80, 0xE2, 0xEB, 0x27, 0xB2, 0x75,
    0x09, 0x83, 0x2C, 0x1A, 0x1B, 0x6E, 0x5A, 0xA0, 0x52, 0x3B, 0xD6, 0xB3, 0x29, 0xE3, 0x2F, 0x84,
    0x53, 0xD1, 0x00, 0xED, 0x20, 0xFC, 0xB1, 0x5B, 0x6A, 0xCB, 0xBE, 0x39, 0x4A, 0x4C, 0x58, 0xCF,
    0xD0, 0xEF, 0xAA, 0xFB, 0x43, 0x4D, 0x33, 0x85, 0x45, 0xF9, 0x02, 0x7F, 0x50, 0x3C, 0x9F, 0xA8,
    0x51, 0xA3, 0x40, 0x8F, 0x92, 0x9D, 0x38, 0xF5, 0xBC, 0xB6, 0xDA, 0x21, 0x10, 0xFF, 0xF3, 0xD2,
    0xCD, 0x0C, 0x13, 0xEC, 0x5F, 0x97, 0x44, 0x17, 0xC4, 0xA7, 0x7E, 0x3D, 0x64, 0x5D, 0x19, 0x73,
    0x60, 0x81, 0x4F, 0xDC, 0x22, 0x2A, 0x90, 0x88, 0x46, 0xEE, 0xB8, 0x14, 0xDE, 0x5E, 0x0B, 0xDB,
    0xE0, 0x32, 0x3A, 0x0A, 0x49, 0x06, 0x24, 0x5C, 0xC2, 0xD3, 0xAC, 0x62, 0x91, 0x95, 0xE4, 0x79,
    0xE7, 0xC8, 0x37, 0x6D, 0x8D, 0xD5, 0x4E, 0xA9, 0x6C, 0x56, 0xF4, 0xEA, 0x65, 0x7A, 0xAE, 0x08,
    0xBA, 0x78, 0x25, 0x2E, 0x1C, 0xA6, 0xB4, 0xC6, 0xE8, 0xDD, 0x74, 0x1F, 0x4B, 0xBD, 0x8B, 0x8A,
    0x70, 0x3E, 0xB5, 0x66, 0x48, 0x03, 0xF6, 0x0E, 0x61, 0x35, 0x57, 0xB9, 0x86, 0xC1, 0x1D, 0x9E,
    0xE1, 0xF8, 0x98, 0x11, 0x69, 0xD9, 0x8E, 0x94, 0x9B, 0x1E, 0x87, 0xE9, 0xCE, 0x55, 0x28, 0xDF,
    0x8C, 0xA1, 0x89, 0x0D, 0xBF, 0xE6, 0x42, 0x68, 0x41, 0x99, 0x2D, 0x0F, 0xB0, 0x54, 0xBB, 0x16,
)

_INV_SBOX = (
    0x52, 0x09, 0x6A, 0xD5, 0x30, 0x36, 0xA5, 0x38, 0xBF, 0x40, 0xA3, 0x9E, 0x81, 0xF3, 0xD7, 0xFB,
    0x7C, 0xE3, 0x39, 0x82, 0x9B, 0x2F, 0xFF, 0x87, 0x34, 0x8E, 0x43, 0x44, 0xC4, 0xDE, 0xE9, 0xCB,
    0x54, 0x7B, 0x94, 0x32, 0xA6, 0xC2, 0x23, 0x3D, 0xEE, 0x4C, 0x95, 0x0B, 0x42, 0xFA, 0xC3, 0x4E,
    0x08, 0x2E, 0xA1, 0x66, 0x28, 0xD9, 0x24, 0xB2, 0x76, 0x5B, 0xA2, 0x49, 0x6D, 0x8B, 0xD1, 0x25,
    0x72, 0xF8, 0xF6, 0x64, 0x86, 0x68, 0x98, 0x16, 0xD4, 0xA4, 0x5C, 0xCC, 0x5D, 0x65, 0xB6, 0x92,
    0x6C, 0x70, 0x48, 0x50, 0xFD, 0xED, 0xB9, 0xDA, 0x5E, 0x15, 0x46, 0x57, 0xA7, 0x8D, 0x9D, 0x84,
    0x90, 0xD8, 0xAB, 0x00, 0x8C, 0xBC, 0xD3, 0x0A, 0xF7, 0xE4, 0x58, 0x05, 0xB8, 0xB3, 0x45, 0x06,
    0xD0, 0x2C, 0x1E, 0x8F, 0xCA, 0x3F, 0x0F, 0x02, 0xC1, 0xAF, 0xBD, 0x03, 0x01, 0x13, 0x8A, 0x6B,
    0x3A, 0x91, 0x11, 0x41, 0x4F, 0x67, 0xDC, 0xEA, 0x97, 0xF2, 0xCF, 0xCE, 0xF0, 0xB4, 0xE6, 0x73,
    0x96, 0xAC, 0x74, 0x22, 0xE7, 0xAD, 0x35, 0x85, 0xE2, 0xF9, 0x37, 0xE8, 0x1C, 0x75, 0xDF, 0x6E,
    0x47, 0xF1, 0x1A, 0x71, 0x1D, 0x29, 0xC5, 0x89, 0x6F, 0xB7, 0x62, 0x0E, 0xAA, 0x18, 0xBE, 0x1B,
    0xFC, 0x56, 0x3E, 0x4B, 0xC6, 0xD2, 0x79, 0x20, 0x9A, 0xDB, 0xC0, 0xFE, 0x78, 0xCD, 0x5A, 0xF4,
    0x1F, 0xDD, 0xA8, 0x33, 0x88, 0x07, 0xC7, 0x31, 0xB1, 0x12, 0x10, 0x59, 0x27, 0x80, 0xEC, 0x5F,
    0x60, 0x51, 0x7F, 0xA9, 0x19, 0xB5, 0x4A, 0x0D, 0x2D, 0xE5, 0x7A, 0x9F, 0x93, 0xC9, 0x9C, 0xEF,
    0xA0, 0xE0, 0x3B, 0x4D, 0xAE, 0x2A, 0xF5, 0xB0, 0xC8, 0xEB, 0xBB, 0x3C, 0x83, 0x53, 0x99, 0x61,
    0x17, 0x2B, 0x04, 0x7E, 0xBA, 0x77, 0xD6, 0x26, 0xE1, 0x69, 0x14, 0x63, 0x55, 0x21, 0x0C, 0x7D,
)

_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36)


def _gmul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


_MUL2 = tuple(_gmul(i, 2) for i in range(256))
_MUL3 = tuple(_gmul(i, 3) for i in range(256))
_MUL9 = tuple(_gmul(i, 9) for i in range(256))
_MUL11 = tuple(_gmul(i, 11) for i in range(256))
_MUL13 = tuple(_gmul(i, 13) for i in range(256))
_MUL14 = tuple(_gmul(i, 14) for i in range(256))


def _expand_key_256(key: bytes) -> list[bytes]:
    """Expand a 32-byte AES-256 key into 15 round keys (16 bytes each)."""
    if len(key) != 32:
        raise ValueError("AES-256 requiere una clave de exactamente 32 bytes.")

    w = [list(key[i : i + 4]) for i in range(0, 32, 4)]
    for i in range(8, 60):
        temp = list(w[i - 1])
        if i % 8 == 0:
            temp = [_SBOX[temp[1]], _SBOX[temp[2]], _SBOX[temp[3]], _SBOX[temp[0]]]
            temp[0] ^= _RCON[(i // 8) - 1]
        elif i % 8 == 4:
            temp = [_SBOX[b] for b in temp]
        prev = w[i - 8]
        w.append([prev[j] ^ temp[j] for j in range(4)])

    return [bytes(w[4 * r] + w[4 * r + 1] + w[4 * r + 2] + w[4 * r + 3]) for r in range(15)]


def _aes256_encrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    """Encrypt a single 16-byte block with AES-256 (used in tests and verification)."""
    s = [block[i] ^ round_keys[0][i] for i in range(16)]
    for rnd in range(1, 14):
        s = [_SBOX[b] for b in s]
        # ShiftRows
        s = [
            s[0], s[5], s[10], s[15],
            s[4], s[9], s[14], s[3],
            s[8], s[13], s[2], s[7],
            s[12], s[1], s[6], s[11],
        ]
        # MixColumns
        out = [0] * 16
        for c in range(0, 16, 4):
            a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
            out[c] = _MUL2[a0] ^ _MUL3[a1] ^ a2 ^ a3
            out[c + 1] = a0 ^ _MUL2[a1] ^ _MUL3[a2] ^ a3
            out[c + 2] = a0 ^ a1 ^ _MUL2[a2] ^ _MUL3[a3]
            out[c + 3] = _MUL3[a0] ^ a1 ^ a2 ^ _MUL2[a3]
        rk = round_keys[rnd]
        s = [out[i] ^ rk[i] for i in range(16)]

    s = [_SBOX[b] for b in s]
    s = [
        s[0], s[5], s[10], s[15],
        s[4], s[9], s[14], s[3],
        s[8], s[13], s[2], s[7],
        s[12], s[1], s[6], s[11],
    ]
    rk14 = round_keys[14]
    return bytes(s[i] ^ rk14[i] for i in range(16))


def _aes256_decrypt_block(block: bytes, round_keys: list[bytes]) -> bytes:
    """Decrypt a single 16-byte block with AES-256."""
    s = [block[i] ^ round_keys[14][i] for i in range(16)]
    for rnd in range(13, 0, -1):
        # InvShiftRows
        s = [
            s[0], s[13], s[10], s[7],
            s[4], s[1], s[14], s[11],
            s[8], s[5], s[2], s[15],
            s[12], s[9], s[6], s[3],
        ]
        # InvSubBytes + AddRoundKey
        rk = round_keys[rnd]
        s = [_INV_SBOX[s[i]] ^ rk[i] for i in range(16)]
        # InvMixColumns
        out = [0] * 16
        for c in range(0, 16, 4):
            a0, a1, a2, a3 = s[c], s[c + 1], s[c + 2], s[c + 3]
            out[c] = _MUL14[a0] ^ _MUL11[a1] ^ _MUL13[a2] ^ _MUL9[a3]
            out[c + 1] = _MUL9[a0] ^ _MUL14[a1] ^ _MUL11[a2] ^ _MUL13[a3]
            out[c + 2] = _MUL13[a0] ^ _MUL9[a1] ^ _MUL14[a2] ^ _MUL11[a3]
            out[c + 3] = _MUL11[a0] ^ _MUL13[a1] ^ _MUL9[a2] ^ _MUL14[a3]
        s = out

    s = [
        s[0], s[13], s[10], s[7],
        s[4], s[1], s[14], s[11],
        s[8], s[5], s[2], s[15],
        s[12], s[9], s[6], s[3],
    ]
    rk0 = round_keys[0]
    return bytes(_INV_SBOX[s[i]] ^ rk0[i] for i in range(16))


def pkcs7_unpad(data: bytes, block_size: int = 16) -> bytes:
    """Validate and remove PKCS#7 padding."""
    if not data or len(data) % block_size != 0:
        raise ValueError("Longitud inválida de bloque cifrado.")
    pad_len = data[-1]
    if pad_len < 1 or pad_len > block_size:
        raise ValueError("Padding PKCS#7 inválido.")
    if data[-pad_len:] != bytes([pad_len]) * pad_len:
        raise ValueError("Padding PKCS#7 corrupto.")
    return data[:-pad_len]


def aes256_cbc_decrypt(ciphertext: bytes, key: bytes, iv: bytes) -> bytes:
    """Decrypt AES-256-CBC using cryptography if installed, else pure Python."""
    if len(key) != 32 or len(iv) != 16:
        raise ValueError("Clave o IV inválidos para AES-256-CBC.")
    if not ciphertext or len(ciphertext) % 16 != 0:
        raise ValueError("El texto cifrado no es múltiplo de 16 bytes.")

    if _HAS_CRYPTOGRAPHY:
        cipher = _CryptoCipher(
            _crypto_algorithms.AES(key), _crypto_modes.CBC(iv)
        )
        decryptor = cipher.decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = _crypto_padding.PKCS7(128).unpadder()
        return unpadder.update(padded) + unpadder.finalize()

    round_keys = _expand_key_256(key)
    out = bytearray()
    prev = iv
    for offset in range(0, len(ciphertext), 16):
        block = ciphertext[offset : offset + 16]
        dec = _aes256_decrypt_block(block, round_keys)
        out.extend(dec[j] ^ prev[j] for j in range(16))
        prev = block
    return pkcs7_unpad(bytes(out), 16)


def aes256_cbc_encrypt(plaintext: bytes, key: bytes, iv: bytes) -> bytes:
    """Encrypt AES-256-CBC with PKCS#7 padding (useful for tests)."""
    pad_len = 16 - (len(plaintext) % 16)
    padded = plaintext + bytes([pad_len]) * pad_len
    round_keys = _expand_key_256(key)
    out = bytearray()
    prev = iv
    for offset in range(0, len(padded), 16):
        xored = bytes(padded[offset + j] ^ prev[j] for j in range(16))
        enc = _aes256_encrypt_block(xored, round_keys)
        out.extend(enc)
        prev = enc
    return bytes(out)


def evp_bytes_to_key(password: bytes, salt: bytes, digest_name: str) -> tuple[bytes, bytes]:
    """OpenSSL EVP_BytesToKey derivation for 32-byte key + 16-byte IV."""
    derived = b""
    prev = b""
    while len(derived) < 48:
        h = hashlib.new(digest_name)
        h.update(prev + password + salt)
        prev = h.digest()
        derived += prev
    return derived[:32], derived[32:48]


# --- paste.sh fetching & decryption ---

@dataclass(frozen=True)
class HttpResponseData:
    """Lightweight HTTP response container."""

    status: int
    headers: dict[str, str]
    body: str


@dataclass(frozen=True)
class PasteResult:
    """Result from fetching and optionally decrypting a paste.sh / raw URL."""

    raw_fetch_url: str
    content: str
    encrypted: bool
    method: str


def _fetch_http(url: str, timeout: float = 20.0) -> HttpResponseData:
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw_bytes = resp.read()
        charset = resp.headers.get_content_charset() or "utf-8"
        try:
            body = raw_bytes.decode(charset, errors="replace")
        except LookupError:
            body = raw_bytes.decode("utf-8", errors="replace")
        headers = {k.lower(): v for k, v in resp.headers.items()}
        return HttpResponseData(status=resp.status, headers=headers, body=body)


def parse_paste_sh_url(url: str) -> tuple[str, str, str]:
    """
    Parse a paste.sh URL into (paste_id, raw_txt_url, client_key).

    Examples:
        https://paste.sh/3eUAoqLI#2Y2h9dN7AGDYSXeKlaTpV0Y3
        -> ("3eUAoqLI", "https://paste.sh/3eUAoqLI.txt", "2Y2h9dN7AGDYSXeKlaTpV0Y3")
    """
    parsed = urllib.parse.urlparse(url.strip())
    path = parsed.path.strip("/")
    if path.endswith(".txt"):
        paste_id = path[:-4]
    else:
        paste_id = path
    paste_id = paste_id.split("/")[0]
    if not paste_id:
        raise ValueError("La URL de paste.sh no contiene un identificador de paste válido.")

    raw_txt_url = f"{parsed.scheme or 'https'}://{parsed.netloc}/{paste_id}.txt"
    client_key = parsed.fragment or ""
    return paste_id, raw_txt_url, client_key


def _looks_like_text(data: bytes) -> Optional[str]:
    """Return decoded UTF-8 string if bytes appear to be valid human-readable text."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if not text:
        return ""
    sample = text[:2048]
    printable = sum(1 for ch in sample if ch.isprintable() or ch in "\r\n\t")
    if sample and (printable / len(sample)) < 0.90:
        return None
    return text


def _extract_server_key_and_payload(
    resp: HttpResponseData,
) -> tuple[str, str]:
    """Extract X-Server-Key (from header or line 1) and Base64 ciphertext."""
    server_key = resp.headers.get("x-server-key", "").strip()
    lines = resp.body.strip().splitlines()
    if not lines:
        return server_key, ""

    first = lines[0].strip()
    # Some exports or proxies include serverkey on line 1 before U2FsdGVkX1...
    if len(lines) > 1 and not first.startswith("U2FsdGVkX1"):
        second = lines[1].strip()
        if second.startswith("U2FsdGVkX1"):
            if first.lower().startswith("x-server-key:"):
                server_key = first.split(":", 1)[1].strip()
            elif not server_key:
                server_key = first
            return server_key, "".join(line.strip() for line in lines[1:])

    return server_key, "".join(line.strip() for line in lines)


def decrypt_openssl_salted_payload(
    b64_payload: str,
    paste_id: str,
    server_key: str,
    client_key: str,
) -> tuple[str, str]:
    """
    Decrypt an OpenSSL Salted__ Base64 payload using paste.sh key combinations.

    Returns (plaintext, method_description).
    """
    raw = base64.b64decode(b64_payload.strip())
    if not raw.startswith(b"Salted__") or len(raw) < 32:
        raise ValueError("El contenido descargado no tiene el formato cifrado OpenSSL esperado.")

    salt = raw[8:16]
    ciphertext = raw[16:]

    passphrases: list[tuple[str, str]] = []
    if paste_id and client_key:
        passphrases.append(
            ("paste.sh-full", f"{paste_id}{server_key}{client_key}https://paste.sh")
        )
        if server_key:
            passphrases.append(
                ("paste.sh-no-serverkey", f"{paste_id}{client_key}https://paste.sh")
            )
    if server_key and client_key:
        passphrases.append(("server+client", f"{server_key}{client_key}"))
    if client_key:
        passphrases.append(("client-only", client_key))

    kdf_strategies: list[tuple[str, Callable[[bytes, bytes], tuple[bytes, bytes]]]] = [
        (
            "pbkdf2-sha512-iter1",
            lambda pw, s: (
                lambda d: (d[:32], d[32:48])
            )(hashlib.pbkdf2_hmac("sha512", pw, s, 1, 48)),
        ),
        (
            "pbkdf2-sha512-iter10000",
            lambda pw, s: (
                lambda d: (d[:32], d[32:48])
            )(hashlib.pbkdf2_hmac("sha512", pw, s, 10000, 48)),
        ),
        ("evp-sha512", lambda pw, s: evp_bytes_to_key(pw, s, "sha512")),
        ("evp-md5", lambda pw, s: evp_bytes_to_key(pw, s, "md5")),
    ]

    for pw_label, passphrase in passphrases:
        pw_bytes = passphrase.encode("utf-8")
        for kdf_label, derive in kdf_strategies:
            key, iv = derive(pw_bytes, salt)
            try:
                decrypted = aes256_cbc_decrypt(ciphertext, key, iv)
            except ValueError:
                continue
            text = _looks_like_text(decrypted)
            if text is not None:
                return _strip_paste_sh_v3_headers(text), f"{pw_label}/{kdf_label}"

    raise ValueError(
        "No se pudo descifrar el contenido de paste.sh. "
        "Verifica que la URL incluya la clave correcta después de '#' "
        "y que el paste no haya caducado."
    )


def _strip_paste_sh_v3_headers(text: str) -> str:
    """Strip paste.sh v3 Subject/Content-Type header block so output matches View Raw."""
    sep = text.find("\n\n")
    if sep == -1 or sep > 512:
        return text
    header_block = text[:sep]
    if re.search(r"^(?:Subject|Content-Type):\s*", header_block, re.IGNORECASE | re.MULTILINE):
        return text[sep + 2 :]
    return text


def _try_fetch_server_key_from_html(
    paste_url: str,
    fetcher: Callable[[str], HttpResponseData],
) -> str:
    """Fallback: inspect the HTML paste page headers/form input if .txt omitted X-Server-Key."""
    base_url = paste_url.split("#", 1)[0]
    if base_url.endswith(".txt"):
        base_url = base_url[:-4]
    try:
        html_resp = fetcher(base_url)
    except Exception:
        return ""
    header_key = html_resp.headers.get("x-server-key", "").strip()
    if header_key:
        return header_key

    # Match <input type="hidden" name="serverkey"value="..."> (may have no space before value).
    input_match = re.search(
        r"""<input[^>]*\bname=["']serverkey["'][^>]*\bvalue=["']([^"']*)["']""",
        html_resp.body,
        re.IGNORECASE,
    )
    if input_match:
        return input_match.group(1).strip()
    return ""


def fetch_and_resolve_paste(
    target_url: str,
    fetcher: Callable[[str], HttpResponseData] = _fetch_http,
) -> PasteResult:
    """Download a paste.sh (or plain text) URL and return its decrypted M3U text."""
    if not is_paste_sh_url(target_url):
        resp = fetcher(target_url)
        return PasteResult(
            raw_fetch_url=target_url,
            content=resp.body,
            encrypted=False,
            method="direct-http",
        )

    paste_id, raw_txt_url, client_key = parse_paste_sh_url(target_url)
    resp = fetcher(raw_txt_url)
    content_type = resp.headers.get("content-type", "").lower()
    server_key, payload = _extract_server_key_and_payload(resp)

    is_salted = payload.startswith("U2FsdGVkX1")
    is_vnd_encrypted = "vnd.paste.sh" in content_type

    if not is_salted and not is_vnd_encrypted and not client_key:
        return PasteResult(
            raw_fetch_url=raw_txt_url,
            content=resp.body,
            encrypted=False,
            method="paste.sh-plain",
        )

    if is_salted or is_vnd_encrypted:
        if not client_key:
            raise ValueError(
                "El paste de paste.sh está cifrado, pero la URL no incluye la clave tras '#'."
            )
        if not server_key:
            server_key = _try_fetch_server_key_from_html(target_url, fetcher)

        plaintext, method = decrypt_openssl_salted_payload(
            payload,
            paste_id=paste_id,
            server_key=server_key,
            client_key=client_key,
        )
        return PasteResult(
            raw_fetch_url=raw_txt_url,
            content=plaintext,
            encrypted=True,
            method=f"paste.sh-decrypted ({method})",
        )

    return PasteResult(
        raw_fetch_url=raw_txt_url,
        content=resp.body,
        encrypted=False,
        method="paste.sh-plain",
    )
