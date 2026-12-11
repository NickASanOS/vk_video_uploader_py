"""Download Yandex voice-over with VOT and mix it into a separate MP4."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from vk_uploader.models import VoiceoverError

_TOKEN_ENV = "YANDEX_OAUTH_TOKEN"
_DOWNLOAD_TIMEOUT = 600
_MIX_TIMEOUT = 3600
# Same gains and limiter as the shell mixer. Avoid -shortest, which can
# discard video frames when the audio ends slightly earlier.
_MIX_FILTER = (
    "[0:a:0]volume=0.80[original];[1:a:0]volume=1.10[translation];"
    "[original][translation]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,"
    "alimiter=limit=0.95:level=0:latency=1[mixed]"
)


def add_voiceover(
    video_path: Path,
    youtube_url: str,
    *,
    on_status: Callable[[str], None],
) -> Path:
    """Return the mixed MP4, leaving the original untouched and ready for retries."""
    vot = _find_tool("vot-cli")
    ffmpeg = _find_tool("ffmpeg")
    env = os.environ.copy()
    token = env.pop(_TOKEN_ENV, "").strip()
    destination = video_path.parent / "ozvuchka" / f"{video_path.stem}.mp4"
    try:
        destination.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".mix-", dir=destination.parent) as temp:
            work = Path(temp).resolve()
            audio = None
            if token:
                on_status("Requesting lively voices…")
                audio = _download_voice(vot, youtube_url, work, env, token=token)
                if audio is not None and not _has_audio(ffmpeg, audio, env):
                    audio = None
                if audio is None:
                    on_status("Lively voice request failed; trying regular voices.")
                else:
                    on_status("Track downloaded; VOT does not report the actual voice mode.")
            else:
                on_status(f"{_TOKEN_ENV} not set; requesting regular voices.")
            if audio is None:
                audio = _download_voice(vot, youtube_url, work, env)
                if audio is None or not _has_audio(ffmpeg, audio, env):
                    raise VoiceoverError("VOT could not download a usable regular voice-over MP3.")
            on_status("Mixing original audio and Yandex voice-over with FFmpeg…")
            mixed = work / "mixed.mp4"
            _mix(ffmpeg, video_path.resolve(), audio, mixed, env)
            mixed.replace(destination)
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        raise VoiceoverError(f"Could not prepare or save the voiced video: {reason}") from None
    return destination


def _find_tool(name: str) -> str:
    search_path = os.pathsep.join((os.defpath, str(Path.home() / ".local/bin")))
    tool = shutil.which(name) or shutil.which(name, path=search_path)
    if tool is None:
        raise VoiceoverError(f"{name} was not found. Install it to use ozvuchka=true.")
    return tool


def _download_voice(
    vot: str,
    url: str,
    work: Path,
    env: dict[str, str],
    *,
    token: str = "",
) -> Path | None:
    mode = "lively" if token else "regular"
    expected = work / f"{mode}.mp3"
    cmd = [vot, "--json", f"--outdir={work}", f"--outfile={mode}", "--lang=en", "--reslang=ru"]
    if token:
        cmd += ["--lively-voice", f"--api-token={token}"]
    # Never surface raw output (it includes a signed URL) or subprocess exceptions
    # (they contain argv and would expose the token).
    try:
        proc = subprocess.run(
            [*cmd, "--", url], capture_output=True, env=env,
            timeout=_DOWNLOAD_TIMEOUT, check=False,
        )
        if proc.returncode != 0:
            return None
        data = json.loads(proc.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if not isinstance(data, dict) or data.get("ok") is not True:
        return None
    results = data.get("results")
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        return None
    result = results[0]
    if (
        result.get("status") != "success"
        or result.get("type") != "audio"
        or result.get("outputPath") != str(expected)
        or not expected.is_file()
        or expected.stat().st_size == 0
    ):
        return None
    return expected


def _has_audio(ffmpeg: str, audio: Path, env: dict[str, str]) -> bool:
    """Reject empty or undecodable audio instead of passing through just the original."""
    try:
        proc = subprocess.run(
            [
                ffmpeg, "-nostdin", "-loglevel", "error", "-xerror",
                "-abort_on", "empty_output_stream", "-i", str(audio),
                "-map", "0:a:0", "-frames:a", "1", "-f", "null", "-",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
            timeout=30, check=False,
        )
    except subprocess.TimeoutExpired:
        return False
    return proc.returncode == 0


def _mix(
    ffmpeg: str, video: Path, audio: Path, output: Path, env: dict[str, str]
) -> None:
    try:
        proc = subprocess.run(
            [
                ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-n",
                "-abort_on", "empty_output_stream", "-i", str(video), "-i", str(audio),
                "-filter_complex", _MIX_FILTER,
                "-map", "0:v:0", "-map", "[mixed]", "-map_metadata", "0",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-metadata:s:a:0", "language=rus",
                "-metadata:s:a:0", "title=Russian voice-over + original",
                str(output),
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            text=True, errors="replace", env=env, timeout=_MIX_TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        raise VoiceoverError("FFmpeg timed out while mixing the voice-over.") from None
    if proc.returncode != 0 or not output.is_file() or output.stat().st_size == 0:
        detail = proc.stderr.strip().splitlines()[-1:] or ["no playable MP4 was produced"]
        raise VoiceoverError(f"FFmpeg could not mix the voice-over: {detail[0]}")