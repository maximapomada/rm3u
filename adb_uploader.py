"""Upload M3U playlists to an Android device via ADB, replacing the target file."""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

DEFAULT_ADB_PATH = r"C:\Users\user\.gemini\antigravity\scratch\platform-tools\adb.exe"
DEFAULT_DEVICE_TARGET = "192.168.0.19:5555"
DEFAULT_REMOTE_PATH = "/sdcard/Download/mvs_.m3u"

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class AdbUploadResult:
    """Result of connecting to ADB and pushing the M3U file."""

    device: str
    remote_path: str
    connect_output: str
    push_output: str


CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


def _default_runner(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        creationflags=_CREATE_NO_WINDOW,
    )


def _combined_output(proc: subprocess.CompletedProcess[str]) -> str:
    parts = [p.strip() for p in (proc.stdout, proc.stderr) if p and p.strip()]
    return "\n".join(parts)


def upload_m3u_content_via_adb(
    m3u_content: str,
    adb_path: str = DEFAULT_ADB_PATH,
    device: str = DEFAULT_DEVICE_TARGET,
    remote_path: str = DEFAULT_REMOTE_PATH,
    runner: CommandRunner = _default_runner,
) -> AdbUploadResult:
    """
    Write M3U content to a temporary file and push it to the device via ADB.

    Connects to `device` if it is a TCP/IP target, removes any existing file at
    `remote_path`, and pushes the new file so `mvs_.m3u` replaces the previous list.
    """
    if not m3u_content.strip():
        raise ValueError("El contenido M3U está vacío; no hay nada que subir.")

    adb_exe = Path(adb_path.strip())
    if not adb_exe.is_file():
        raise FileNotFoundError(f"No se encontró adb.exe en: {adb_exe}")

    target_device = device.strip()
    if not target_device:
        raise ValueError("Debes indicar el dispositivo ADB (por ejemplo 192.168.0.19:5555).")

    dest_path = remote_path.strip()
    if not dest_path.startswith("/"):
        raise ValueError("La ruta remota en Android debe empezar por '/' (ej. /sdcard/Download/mvs_.m3u).")

    connect_output = ""
    if ":" in target_device:
        conn_proc = runner([str(adb_exe), "connect", target_device])
        connect_output = _combined_output(conn_proc)
        lowered = connect_output.lower()
        if conn_proc.returncode != 0 or any(
            err in lowered for err in ("unable to connect", "cannot connect", "failed to connect", "error:")
        ):
            raise RuntimeError(
                f"No se pudo conectar por ADB a {target_device}.\n{connect_output}"
            )

    remote_filename = Path(dest_path).name or "mvs_.m3u"
    cleaned_content = m3u_content.lstrip("\ufeff").replace("\r\n", "\n")
    with tempfile.TemporaryDirectory(prefix="paste_m3u_") as tmp_dir:
        local_file = Path(tmp_dir) / remote_filename
        local_file.write_text(cleaned_content, encoding="utf-8", newline="\n")

        # Remove previous file cleanly so the new list always replaces it.
        runner([str(adb_exe), "-s", target_device, "shell", "rm", "-f", dest_path])

        push_proc = runner(
            [str(adb_exe), "-s", target_device, "push", str(local_file), dest_path]
        )
        push_output = _combined_output(push_proc)
        if push_proc.returncode != 0:
            raise RuntimeError(
                f"Error al subir {remote_filename} por ADB a {dest_path}.\n{push_output}"
            )

    return AdbUploadResult(
        device=target_device,
        remote_path=dest_path,
        connect_output=connect_output,
        push_output=push_output,
    )
