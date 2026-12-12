"""English edition without ADB upload: Paste -> Process & view lists -> Check list -> Generate M3U."""

from __future__ import annotations

from app import run_gui


def main() -> None:
    run_gui(enable_adb=False, lang="en")


if __name__ == "__main__":
    main()
