#!/usr/bin/env python3
"""Resolve the active Waywallen wallpaper via `waywallen-switch --json` (native
or Flatpak) and produce a still image for Noctalia palette generation using
only the Python standard library + ffmpeg.

  - image: returned directly
  - video: single frame extracted via ffmpeg (handles portal paths and spaces)
  - scene / web / gltf: preview image (GIF/animated converted to frame 0 via ffmpeg)
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".avif", ".jxl", ".tif", ".tiff"}


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


def _has_last_wallpaper(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            cfg = tomllib.load(f)
        if (cfg.get("global") or {}).get("last_wallpaper"):
            return True
        return any(
            isinstance(v, dict) and v.get("last_wallpaper")
            for v in (cfg.get("display") or {}).values()
        )
    except Exception:
        return False


def detect_config_path(explicit: str, flatpak_id: str) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    candidates = [
        xdg_config / "waywallen" / "config.toml",
        Path.home() / ".var" / "app" / flatpak_id / "config" / "waywallen" / "config.toml",
    ]
    existing = [p for p in candidates if p.is_file()]
    if not existing:
        return candidates[0]
    with_wp = [p for p in existing if _has_last_wallpaper(p)]
    pool = with_wp or existing
    return max(pool, key=lambda p: p.stat().st_mtime_ns)


def switch_command_candidates(config_path: Path, flatpak_id: str) -> list[list[str]]:
    native = ["waywallen-switch"] if shutil.which("waywallen-switch") else None
    flatpak = ["flatpak", "run", "--command=waywallen-switch", flatpak_id] if shutil.which("flatpak") else None
    is_flatpak_cfg = "/.var/app/" in config_path.as_posix()
    order = [flatpak, native] if is_flatpak_cfg else [native, flatpak]
    return [cmd for cmd in order if cmd is not None]


def run_switch_json(config_path: Path, flatpak_id: str, args: list[str], timeout: int = 10) -> dict:
    candidates = switch_command_candidates(config_path, flatpak_id)
    if not candidates:
        raise RuntimeError("neither waywallen-switch nor flatpak found in PATH")
    errors: list[str] = []
    for base in candidates:
        cmd = [*base, "--json", *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        err = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()
        errors.append(f"{base[0]}: {err[:160]}")
    raise RuntimeError("waywallen-switch failed: " + " | ".join(errors))


def read_target_wallpaper_id(config_path: Path, flatpak_id: str, output_name: str) -> tuple[str | None, str]:
    with config_path.open("rb") as f:
        cfg = tomllib.load(f)

    if output_name:
        display_cfg = cfg.get("display") or {}
        try:
            displays = run_switch_json(config_path, flatpak_id, ["display", "list"]).get("displays") or []
        except Exception:
            displays = []
        for d in displays:
            if d.get("name") == output_name or d.get("alias") == output_name:
                entry = display_cfg.get(d.get("settings_key") or "")
                if isinstance(entry, dict) and entry.get("last_wallpaper"):
                    return str(entry["last_wallpaper"]), str(d.get("name") or output_name)

    global_id = (cfg.get("global") or {}).get("last_wallpaper")
    if global_id:
        return str(global_id), output_name or "global"
    return None, ""


def extract_frame_ffmpeg(source: Path, dest: Path, seek: float, max_width: int = 640) -> bool:
    fd, tmp_name = tempfile.mkstemp(prefix=".ww-tmp-", suffix=".jpg", dir=str(dest.parent))
    os.close(fd)
    vf = f"scale='min({max_width},iw)':-2"
    cmd = [
        "ffmpeg",
        "-y",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, seek):.3f}",
        "-i",
        str(source),
        "-frames:v",
        "1",
        "-vf",
        vf,
        "-q:v",
        "4",
        tmp_name,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0 or not Path(tmp_name).exists() or Path(tmp_name).stat().st_size == 0:
        if seek > 0.0:
            cmd[5] = "0"
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
    if proc.returncode != 0 or not Path(tmp_name).exists() or Path(tmp_name).stat().st_size == 0:
        Path(tmp_name).unlink(missing_ok=True)
        return False
    os.replace(tmp_name, dest)
    return True


def cleanup_cache(cache_dir: Path, keep: Path) -> None:
    keep_resolved = keep.resolve()
    for p in cache_dir.glob("still-*.jpg"):
        if p.resolve() != keep_resolved:
            p.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="")
    parser.add_argument("--flatpak-id", default="org.waywallen.waywallen")
    parser.add_argument("--output", default="")
    parser.add_argument("--wallpaper-id", default="")
    parser.add_argument("--cache-dir", required=True)
    parser.add_argument("--seek", type=float, default=1.0)
    args = parser.parse_args()

    config_path = detect_config_path(args.config, args.flatpak_id)
    cache_dir = Path(args.cache_dir).expanduser()
    cache_dir.mkdir(parents=True, exist_ok=True)

    wid = args.wallpaper_id.strip()
    display_label = args.output or "global"
    if not wid:
        if not config_path.exists():
            emit({"ok": False, "error": f"config not found: {config_path}"})
            return 1
        try:
            wid, display_label = read_target_wallpaper_id(config_path, args.flatpak_id, args.output)
        except Exception as exc:
            emit({"ok": False, "error": str(exc)})
            return 1
    if not wid:
        emit({"ok": False, "error": "no last_wallpaper found in config.toml"})
        return 1

    try:
        wp = run_switch_json(config_path, args.flatpak_id, ["wallpaper", "get", wid]).get("wallpaper") or {}
    except Exception as exc:
        emit({"ok": False, "error": str(exc), "id": wid})
        return 1

    wtype = str(wp.get("type") or "").lower()
    name = str(wp.get("name") or "")
    resource_str = str(wp.get("resource") or "")
    preview_str = str(wp.get("preview") or "")
    resource = Path(resource_str) if resource_str else None
    preview = Path(preview_str) if preview_str else None

    # Fast path: plain static image wallpaper
    if wtype == "image" and resource and resource.is_file() and resource.suffix.lower() in IMAGE_EXTS:
        emit({
            "ok": True,
            "id": wid,
            "display": display_label,
            "name": name,
            "type": wtype,
            "source": "image",
            "still": str(resource),
            "cached": True,
        })
        return 0

    # For scene/web/gltf, prefer a static preview image directly if available
    if preview and preview.is_file() and preview.suffix.lower() in IMAGE_EXTS:
        emit({
            "ok": True,
            "id": wid,
            "display": display_label,
            "name": name,
            "type": wtype,
            "source": "preview-image",
            "still": str(preview),
            "cached": True,
        })
        return 0

    # Choose ffmpeg input: video uses resource; everything else uses preview (e.g. preview.gif)
    if wtype == "video" and resource and resource.is_file():
        src, seek, label = resource, args.seek, "video-frame"
    elif preview and preview.is_file():
        src, seek, label = preview, 0.0, "preview"
    elif resource and resource.is_file():
        src, seek, label = resource, args.seek, "resource-frame"
    else:
        emit({"ok": False, "id": wid, "display": display_label, "name": name, "type": wtype, "error": "no usable media or preview"})
        return 1

    try:
        st = src.stat()
        stamp = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        stamp = "0"
    digest = hashlib.sha256(f"{wid}|{wtype}|{src}|{seek:.2f}|{stamp}".encode()).hexdigest()[:12]
    dest = cache_dir / f"still-{wid}-{digest}.jpg"

    if dest.is_file() and dest.stat().st_size > 0:
        emit({
            "ok": True,
            "id": wid,
            "display": display_label,
            "name": name,
            "type": wtype,
            "source": "cache",
            "still": str(dest),
            "cached": True,
        })
        return 0

    if not extract_frame_ffmpeg(src, dest, seek):
        emit({"ok": False, "id": wid, "display": display_label, "name": name, "type": wtype, "error": f"ffmpeg failed on {src.name}"})
        return 1

    cleanup_cache(cache_dir, dest)
    emit({
        "ok": True,
        "id": wid,
        "display": display_label,
        "name": name,
        "type": wtype,
        "source": label,
        "still": str(dest),
        "cached": False,
    })
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
