"""yt-dlp integration: download YouTube videos via the standalone yt-dlp binary."""

from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from vk_uploader.models import BotDetectionError, DownloadError, DownloadResult

_YT_ID_RE = re.compile(r"([\w-]{11})")
_BOT_DETECTION_MARKERS = (
    "Sign in to confirm",
    "confirm you're not a bot",
    "This helps protect our community",
)
_VIDEO_CACHE_SUFFIXES = (
    ".mp4",
    ".mkv",
    ".webm",
    ".mov",
    ".avi",
    ".flv",
    ".m4v",
    ".mpg",
    ".mpeg",
    ".3gp",
    ".ogv",
)


def _extract_youtube_id(url: str) -> str | None:
    """Extract the 11-char YouTube video ID from a URL."""
    parsed = urlparse(url)
    if parsed.netloc in ("www.youtube.com", "youtube.com", "m.youtube.com", "music.youtube.com"):
        qs = parse_qs(parsed.query)
        return qs.get("v", [None])[0]
    if parsed.netloc == "youtu.be":
        return parsed.path.lstrip("/")
    # Short links like https://youtube.com/shorts/VIDEO_ID
    m = _YT_ID_RE.search(parsed.path)
    if m:
        return m.group(1)
    return None


_FFMPEG_CANDIDATES = [
    os.path.expanduser("~/ffmpeg-master-latest-linux64-gpl/bin/ffmpeg"),
    os.path.expanduser("~/ffmpeg-git-*-amd64-static/ffmpeg"),
    os.path.expanduser("~/ffmpeg-*-amd64-static/ffmpeg"),
    "/usr/local/bin/ffmpeg",
    "/usr/bin/ffmpeg",
    "ffmpeg",
]


def _find_ffmpeg() -> str | None:
    """Return the path to a working ffmpeg, preferring custom static builds."""
    for pattern in _FFMPEG_CANDIDATES:
        if "*" in pattern:
            matches = sorted(glob.glob(pattern))
            if matches:
                return matches[-1]  # latest version
        elif Path(pattern).exists():
            return pattern
        elif pattern == "ffmpeg":
            found = shutil.which("ffmpeg")
            if found:
                return found
    return None


def _find_ytdlp() -> str:
    """Return the path to the standalone yt-dlp binary."""
    candidates = [
        os.path.expanduser("~/.local/bin/yt-dlp"),
        "/usr/local/bin/yt-dlp",
    ]
    for c in candidates:
        if Path(c).exists():
            return c
    # Fall back to PATH lookup.
    found = shutil.which("yt-dlp")
    if found:
        return found
    raise DownloadError(
        "yt-dlp binary not found. Install it:\n"
        "  curl -L https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp \\\n"
        "    -o ~/.local/bin/yt-dlp && chmod +x ~/.local/bin/yt-dlp"
    )


def _build_env() -> dict[str, str]:
    """Return an environment dict that includes common tool paths."""
    env = os.environ.copy()
    extra_paths = [
        os.path.expanduser("~/.deno/bin"),
        os.path.expanduser("~/.local/bin"),
    ]
    existing = env.get("PATH", "")
    path_parts = [*extra_paths]
    if existing:
        path_parts.append(existing)
    env["PATH"] = os.pathsep.join(path_parts)
    return env


def _cached_video_candidates(output_dir: Path, video_id: str) -> list[Path]:
    """Return existing cached video files for a YouTube video id."""
    return [
        p for p in output_dir.glob(f"{video_id}.*")
        if p.is_file() and p.suffix.lower() in _VIDEO_CACHE_SUFFIXES
    ]


def _latest_cached_video(output_dir: Path, video_id: str) -> Path | None:
    """Return the newest cached video file for a YouTube video id."""
    files = sorted(
        _cached_video_candidates(output_dir, video_id),
        key=lambda f: f.stat().st_mtime,
        reverse=True,
    )
    return files[0] if files else None


def _matching_srt_files(video_path: Path) -> list[Path]:
    """Return SRT sidecars belonging exactly to *video_path*."""
    stem = video_path.stem
    plain = video_path.parent / f"{stem}.srt"
    matches = [plain] if plain.is_file() else []
    matches.extend(
        p for p in video_path.parent.glob(f"{stem}.*.srt")
        if p.is_file()
    )
    return matches


def _metadata_str(info: dict[str, Any], key: str, default: str = "") -> str:
    value = info.get(key)
    if value is None:
        return default
    return str(value)


def _metadata_int(info: dict[str, Any], key: str, default: int = 0) -> int:
    value = info.get(key)
    if value is None:
        return default
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def _deno_path() -> str | None:
    """Return the path to deno if available."""
    for loc in [
        os.path.expanduser("~/.deno/bin/deno"),
        "/usr/local/bin/deno",
        "/usr/bin/deno",
    ]:
        if Path(loc).exists():
            return loc
    found = shutil.which("deno")
    return found


def _looks_like_bot_detection(output: str) -> bool:
    """Return True when yt-dlp output indicates YouTube bot detection."""
    return any(marker.lower() in output.lower() for marker in _BOT_DETECTION_MARKERS)


def _subtitle_langs_arg(target_lang: str) -> str:
    """Build a yt-dlp subtitle language selector with an English fallback.

    Uses exact language codes only (no ``.*`` wildcard). The wildcard matches
    auto-translated variants (``ru-ar``, ``ru-en``, ...) that hit YouTube's
    rate-limited translate endpoint and fail with HTTP 429, aborting the whole
    download. Auto-translated subtitles are produced locally instead: the
    pipeline translates the best available subtitle to the target language.
    """
    lang = target_lang.strip()
    if not lang:
        return ""
    targets = [lang]
    if not lang.lower().startswith("en"):
        targets.append("en")
    return ",".join(targets)


class YtDlpDownloader:
    """Wraps the standalone yt-dlp binary for downloading YouTube videos."""

    def __init__(
        self,
        output_dir: Path,
        video_format: str = "bv*+ba[ext=m4a]/bv*+ba/b",
        on_progress: Callable[[dict[str, str]], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        cookies_from_browser: str | None = None,
        subtitles_lang: str | None = None,
    ):
        self._output_dir = output_dir
        self._video_format = video_format
        self._on_progress = on_progress
        self._on_log = on_log
        self._binary = _find_ytdlp()
        self._cookies_from_browser = cookies_from_browser
        self._subtitles_lang = subtitles_lang

    def download(self, url: str) -> DownloadResult:
        """Download a YouTube video and return a DownloadResult with metadata."""
        self._output_dir.mkdir(parents=True, exist_ok=True)
        out_tpl = str(self._output_dir / "%(id)s.%(ext)s")

        # 1. Extract metadata (no download).
        info = self._extract_info(url)

        title = _metadata_str(info, "title", "Untitled")
        description = _metadata_str(info, "description")
        thumbnail_url = info.get("thumbnail")
        duration = _metadata_int(info, "duration")
        uploader = _metadata_str(info, "uploader")
        video_id = _metadata_str(
            info, "id", _extract_youtube_id(url) or "unknown"
        )

        needs_subtitles_redownload = False

        # 2. Check if the merged file already exists (skip re-download unless
        # subtitles were requested and are not present yet).
        for candidate in _cached_video_candidates(self._output_dir, video_id):
            if candidate.exists() and candidate.stat().st_size > 0:
                srt_files = _matching_srt_files(candidate)
                if self._subtitles_lang and not srt_files:
                    needs_subtitles_redownload = True
                    self._log(
                        f"File exists but subtitles are missing, running yt-dlp: {candidate}"
                    )
                    break
                self._log(f"Skipping download — file exists: {candidate}")
                return DownloadResult(
                    file_path=candidate,
                    title=title,
                    description=description,
                    thumbnail_url=str(thumbnail_url) if thumbnail_url else None,
                    duration=duration,
                    uploader=uploader,
                    webpage_url=url,
                    video_id=video_id,
                )

        # 3. Download.
        args = [
            self._binary,
            "--newline",
            "-f", self._video_format,
            "--merge-output-format", "mp4",
            # AV1 + faststart crashes ffmpeg; disable it.
            "--postprocessor-args", "ffmpeg:-movflags -faststart",
            "-o", out_tpl,
            "--no-playlist",
        ]
        if self._cookies_from_browser:
            args += ["--cookies-from-browser", self._cookies_from_browser]
        ffmpeg_path = _find_ffmpeg()
        if ffmpeg_path:
            args += ["--ffmpeg-location", ffmpeg_path]
        deno = _deno_path()
        if deno:
            args += ["--js-runtimes", "deno"]
        sub_args = []
        if self._subtitles_lang:
            sub_args = [
                "--write-subs", "--write-auto-subs",
                "--sub-langs", _subtitle_langs_arg(self._subtitles_lang),
                "--convert-subs", "srt",
            ]
        self._log(f"Command: {self._binary} -f {self._video_format} --merge-output-format mp4 ...")
        exit_code, output_tail = self._run_download([*args, *sub_args, "--", url])
        if (
            exit_code != 0 and sub_args
            and not _looks_like_bot_detection("\n".join(output_tail))
            and any(
                "unable to download video subtitles" in line.lower() and "429" in line
                for line in output_tail
            )
        ):
            self._log(
                "WARNING: YouTube limited subtitle downloads (HTTP 429); "
                "continuing without requesting them again."
            )
            cached = _latest_cached_video(self._output_dir, video_id)
            if cached is not None and cached.stat().st_size > 0:
                exit_code = 0
            else:
                exit_code, output_tail = self._run_download([
                    *args, "--no-write-subs", "--no-write-auto-subs", "--", url,
                ])
            needs_subtitles_redownload = False
        if exit_code != 0:
            tail = "\n".join(output_tail)
            if _looks_like_bot_detection(tail):
                raise BotDetectionError(tail)
            # yt-dlp may have created the merged file despite a non-fatal
            # post-processing error (e.g. renaming a leftover .part file).
            downloaded_file = _latest_cached_video(self._output_dir, video_id)
            if downloaded_file is None or downloaded_file.stat().st_size == 0:
                raise DownloadError(
                    f"yt-dlp exited with code {exit_code}"
                )
            if needs_subtitles_redownload and not _matching_srt_files(downloaded_file):
                raise DownloadError(
                    f"yt-dlp exited with code {exit_code} and subtitles were not found"
                )
            self._log(
                f"yt-dlp exited with code {exit_code} but output file exists, continuing"
            )

        # 3. Find the downloaded file.
        merged_path = self._output_dir / f"{video_id}.mp4"
        if merged_path.exists() and merged_path.stat().st_size > 0:
            return DownloadResult(
                file_path=merged_path,
                title=title,
                description=description,
                thumbnail_url=str(thumbnail_url) if thumbnail_url else None,
                duration=duration,
                uploader=uploader,
                webpage_url=url,
                video_id=video_id,
            )

        downloaded_file = _latest_cached_video(self._output_dir, video_id)
        if downloaded_file is None:
            raise DownloadError("Download completed but no output file found.")

        return DownloadResult(
            file_path=downloaded_file,
            title=title,
            description=description,
            thumbnail_url=str(thumbnail_url) if thumbnail_url else None,
            duration=duration,
            uploader=uploader,
            webpage_url=url,
            video_id=video_id,
        )

    def _run_download(self, args: list[str]) -> tuple[int, list[str]]:
        env = _build_env()
        try:
            proc = subprocess.Popen(
                args,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                env=env,
            )
        except FileNotFoundError:
            raise DownloadError(f"yt-dlp binary not found at {self._binary}") from None

        assert proc.stdout is not None
        output_tail: list[str] = []
        for line in proc.stdout:
            line = line.rstrip("\n")
            output_tail.append(line)
            if len(output_tail) > 40:
                output_tail.pop(0)
            self._log(line)
            if self._on_progress:
                self._on_progress({"line": line})

        return proc.wait(), output_tail

    def _extract_info(self, url: str) -> dict[str, Any]:
        """Get video metadata without downloading."""
        import json

        args = [
            self._binary,
            "--dump-json",
            "--no-playlist",
        ]
        if self._cookies_from_browser:
            args += ["--cookies-from-browser", self._cookies_from_browser]
        deno = _deno_path()
        if deno:
            args += ["--js-runtimes", "deno"]
        args.append(url)
        try:
            result = subprocess.run(
                args, capture_output=True, text=True, timeout=60, env=_build_env(),
            )
        except FileNotFoundError:
            raise DownloadError(f"yt-dlp binary not found at {self._binary}") from None

        if result.returncode != 0:
            output = "\n".join(part.strip() for part in (result.stderr, result.stdout) if part)
            if _looks_like_bot_detection(output):
                raise BotDetectionError(output)
            raise DownloadError(f"yt-dlp metadata failed: {output}")

        try:
            info: dict[str, Any] = json.loads(result.stdout)
            return info
        except json.JSONDecodeError as e:
            raise DownloadError(f"Failed to parse yt-dlp output: {e}") from e

    def _log(self, msg: str) -> None:
        if self._on_log:
            self._on_log(msg)