# Waywallen Colors

Event-driven color palette sync from [Waywallen](https://github.com/waywallen/waywallen) (native or Flatpak) to [Noctalia](https://github.com/noctalia-dev/noctalia) using `ffmpeg` and `waywallen-switch`.

It watches Waywallen's `config.toml` via `inotifywait` with zero polling wakeups, resolves the active wallpaper via `waywallen-switch --json`, normalizes every wallpaper type (`image`, `video`, `scene`, `web`, `gltf`) through `ffmpeg` into a lightweight cached JPEG (automatically cropped to the visible display viewport when Waywallen uses `preserve_aspect_crop`), and passes it to `noctalia.setWallpaper()` so Noctalia's palette generator and templates follow your wallpaper automatically — even when `[wallpaper] enabled = false`.

## Plugin

| Field | Value |
| --- | --- |
| ID | `symmfz/waywallen-colors` |
| Entries | Bar widget: `widget`; service: `service` |

## Requirements

- Noctalia v5 (`plugin_api = 24` or newer).
- `python3` (3.11+ standard library, including `tomllib`).
- `ffmpeg` for extracting a still frame from video wallpapers and animated previews (such as `preview.gif`).
- Either native `waywallen-switch` on `PATH` or `flatpak` with `org.waywallen.waywallen` installed.
- `inotifywait` (from `inotify-tools`, strongly recommended for zero-polling event watching; falls back to a 10 s poll if absent).
- Set `[theme] source = "wallpaper"` in Noctalia so the palette updates when `setWallpaper()` is called.

## Usage

Enable **Waywallen Colors** in **Settings → Plugins**. The background `service` starts immediately — no bar widget is required.

To add the optional status widget in **Settings → Bar**, or via config:

```toml
[widget.waywallen-colors]
type = "symmfz/waywallen-colors:widget"
```

Widget interactions:

- **Left click**: Pause or resume color syncing.
- **Right click**: Force an immediate re-sync.
- **Middle click**: Open the plugin's settings page.

Native vs Flatpak auto-detection:

- Leave `config_path` empty to auto-detect between `$XDG_CONFIG_HOME/waywallen/config.toml` (native) and `~/.var/app/<flatpak_id>/config/waywallen/config.toml` (Flatpak), preferring any config that contains `last_wallpaper` and then the newest modification time.
- When the resolved `config_path` sits under `/.var/app/`, `flatpak run --command=waywallen-switch <flatpak_id>` is tried first; otherwise native `waywallen-switch` is tried first, with automatic fallback between the two.

## Settings

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `config_path` | `string` | `""` | Override Waywallen's `config.toml` path. Leave empty to auto-detect native or Flatpak. |
| `flatpak_id` | `string` | `"org.waywallen.waywallen"` | Flatpak application ID used when invoking `waywallen-switch` via Flatpak. |
| `output_name` | `string` | `""` | Display connector name (e.g. `eDP-1`) to follow on multi-monitor setups. Leave empty to read `[global] last_wallpaper` (saves one `waywallen-switch` call). |
| `video_seek_seconds` | `double` | `1.0` | Timestamp in seconds used when extracting a frame from video wallpapers. |
| `auto_theme_mode` | `bool` | `false` | Automatically switch Noctalia between dark and light theme modes based on the active wallpaper's perceived luminance. |
| `notify_on_sync` | `bool` | `false` | Show a desktop notification whenever a new wallpaper palette is synced. |
| `yield_wallpaper` | `bool` | `false` | Hide Noctalia's own wallpaper surface while Waywallen runs. Leave off if `[wallpaper] enabled = false`. |
| `restore_on_disable` | `bool` | `false` | Restore the Noctalia wallpaper path captured before syncing when paused or disabled. |

Widget setting:

| Setting | Type | Default | Description |
| --- | --- | --- | --- |
| `glyph` | `glyph` | `"palette"` | Icon glyph shown in the bar widget. |

## IPC

```sh
noctalia msg plugin symmfz/waywallen-colors:service all sync
noctalia msg plugin symmfz/waywallen-colors:service all refresh
noctalia msg plugin symmfz/waywallen-colors:service all suspend
noctalia msg plugin symmfz/waywallen-colors:service all resume
noctalia msg plugin symmfz/waywallen-colors:service all toggle
noctalia msg plugin symmfz/waywallen-colors:service all status
```

## Notes

- Calls `noctalia.setWallpaper(path)`, which updates Noctalia's persisted wallpaper path so palette generation and templates follow Waywallen. If you want a separate lock screen wallpaper, configure it separately in Noctalia.
- All wallpaper types (including static images in formats like AVIF/JXL/HEIC/TIFF/animated WebP/GIF, multi-megapixel ultrawide images, and Flatpak document-portal or sandbox paths) are normalized via `ffmpeg` to a <=640 px cached JPEG, keeping Noctalia palette extraction fast and reliable.
- When Waywallen's `[global.layout]` uses `fillmode = "preserve_aspect_crop"`, `image` and `video` stills are automatically cropped to match the target display's visible region before palette extraction.
- Reads `config.toml` wallpaper IDs and layout fields directly in Luau before invoking Python so unrelated writes (such as volume or pause rule updates) do not spawn subprocesses, while queuing any rapid wallpaper switches that arrive mid-sync.
- Passes arguments via argv arrays (no shell interpolation in `extract_still.py` or `noctalia.runAsync`), so paths containing spaces and Flatpak document portal paths (`/run/user/<uid>/doc/...`) work safely.
- Only one cached JPEG is kept inside the plugin's data directory; older stills are removed automatically after each update.
- No network access.
