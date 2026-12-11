"""Tests for the VOT fallback and the FFmpeg audio mix."""

from __future__ import annotations

import json
import math
import shutil
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from vk_uploader.models import VoiceoverError
from vk_uploader.voiceover import add_voiceover

_URL = "https://www.youtube.com/watch?v=EQnzbxvin4Q"


@pytest.mark.parametrize(
    ("token", "lively_result", "regular_result", "attempts"),
    [
        (None, None, "ok", ["regular"]),
        ("secret", "ok", None, ["lively"]),
        ("secret", "exit", "ok", ["lively", "regular"]),
        ("secret", "timeout", "ok", ["lively", "regular"]),
        ("secret", "malformed", "ok", ["lively", "regular"]),
        ("secret", "missing", "ok", ["lively", "regular"]),
        ("secret", "invalid_audio", "ok", ["lively", "regular"]),
        ("secret", "exit", "exit", ["lively", "regular"]),
    ],
)
def test_vot_modes(mocker, monkeypatch, tmp_path, token, lively_result, regular_result, attempts):
    if token:
        monkeypatch.setenv("YANDEX_OAUTH_TOKEN", token)
    else:
        monkeypatch.delenv("YANDEX_OAUTH_TOKEN", raising=False)
    mocker.patch("vk_uploader.voiceover._find_tool", side_effect=lambda name: name)
    mocker.patch(
        "vk_uploader.voiceover._has_audio",
        side_effect=lambda _tool, audio, _env: audio.read_bytes() != b"invalid_audio",
    )
    modes = []
    messages = []
    video = tmp_path / "EQnzbxvin4Q.mp4"
    video.write_bytes(b"original")
    destination = tmp_path / "ozvuchka" / video.name
    destination.parent.mkdir()
    destination.write_bytes(b"previous result")

    def mix(_ffmpeg, _video, _audio, output, _env, _progress):
        output.write_bytes(b"mixed")

    mocker.patch("vk_uploader.voiceover._mix", side_effect=mix)

    def run(cmd, **kwargs):
        assert "YANDEX_OAUTH_TOKEN" not in kwargs["env"]
        assert cmd[-2:] == ["--", _URL]
        assert "--lang=en" in cmd and "--reslang=ru" in cmd
        mode = "lively" if "--lively-voice" in cmd else "regular"
        modes.append(mode)
        assert [x for x in cmd if x.startswith("--api-token=")] == (
            [f"--api-token={token}"] if mode == "lively" else []
        )
        kind = lively_result if mode == "lively" else regular_result
        if kind == "exit":
            return subprocess.CompletedProcess(args=cmd, returncode=1, stderr=b"private")
        if kind == "timeout":
            raise subprocess.TimeoutExpired(cmd, timeout=1)
        if kind == "malformed":
            return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=b"private")
        work = Path(next(x.partition("=")[2] for x in cmd if x.startswith("--outdir=")))
        assert f"--outfile={mode}" in cmd
        output = work / f"{mode}.mp3"
        if kind != "missing":
            output.write_bytes(b"invalid_audio" if kind == "invalid_audio" else b"mp3")
        stdout = json.dumps({"ok": True, "results": [{
            "type": "audio", "status": "success", "outputPath": str(output),
        }]})
        return subprocess.CompletedProcess(args=cmd, returncode=0, stdout=stdout)

    mocker.patch("vk_uploader.voiceover.subprocess.run", side_effect=run)
    if regular_result == "exit":
        with pytest.raises(VoiceoverError, match="usable regular"):
            add_voiceover(video, _URL, on_status=messages.append, token=token or "")
        assert destination.read_bytes() == b"previous result"
    else:
        result = add_voiceover(video, _URL, on_status=messages.append, token=token or "")
        assert result == destination
        assert destination.read_bytes() == b"mixed"
    assert modes == attempts
    assert all("secret" not in message and "private" not in message for message in messages)
    assert video.read_bytes() == b"original"
    assert set(destination.parent.iterdir()) == {destination}


def test_failed_mix_does_not_publish_partial_mp4(mocker, monkeypatch, tmp_path):
    monkeypatch.delenv("YANDEX_OAUTH_TOKEN", raising=False)
    mocker.patch("vk_uploader.voiceover._find_tool", side_effect=lambda name: name)
    mocker.patch("vk_uploader.voiceover._download_voice", return_value=tmp_path / "dub.mp3")
    mocker.patch("vk_uploader.voiceover._has_audio", return_value=True)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"original")

    popen = subprocess.Popen

    def start(cmd, **kwargs):
        return popen([sys.executable, "-c", (
            "import sys; from pathlib import Path; "
            "Path(sys.argv[1]).write_bytes(b'partial'); "
            "print('ffmpeg error', file=sys.stderr); sys.exit(1)"
        ), cmd[-1]], **kwargs)

    mocker.patch("vk_uploader.voiceover.subprocess.Popen", side_effect=start)
    with pytest.raises(VoiceoverError, match="could not mix.*ffmpeg error"):
        add_voiceover(video, _URL, on_status=lambda text: None)
    assert video.read_bytes() == b"original"
    assert list((tmp_path / "ozvuchka").iterdir()) == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is not installed")
def test_real_ffmpeg_contains_both_tracks_and_preserves_video(mocker, monkeypatch, tmp_path):
    monkeypatch.delenv("YANDEX_OAUTH_TOKEN", raising=False)
    video = tmp_path / "video.mp4"
    audio = tmp_path / "dub.mp3"

    def ffmpeg(*args):
        return subprocess.run(
            ["ffmpeg", "-nostdin", "-loglevel", "error", *args],
            check=True, capture_output=True,
        ).stdout

    ffmpeg(
        "-f", "lavfi", "-i", "color=size=64x64:rate=25:duration=1",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-c:v", "mpeg4", "-c:a", "aac", str(video),
    )
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=880:duration=1", str(audio))
    mocker.patch("vk_uploader.voiceover._find_tool", side_effect=lambda name: name)
    mocker.patch("vk_uploader.voiceover._download_voice", return_value=audio)
    progress = []
    mixed = add_voiceover(video, _URL, on_status=lambda text: None, on_mix_progress=progress.append)
    assert mixed.exists()
    assert progress[0] == 0.0
    assert max(progress) > 0.9
    video_only = ("-map", "0:v:0", "-c", "copy", "-f", "hash", "-")
    assert ffmpeg("-i", str(video), *video_only) == ffmpeg("-i", str(mixed), *video_only)
    pcm = ffmpeg("-i", str(mixed), "-vn", "-ac", "1", "-ar", "44100", "-f", "s16le", "-")
    samples = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    assert len(samples) >= 43000
    middle = samples[4410:39690]
    for hz in (440, 880):
        phase = [2 * math.pi * hz * ix / 44100 for ix in range(len(middle))]
        x = sum(sample * math.cos(angle) for sample, angle in zip(middle, phase, strict=True))
        y = sum(sample * math.sin(angle) for sample, angle in zip(middle, phase, strict=True))
        amplitude = math.hypot(x, y) * 2 / len(middle)
        assert amplitude > 1000, f"Missing {hz} Hz component in the mixed soundtrack"


def test_ffmpeg_progress_pipe_times_out_and_kills_a_stalled_child(mocker, tmp_path):
    mocker.patch("vk_uploader.voiceover._find_tool", side_effect=lambda name: name)
    mocker.patch("vk_uploader.voiceover._download_voice", return_value=tmp_path / "dub.mp3")
    mocker.patch("vk_uploader.voiceover._has_audio", return_value=True)
    mocker.patch("vk_uploader.voiceover._MIX_TIMEOUT", 1)
    video = tmp_path / "video.mp4"
    video.write_bytes(b"original")
    popen = subprocess.Popen
    children = []

    def start(_cmd, **kwargs):
        child = popen([sys.executable, "-u", "-c", (
            "import sys, time; "
            "sys.stderr.write('X' * 1000000); sys.stderr.flush(); "
            "print('out_time_us=N/A'); print('out_time_us=1250000'); time.sleep(20)"
        )], **kwargs)
        children.append(child)
        return child

    mocker.patch("vk_uploader.voiceover.subprocess.Popen", side_effect=start)
    progress = []
    with pytest.raises(VoiceoverError, match="timed out"):
        add_voiceover(video, _URL, on_status=lambda text: None, on_mix_progress=progress.append)
    assert progress == [0.0, 1.25]
    assert children[0].poll() is not None
    assert list((tmp_path / "ozvuchka").iterdir()) == []
