# Noctalia Plugins

Personal [Noctalia v5](https://github.com/noctalia-dev/noctalia) plugin source repository structured according to the official Noctalia plugin repository specification.

## Plugins

| Plugin | ID | Description |
| --- | --- | --- |
| [Waywallen Colors](waywallen-colors/) | `symmfz/waywallen-colors` | Event-driven color palette sync from Waywallen (native or Flatpak) to Noctalia using `ffmpeg` and `waywallen-switch`. |

## Installation

### From GUI (recommended)

Open **Settings → Plugins → Add source → Git**, paste this repository URL:

```text
https://github.com/SymmFz/noctalia-plugins
```

Then enable the desired plugin from the list.

### From CLI

```sh
noctalia msg plugins source add symmfz git https://github.com/SymmFz/noctalia-plugins
noctalia msg plugins enable symmfz/waywallen-colors
```

### Local development

```sh
noctalia msg plugins source add symmfz-dev path /path/to/noctalia-plugins
noctalia plugins lint /path/to/noctalia-plugins
```

## Repository layout

Each plugin lives in a top-level directory matching the name after `/` in its manifest `id`:

```text
.
├── .github/workflows/ci.yml   # Repository validation workflow
├── .gitignore
├── .luaurc                    # Luau LSP config matching official plugins
├── LICENSE
├── README.md
├── catalog.toml               # Plugin catalog index for git sources
└── waywallen-colors/
    ├── plugin.toml
    ├── service.luau
    ├── widget.luau
    ├── extract_still.py
    ├── README.md
    ├── thumbnail.webp         # 960x540 WebP card image
    └── translations/
        ├── en.json
        └── zh-Hans.json
```

## License

MIT — see [LICENSE](LICENSE).
