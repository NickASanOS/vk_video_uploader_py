"""Download Yandex voice-over with VOT and mix it into a separate MP4."""

from __future__ import annotations

import json
import os
import selectors
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from vk_uploader.models import VoiceoverError
from vk_uploader.yandex_auth import TOKEN_ENV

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
    token: str = "",
    on_mix_progress: Callable[[float], None] | None = None,
) -> Path:
    """Return the mixed MP4, leaving the original untouched and ready for retries."""
    vot = _find_tool("vot-cli")
    ffmpeg = _find_tool("ffmpeg")
    env = os.environ.copy()
    env.pop(TOKEN_ENV, None)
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
                on_status("Requesting regular voices.")
            if audio is None:
                audio = _download_voice(vot, youtube_url, work, env)
                if audio is None or not _has_audio(ffmpeg, audio, env):
                    raise VoiceoverError("VOT could not download a usable regular voice-over MP3.")
            on_status("Mixing original audio and Yandex voice-over with FFmpeg…")
            mixed = work / "mixed.mp4"
            if on_mix_progress is not None:
                on_mix_progress(0.0)
            _mix(ffmpeg, video_path.resolve(), audio, mixed, env, on_mix_progress)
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
    ffmpeg: str,
    video: Path,
    audio: Path,
    output: Path,
    env: dict[str, str],
    report_progress: Callable[[float], None] | None,
) -> None:
    cmd = [
        ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror", "-n",
        "-progress", "pipe:1", "-nostats",
        "-abort_on", "empty_output_stream", "-i", str(video), "-i", str(audio),
        "-filter_complex", _MIX_FILTER,
        "-map", "0:v:0", "-map", "[mixed]", "-map_metadata", "0",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
        "-metadata:s:a:0", "language=rus",
        "-metadata:s:a:0", "title=Russian voice-over + original",
        str(output),
    ]
    with tempfile.TemporaryFile() as errors:
        # stderr goes to disk so a full error pipe cannot block progress or process exit.
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errors, env=env) as proc:
            try:
                status = _read_mix_progress(proc, report_progress)
            except subprocess.TimeoutExpired:
                raise VoiceoverError("FFmpeg timed out while mixing the voice-over.") from None
            finally:
                if proc.poll() is None:
                    proc.kill()
        if status != 0 or not output.is_file() or output.stat().st_size == 0:
            end = errors.seek(0, os.SEEK_END)
            errors.seek(max(end - 8192, 0))
            detail = errors.read().decode(errors="replace").strip().splitlines()[-1:]
            reason = detail[0] if detail else "no playable MP4 was produced"
            raise VoiceoverError(f"FFmpeg could not mix the voice-over: {reason}")


def _read_mix_progress(
    proc: subprocess.Popen[bytes], report_progress: Callable[[float], None] | None
) -> int:
    assert proc.stdout is not None
    deadline = time.monotonic() + _MIX_TIMEOUT
    pending = b""
    with selectors.DefaultSelector() as selector:
        selector.register(proc.stdout, selectors.EVENT_READ)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not selector.select(remaining):
                raise subprocess.TimeoutExpired(proc.args, _MIX_TIMEOUT)
            chunk = os.read(proc.stdout.fileno(), 4096)
            if not chunk:
                break
            *lines, pending = (pending + chunk).split(b"\n")
            if report_progress is None:
                continue
            for line in lines:
                key, _, value = line.partition(b"=")
                if key != b"out_time_us":
                    continue
                try:
                    seconds = max(0, int(value)) / 1_000_000
                except ValueError:
                    continue  # FFmpeg may report N/A before the first output packet.
                report_progress(seconds)
    return proc.wait(timeout=max(0, deadline - time.monotonic()))
