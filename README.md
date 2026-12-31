# vk_uploader

CLI tool to download YouTube videos and upload them to VK with delayed publishing.

## Requirements

- **Linux** (primary supported platform)
- **Python 3.11+**
- **yt-dlp** — standalone binary, required. [Nightly builds](https://github.com/yt-dlp/yt-dlp-nightly-builds/releases)
- **ffmpeg / ffprobe** — for video/audio processing. FFmpeg 6.1 has been tested; 7.x+ is recommended for 4K/AV1. [Static builds](https://github.com/BtbN/FFmpeg-Builds)
- **deno** (optional) — enables all YouTube formats via EJS challenge solver
- **VK App** with `video` scope ([create one](https://dev.vk.com/en/admin/create-app))
- **VK Community** (group) to upload videos to

### Check or install dependencies

After installing the Python app, run:

```bash
vk_uploader doctor
vk_uploader doctor fix
```

`doctor` shows the app and Python versions, the paths and versions of yt-dlp,
FFmpeg/ffprobe, Deno, and vot-cli, and an overall status. It does not install
anything, open the OAuth setup, or modify your config. Missing optional tools do
not fail the check: Deno helps YouTube extraction, and vot-cli is needed for
`ozvuchka=true` only.

`doctor fix` attempts to install missing tools and runs the checks again. It
installs yt-dlp (nightly) and vot-cli in `~/.local/bin`, and Deno in
`~/.deno/bin`, on Linux x86-64 and ARM64. It downloads official release assets,
requires a published SHA-256, and checks each binary before placing it in its
final location. FFmpeg and ffprobe are installed via APT on systems with
`apt-get` (such as Debian/Ubuntu); this can prompt for `sudo` or confirmation.
Other systems need their own package manager. Existing tools are not upgraded
or overwritten; a tool that is present but cannot run needs manual repair. The
command exits nonzero if a check or installation remains unresolved after `fix`.

### Manual dependency installation (alternative)

```bash
# yt-dlp (nightly standalone binary)
curl -L https://github.com/yt-dlp/yt-dlp-nightly-builds/releases/latest/download/yt-dlp_linux \
  -o ~/.local/bin/yt-dlp && chmod +x ~/.local/bin/yt-dlp

# ffmpeg 7.x (static build from BtbN, recommended for 4K AV1 support)
wget https://github.com/BtbN/FFmpeg-Builds/releases/latest/download/ffmpeg-master-latest-linux64-gpl.tar.xz
tar xf ffmpeg-master-latest-linux64-gpl.tar.xz -C ~
rm ffmpeg-master-latest-linux64-gpl.tar.xz
# vk_uploader auto-detects ~/ffmpeg-master-latest-linux64-gpl/bin/ffmpeg

# deno (optional, for better YouTube format availability)
curl -fsSL https://deno.land/install.sh | sh
# Ensure ~/.deno/bin is in your PATH
```

## Install

```bash
git clone git@github.com:NickASanOS/vk_video_uploader_py.git
cd vk_video_uploader_py
python3 -m venv .venv
.venv/bin/pip install .
```

After install, the `vk_uploader` command is available:

```bash
.venv/bin/vk_uploader --help
```

To make it available system-wide:

```bash
ln -s $(pwd)/.venv/bin/vk_uploader ~/.local/bin/vk_uploader
```

(Ensure `~/.local/bin` is in your `PATH`.)

## Quick start

If this is a fresh machine, run `.venv/bin/vk_uploader doctor` first (or
`doctor fix` to install missing dependencies).

### 1. Create VK App

Go to [dev.vk.com/en/admin/create-app](https://dev.vk.com/en/admin/create-app), create a **Standalone** application.  
Note your **App ID**.

### 2. Run setup wizard

```bash
vk_uploader setup
```

The wizard will guide you through:
- **App ID** — your VK application ID
- **OAuth authorization** — opens browser, you log in and paste the redirect URL
- **Group ID** — your VK community ID (find it in any post URL: `wall-123456789_...`)
- **Token verification** — validates the token against VK API
- **Download directory** — where video, thumbnail, and subtitle files are saved (`~/Downloads` by default)
- **Browser cookies** (optional) — detects installed browsers, helps avoid YouTube bot detection

All values are saved to `~/.config/vk_uploader/config.yaml`.

### 3. Upload a video

```bash
vk_uploader https://www.youtube.com/watch?v=YOUR_VIDEO
```

## CLI options

All options can be set in config or overridden via `key=value` arguments:

```bash
vk_uploader <url> thumbnail=false publish_delay_hours=48 output_dir=/tmp/videos
```

| Option | Type | Default | Description |
|--------|------|---------|-------------|
| `ylink=` | URL | — | YouTube URL (alternative to positional) |
| `thumbnail=` | bool | `true` | Download and upload YouTube thumbnail |
| `publish_delay_hours=` | int | `24` | Hours to delay publication |
| `output_dir=` | path | `~/Downloads` | Download directory |
| `video_format=` | str | `bv*+ba[ext=m4a]/bv*+ba/b` | yt-dlp format string |
| `token=` | str | — | VK access token (one-run override; not saved to config) |
| `group_id=` | str | — | VK community ID (override config) |
| `wallpost=` | bool | `false` | Publish to community wall |
| `translation=` | bool | `false` | Translate title/description |
| `ozvuchka=` | bool | `false` | Require Russian Yandex voice-over before uploading to VK |
| `ozvuchka_type=` | str | `lovely` | Prefer lively voices with regular fallback, or use `regular` with no Yandex login |
| `lang=` | str | — | Target language — **required** when `translation=true` or `subtitles=true` |
| `subtitles=` | bool | `false` | Download and translate subtitles (saved locally, not uploaded to VK) |
| `album=` | str | — | Add video to album: `true` (interactive) or album name |
| `cookies_from_browser=` | str | — | Browser to extract cookies from (firefox, chrome, ...) |
| `title=` | str | — | Video title (default: from YouTube) |
| `description=` | str | — | Video description (default: from YouTube) |
| `cleanup_after_upload=` | bool | `false` | Remove local video file after successful upload |

If `translation=true` or `subtitles=true` is set, `lang=<code>` must also be provided
(e.g. `lang=ru`, `lang=en`). The tool will exit with an error if `lang` is missing.

Subtitles are downloaded as `.srt` files. The downloader asks yt-dlp for the target
language first and English as a fallback; if the best available subtitle is not in
the target language, it is translated locally to `lang=<code>`.
YouTube's machine-translated subtitle variants (e.g. `ru-ar`) are deliberately not
requested — they hit YouTube's rate-limited translate endpoint and fail with
HTTP 429 — so translation to the target language is always done locally instead.
Subtitles are **not uploaded to VK** (VK API does not support SRT subtitle upload).

## Translation

Title and description translation uses Google Translate via `deep-translator`
(no API key required). If Google fails — for example due to rate limiting — the
tool falls back to MyMemory.

Long text is split into provider-sized chunks (Google 4900 characters, MyMemory
499, its API limit) and translated piece by piece, so full-length descriptions
are preserved. If every provider fails, the original text is kept and a
non-fatal warning is printed instead of aborting the upload.

If YouTube rate-limits subtitle downloads (HTTP 429), the app warns and
continues with the video without requesting subtitles again. The required
voice-over check still applies when `ozvuchka=true`.

## Yandex voice-over (`ozvuchka=true`)

Install [vot-cli](https://github.com/FOSWLY/vot-cli/releases) separately and put
`vot-cli` and `ffmpeg` on `PATH`. This mode is independent of `translation=`,
`subtitles=` and `lang=`: it requests English → Russian audio from Yandex.

```bash
vk_uploader 'https://www.youtube.com/watch?v=YOUR_VIDEO' ozvuchka=true
```

With `ozvuchka=true`, the default `ozvuchka_type=lovely` prefers **lively voices**.
On first interactive use without a valid Yandex token, the app prints a Yandex
OAuth link. Sign in, then paste the `access_token` or the whole redirect URL into
the terminal prompt. The text is visible as you paste it, so avoid doing so
while sharing or recording your terminal. A verified token is saved in
`~/.config/vk_uploader/config.yaml`
under `yandex.oauth_token`, next to the VK configuration. Press Enter to skip
and use regular voices for this run. Batch mode asks at most once. Without a
terminal, a missing or invalid token falls back to regular voices without prompting.

Use `ozvuchka_type=regular` to always use regular voices without checking a
Yandex token or prompting:

```bash
vk_uploader 'https://www.youtube.com/watch?v=YOUR_VIDEO' ozvuchka=true ozvuchka_type=regular
```

For automation, the optional `YANDEX_OAUTH_TOKEN` environment variable takes
precedence over the saved token and is never persisted. See the
[vot-cli README](https://github.com/FOSWLY/vot-cli#readme) for token requirements.
For example, in Bash, enter the token without echoing it or putting it in history:

```bash
read -rsp 'Yandex OAuth token: ' YANDEX_OAUTH_TOKEN; printf '\n'
export YANDEX_OAUTH_TOKEN
vk_uploader 'https://www.youtube.com/watch?v=YOUR_VIDEO' ozvuchka=true
unset YANDEX_OAUTH_TOKEN
```

The app does not print the token after input. vot-cli receives it via `--api-token`,
so it can be visible in the vot-cli process arguments to other local processes
with sufficient privileges. Without a token, or if the lively request fails or
returns unusable audio, the app requests **regular voices**. A successful lively
request does not prove which voice mode Yandex served: vot-cli does not report it.

After downloading the video, the app mixes the original audio (80%) and the
dub (110%) with a limiter, encodes the result as AAC, and copies the video stream
without re-encoding. A progress bar is shown while FFmpeg is mixing the tracks.
The finished file replaces any previous result in
`<output_dir>/ozvuchka/<video_id>.mp4` only after a successful mix. VK receives
that file, never the original in this mode. If no usable dub can be downloaded
or mixing fails, the job exits with an error before creating or uploading
anything on VK; the original video stays on disk. A successful upload with
`cleanup_after_upload=true` removes the original, its subtitle sidecars and the
mixed video. In batch mode, a failed job is skipped; the remaining jobs run and
the command exits nonzero.

## Batch uploads

Upload multiple videos from a text file using `links_file=<path>`:

```bash
vk_uploader links_file=/path/to/links.txt
vk_uploader links_file=/path/to/links.txt publish_delay_hours=48 thumbnail=false
```

### File format

One job per line. Same `key=value` syntax as CLI overrides:

```text
<youtube_url> [key=value ...]
ylink=<youtube_url> [key=value ...]
# comments
```

Example `links.txt`:

```text
https://www.youtube.com/watch?v=DsLQptIzUuM subtitles=true lang=ru
https://www.youtube.com/watch?v=1f5gEQHy2cg wallpost=true
ylink=https://www.youtube.com/watch?v=abc title="Custom Title"
# This is a comment
```

### Precedence

```
config.yaml < command-level overrides < line-level overrides
```

Options passed on the command line (e.g. `publish_delay_hours=48`) apply to all
jobs unless a line overrides them.

### Shell-like quoting

Values with spaces can be quoted:

```text
https://youtube.com/watch?v=abc title="My Video Title" description='A description'
```

### Parsing rules

- Blank lines are ignored.
- Lines starting with `#` are comments.
- Malformed lines are reported with file path and line number.
- The file must contain at least one valid job line.

### Behavior

- Config and VK auth are loaded once for all jobs.
- Each job gets an isolated config — per-line settings do not leak between jobs.
- Jobs are processed sequentially.
- A summary is printed at the end with succeeded/failed counts.
- Exit code is non-zero if any job fails.

## Config file

`~/.config/vk_uploader/config.yaml`:

```yaml
vk:
  access_token: "vk1.a..."
  group_id: "123456789"
  app_id: "987654321"
  expires_at: "2026-05-18T13:51:25"
  user_id: "111"

yandex:
  oauth_token: ""    # optional; filled by the terminal prompt for lively voices

defaults:
  publish_delay_hours: 24
  thumbnail: true
  wallpost: false
  translation: false
  subtitles: false
  ozvuchka: false  # require Russian Yandex voice-over before VK upload
  ozvuchka_type: lovely  # lovely (prefer lively voices) or regular
  lang: ""           # required when translation or subtitles is true
  cookies_from_browser: ""  # e.g. "firefox", "chrome"
  cleanup_after_upload: false  # remove local files after upload

download:
  output_dir: "~/Downloads"
  video_format: "bv*+ba[ext=m4a]/bv*+ba/b"
```

## CI

GitHub Actions runs on pushes and pull requests to `main`:

- `ruff check src/ tests/`
- `mypy src/`
- `pytest tests/ -v` on Python 3.11, 3.12, and 3.13

## Development

```bash
# Setup
make install-dev

# Run checks
make check          # lint + typecheck + test
make test           # pytest only
make lint           # ruff only
make typecheck      # mypy only
make lint-fix       # auto-fix lint issues
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for details.

## License

MIT