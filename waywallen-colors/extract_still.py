#!/usr/bin/env python3
"""Resolve the active Waywallen wallpaper via `waywallen-switch --json` (native
or Flatpak) and produce a lightweight cached JPEG still for Noctalia palette
generation using only the Python standard library + ffmpeg.

All wallpaper types are normalized through ffmpeg to a <=640px cached JPEG so
Noctalia never struggles with exotic formats (AVIF/JXL/HEIC/TIFF/animated WebP/
GIF), multi-megapixel 6K/8K images, or Flatpak document-portal paths:

  - image: cropped to Waywallen's visible display viewport (when configured
    with preserve_aspect_crop) and scaled to a cached JPEG
  - video: single frame extracted at --seek, viewport-cropped, and scaled
  - scene / web / gltf: preview image or animated preview frame 0 scaled to JPEG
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

CACHE_SCHEMA_VERSION = "v2"


def emit(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


def load_toml(path: Path) -> dict:
    try:
        with path.open("rb") as f:
            data = tomllib.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _has_last_wallpaper(path: Path) -> bool:
    cfg = load_toml(path)
    if (cfg.get("global") or {}).get("last_wallpaper"):
        return True
    return any(
        isinstance(v, dict) and v.get("last_wallpaper")
        for v in (cfg.get("display") or {}).values()
    )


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


def read_target_wallpaper_id(
    cfg: dict, config_path: Path, flatpak_id: str, output_name: str
) -> tuple[str | None, str, str]:
    """Return (wallpaper_id, display_label, display_settings_key)."""
    if output_name:
        display_cfg = cfg.get("display") or {}
        try:
            displays = run_switch_json(config_path, flatpak_id, ["display", "list"]).get("displays") or []
        except Exception:
            displays = []
        for d in displays:
            if d.get("name") == output_name or d.get("alias") == output_name:
                skey = str(d.get("settings_key") or "")
                entry = display_cfg.get(skey)
                if isinstance(entry, dict) and entry.get("last_wallpaper"):
                    return str(entry["last_wallpaper"]), str(d.get("name") or output_name), skey

    global_id = (cfg.get("global") or {}).get("last_wallpaper")
    if global_id:
        return str(global_id), output_name or "global", ""
    return None, "", ""


def parse_aspect_ratio(raw: str) -> float:
    text = raw.strip()
    if not text:
        return 0.0
    try:
        if ":" in text:
            w_s, h_s = text.split(":", 1)
            w, h = float(w_s), float(h_s)
            if w > 0 and h > 0:
                return w / h
            return 0.0
        if "x" in text.lower():
            w_s, h_s = text.lower().split("x", 1)
            w, h = float(w_s), float(h_s)
            if w > 0 and h > 0:
                return w / h
            return 0.0
        val = float(text)
        return val if val > 0 else 0.0
    except ValueError:
        return 0.0


def _clamp01(v: float) -> float:
    return max(0.0, min(1.0, v))


def resolve_layout(cfg: dict, display_key: str) -> dict:
    global_layout = (cfg.get("global") or {}).get("layout")
    layout: dict = dict(global_layout) if isinstance(global_layout, dict) else {}
    if display_key:
        display_entry = (cfg.get("display") or {}).get(display_key)
        if isinstance(display_entry, dict) and isinstance(display_entry.get("layout"), dict):
            layout.update(display_entry["layout"])
    return layout


def build_crop_filter(layout: dict, aspect_ratio: float) -> tuple[str, str]:
    """Build an ffmpeg crop filter matching Waywallen's preserve_aspect_crop layout."""
    if aspect_ratio <= 0.0:
        return "", "nocrop"
    fillmode = str(layout.get("fillmode") or "").strip().lower()
    if fillmode != "preserve_aspect_crop":
        return "", "nocrop"

    ar = aspect_ratio
    rotation = str(layout.get("rotation") or "normal").strip().lower()
    if rotation in {"90", "270", "cw90", "ccw90", "rotate90", "rotate270", "left", "right"}:
        ar = 1.0 / ar

    align = str(layout.get("align") or "center").strip().lower().replace("-", "_")
    loc = layout.get("location") if isinstance(layout.get("location"), dict) else {}
    try:
        loc_x = _clamp01(float(loc.get("x", 50.0)) / 100.0)
    except (TypeError, ValueError):
        loc_x = 0.5
    try:
        loc_y = _clamp01(float(loc.get("y", 50.0)) / 100.0)
    except (TypeError, ValueError):
        loc_y = 0.5

    align_map = {
        "center": (0.5, 0.5),
        "left": (0.0, 0.5),
        "right": (1.0, 0.5),
        "top": (0.5, 0.0),
        "bottom": (0.5, 1.0),
        "top_left": (0.0, 0.0),
        "top_right": (1.0, 0.0),
        "bottom_left": (0.0, 1.0),
        "bottom_right": (1.0, 1.0),
    }
    fx, fy = align_map.get(align, (loc_x, loc_y))

    crop_expr = (
        f"crop=w='if(gt(iw/ih,{ar:.6f}),ih*{ar:.6f},iw)'"
        f":h='if(gt(iw/ih,{ar:.6f}),ih,iw/{ar:.6f})'"
        f":x='(iw-ow)*{fx:.4f}'"
        f":y='(ih-oh)*{fy:.4f}'"
    )
    crop_key = f"crop:{ar:.4f}:{fx:.3f}:{fy:.3f}"
    return crop_expr, crop_key


def _build_vf(crop_filter: str, max_width: int) -> str:
    scale = f"scale='max(2,trunc(min({max_width},iw)/2)*2)':-2"
    parts = [p for p in (crop_filter, scale, "format=yuvj420p") if p]
    return ",".join(parts)


def extract_frame_ffmpeg(
    source: Path,
    dest: Path,
    seek: float,
    crop_filter: str = "",
    max_width: int = 640,
    flatpak_sandbox_id: str | None = None,
) -> bool:
    fd, tmp_name = tempfile.mkstemp(prefix=".ww-tmp-", suffix=".jpg", dir=str(dest.parent))
    os.close(fd)
    tmp_path = Path(tmp_name)
    vf = _build_vf(crop_filter, max_width)

    def run_once(use_seek: float) -> bool:
        if flatpak_sandbox_id:
            cat_cmd = ["flatpak", "run", "--command=cat", flatpak_sandbox_id, str(source)]
            ff_cmd = [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-vf",
                vf,
                "-q:v",
                "4",
                tmp_name,
            ]
            cat_proc = subprocess.Popen(cat_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            try:
                ff_proc = subprocess.run(
                    ff_cmd,
                    stdin=cat_proc.stdout,
                    capture_output=True,
                    timeout=20,
                    check=False,
                )
            finally:
                if cat_proc.stdout:
                    cat_proc.stdout.close()
                try:
                    cat_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    cat_proc.kill()
            return ff_proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0

        cmd = ["ffmpeg", "-y", "-loglevel", "error"]
        if use_seek > 0.0:
            cmd.extend(["-ss", f"{use_seek:.3f}"])
        cmd.extend(["-i", str(source), "-frames:v", "1", "-vf", vf, "-q:v", "4", tmp_name])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        return proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0

    ok = run_once(max(0.0, seek))
    if not ok and seek > 0.0 and not flatpak_sandbox_id:
        ok = run_once(0.0)
    if not ok:
        tmp_path.unlink(missing_ok=True)
        return False
    os.replace(tmp_name, dest)
    return True


def compute_luma_ffmpeg(image_path: Path) -> float | None:
    """Compute average Rec.709 perceived luminance in [0.0, 1.0]."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(image_path),
        "-frames:v",
        "1",
        "-vf",
        "scale=32:32",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=10, check=False)
    except Exception:
        return None
    raw = proc.stdout
    if proc.returncode != 0 or not raw or len(raw) < 3:
        return None
    n_pixels = len(raw) // 3
    total = 0.0
    for i in range(0, n_pixels * 3, 3):
        total += 0.2126 * raw[i] + 0.7152 * raw[i + 1] + 0.0722 * raw[i + 2]
    return round(total / (n_pixels * 255.0), 4)


def cleanup_cache(cache_dir: Path, keep: Path) -> None:
    keep_resolved = keep.resolve()
    for p in cache_dir.glob("still-*.jpg"):
        try:
            if p.resolve() != keep_resolved:
                p.unlink(missing_ok=True)
        except OSError:
            pass


def choose_media_source(
    wtype: str,
    resource: Path | None,
    preview: Path | None,
    seek: float,
    flatpak_fallback_id: str | None,
) -> tuple[Path, float, str, bool, str | None] | None:
    """Pick (source_path, seek_seconds, label, allow_viewport_crop, flatpak_sandbox_id)."""
    if wtype == "image":
        ordered = [
            (resource, 0.0, "image", True),
            (preview, 0.0, "preview", False),
        ]
    elif wtype == "video":
        ordered = [
            (resource, seek, "video-frame", True),
            (preview, 0.0, "preview", False),
        ]
    else:
        ordered = [
            (preview, 0.0, "preview", False),
            (resource, seek, "resource-frame", False),
        ]

    # Prefer directly readable host files first.
    for candidate, c_seek, label, allow_crop in ordered:
        if candidate and candidate.is_file():
            return candidate, c_seek, label, allow_crop, None

    # Fallback: file may live inside the Flatpak sandbox mount namespace.
    if flatpak_fallback_id:
        for candidate, c_seek, label, allow_crop in ordered:
            if candidate and str(candidate).startswith("/"):
                return candidate, 0.0, f"{label}-sandbox", allow_crop, flatpak_fallback_id

    return None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="")
    parser.add_argument("--flatpak-id", default="org.waywallen.waywallen")
    parser.add_argument("--output", default="")
    parser.add_argument("--wallpaper-id", default="")
    parser.add_argument("--cache-dir", required=True)
    parser.add_argument("--seek", type=float, default=1.0)
    parser.add_argument("--aspect", default="")
    parser.add_argument("--compute-luma", action="store_true")
    args = parser.parse_args()

    config_path = detect_config_path(args.config, args.flatpak_id)
    cache_dir = Path(args.cache_dir).expanduser()
    cache_dir.mkdir(parents=True, exist_ok=True)
    cfg = load_toml(config_path) if config_path.is_file() else {}

    wid = args.wallpaper_id.strip()
    display_label = args.output or "global"
    display_key = ""
    if not wid:
        if not config_path.exists():
            emit({"ok": False, "error": f"config not found: {config_path}"})
            return 1
        try:
            wid, display_label, display_key = read_target_wallpaper_id(
                cfg, config_path, args.flatpak_id, args.output
            )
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
    try:
        orig_width = int(wp.get("width") or 0)
    except (TypeError, ValueError):
        orig_width = 0
    try:
        orig_height = int(wp.get("height") or 0)
    except (TypeError, ValueError):
        orig_height = 0

    resource_str = str(wp.get("resource") or "")
    preview_str = str(wp.get("preview") or "")
    resource = Path(resource_str) if resource_str else None
    preview = Path(preview_str) if preview_str else None

    flatpak_fallback = args.flatpak_id if (shutil.which("flatpak") and args.flatpak_id) else None
    picked = choose_media_source(wtype, resource, preview, args.seek, flatpak_fallback)
    if picked is None:
        emit({
            "ok": False,
            "id": wid,
            "display": display_label,
            "name": name,
            "type": wtype,
            "width": orig_width,
            "height": orig_height,
            "error": "no usable media or preview",
        })
        return 1

    src, seek, label, allow_crop, sandbox_id = picked
    aspect_ratio = parse_aspect_ratio(args.aspect)
    crop_filter, crop_key = ("", "nocrop")
    if allow_crop and aspect_ratio > 0.0:
        layout = resolve_layout(cfg, display_key)
        crop_filter, crop_key = build_crop_filter(layout, aspect_ratio)

    if sandbox_id:
        stamp = f"sandbox:{wp.get('size') or 0}"
    else:
        try:
            st = src.stat()
            stamp = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            stamp = "0"

    digest = hashlib.sha256(
        f"{CACHE_SCHEMA_VERSION}|{wid}|{wtype}|{src}|{seek:.2f}|{crop_key}|{stamp}".encode()
    ).hexdigest()[:12]
    dest = cache_dir / f"still-{wid}-{digest}.jpg"

    cached = dest.is_file() and dest.stat().st_size > 0
    if not cached:
        if not extract_frame_ffmpeg(
            src,
            dest,
            seek,
            crop_filter=crop_filter,
            flatpak_sandbox_id=sandbox_id,
        ):
            emit({
                "ok": False,
                "id": wid,
                "display": display_label,
                "name": name,
                "type": wtype,
                "width": orig_width,
                "height": orig_height,
                "error": f"ffmpeg failed on {src.name}",
            })
            return 1

    cleanup_cache(cache_dir, dest)

    payload: dict = {
        "ok": True,
        "id": wid,
        "display": display_label,
        "name": name,
        "type": wtype,
        "source": "cache" if cached else label,
        "still": str(dest),
        "width": orig_width,
        "height": orig_height,
        "cached": cached,
    }
    if args.compute_luma:
        luma = compute_luma_ffmpeg(dest)
        if luma is not None:
            payload["luma"] = luma

    emit(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
