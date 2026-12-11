"""Tests for pipeline helper behavior."""

from __future__ import annotations

import datetime
from pathlib import Path

import pytest

from vk_uploader.models import (
    AppConfig,
    DefaultsConfig,
    DownloadResult,
    JobContext,
    PipelineStage,
    UploadResult,
    VkSaveResponse,
    VoiceoverError,
)
from vk_uploader.pipeline import (
    _cleanup_downloaded_files,
    _matching_srt_files,
    _stage_subtitles,
    _stage_thumbnail_upload,
    _stage_translate_metadata,
    _stage_vk_save,
    _stage_voiceover,
    run_pipeline,
)


def test_matching_srt_files_excludes_similar_prefixes(tmp_path: Path):
    video = tmp_path / "abc.mp4"
    video.write_text("video")
    own_plain = tmp_path / "abc.srt"
    own_lang = tmp_path / "abc.en.srt"
    other = tmp_path / "abcd.srt"
    own_plain.write_text("plain")
    own_lang.write_text("lang")
    other.write_text("other")

    assert set(_matching_srt_files(video)) == {own_lang, own_plain}


def test_cleanup_removes_only_matching_sidecars(mocker, tmp_path: Path):
    video = tmp_path / "abc.mp4"
    own_srt = tmp_path / "abc.en.srt"
    other_srt = tmp_path / "abcd.srt"
    video.write_text("video")
    own_srt.write_text("sub")
    other_srt.write_text("other")
    console = mocker.MagicMock()

    _cleanup_downloaded_files(console, video)

    assert not video.exists()
    assert not own_srt.exists()
    assert other_srt.exists()


def test_stage_subtitles_keeps_source_when_translation_incomplete(mocker, tmp_path: Path):
    console = mocker.MagicMock()
    video = tmp_path / "abc.mp4"
    video.write_text("video")
    en_srt = tmp_path / "abc.en.srt"
    en_srt.write_text("1\n00:00:01,000 --> 00:00:04,000\nHello\n\n")
    config = AppConfig(defaults=DefaultsConfig(subtitles=True, lang="ru"))

    mocker.patch(
        "vk_uploader.srt.translate_srt_entries",
        return_value=([], False),  # translation incomplete
    )

    status = _stage_subtitles(console, video, config)

    assert "kept" in status
    assert en_srt.exists()  # source subtitles preserved
    assert not (tmp_path / "abc.ru.srt").exists()


def test_stage_subtitles_writes_translated_and_removes_source(mocker, tmp_path: Path):
    from vk_uploader.srt import SRTEntry

    console = mocker.MagicMock()
    video = tmp_path / "abc.mp4"
    video.write_text("video")
    en_srt = tmp_path / "abc.en.srt"
    en_srt.write_text("1\n00:00:01,000 --> 00:00:04,000\nHello\n\n")
    config = AppConfig(defaults=DefaultsConfig(subtitles=True, lang="ru"))

    translated = [
        SRTEntry(index=1, start="00:00:01,000", end="00:00:04,000", text="Привет")
    ]
    mocker.patch(
        "vk_uploader.srt.translate_srt_entries",
        return_value=(translated, True),
    )

    status = _stage_subtitles(console, video, config)

    assert "translated" in status
    assert not en_srt.exists()  # source removed after successful translation
    ru_srt = tmp_path / "abc.ru.srt"
    assert ru_srt.exists()
    assert "Привет" in ru_srt.read_text()


def test_stage_translate_metadata_warns_when_translation_fails(mocker, tmp_path: Path):
    console = mocker.MagicMock()
    ctx = JobContext(
        youtube_url="https://youtube.com/watch?v=abc123def45",
        output_dir=tmp_path,
        group_id="123",
        publish_delay_hours=24,
        thumbnail_enabled=True,
        wallpost=False,
    )
    config = AppConfig(defaults=DefaultsConfig(translation=True, lang="ru"))
    result = DownloadResult(
        file_path=tmp_path / "abc123def45.mp4",
        title="Hello",
        description="World",
        thumbnail_url=None,
        duration=0,
        uploader="",
        webpage_url=ctx.youtube_url,
        video_id="abc123def45",
    )

    def fail_translation(text: str, target_lang: str, on_error=None) -> str:
        if on_error is not None:
            on_error(RuntimeError("network down"))
        return text

    mocker.patch("vk_uploader.translate.translate_text", side_effect=fail_translation)

    title, description = _stage_translate_metadata(console, ctx, config, result)

    assert title == "Hello"
    assert description == "World"
    warning_calls = [
        call for call in console.print.call_args_list
        if "Translation failed" in str(call)
    ]
    assert len(warning_calls) == 1


def test_stage_thumbnail_upload_does_not_hide_programming_errors(mocker, tmp_path: Path):
    console = mocker.MagicMock()
    vk = mocker.MagicMock()
    ctx = JobContext(
        youtube_url="https://youtube.com/watch?v=abc123def45",
        output_dir=tmp_path,
        group_id="123",
        publish_delay_hours=24,
        thumbnail_enabled=True,
        wallpost=False,
    )
    result = DownloadResult(
        file_path=tmp_path / "abc123def45.mp4",
        title="Hello",
        description="World",
        thumbnail_url="https://i.ytimg.com/thumb.jpg",
        duration=0,
        uploader="",
        webpage_url=ctx.youtube_url,
        video_id="abc123def45",
    )
    upload_result = UploadResult(video_id=1, owner_id=-1, raw_response={})

    mocker.patch(
        "vk_uploader.thumbnail.download_thumbnail",
        side_effect=TypeError("bug"),
    )

    with pytest.raises(TypeError, match="bug"):
        _stage_thumbnail_upload(
            console, vk, ctx, result, upload_result, result.thumbnail_url
        )


def test_stage_vk_save_passes_thumbnail_url(mocker, tmp_path: Path):
    console = mocker.MagicMock()
    vk = mocker.MagicMock()
    vk.video_save.return_value = VkSaveResponse(
        upload_url="https://upload.vk.com/video",
        video_id=10,
        owner_id=-20,
    )
    ctx = JobContext(
        youtube_url="https://youtube.com/watch?v=abc123def45",
        output_dir=tmp_path,
        group_id="123",
        publish_delay_hours=24,
        thumbnail_enabled=True,
        wallpost=False,
    )
    publish_at = datetime.datetime(2026, 8, 5, tzinfo=datetime.UTC)

    result = _stage_vk_save(
        console=console,
        vk=vk,
        ctx=ctx,
        title="Title",
        description="Description",
        publish_at=publish_at,
        thumb_url="https://i.ytimg.com/thumb.jpg",
        album_id="42",
    )

    assert result == vk.video_save.return_value
    assert vk.video_save.call_args.kwargs["thumb_url"] == "https://i.ytimg.com/thumb.jpg"

@pytest.mark.parametrize("mode", ["disabled", "success", "failure"])
def test_required_voiceover_precedes_vk_and_uploads_only_mixed_file(mocker, tmp_path, mode):
    console = mocker.MagicMock()
    original = tmp_path / "abc123def45.mp4"
    original.write_bytes(b"video")
    mixed = tmp_path / "ozvuchka" / original.name
    mixed.parent.mkdir()
    mixed.write_bytes(b"mixed video")
    sidecar = original.with_suffix(".en.srt")
    sidecar.write_text("subtitles")
    ctx = JobContext(
        youtube_url="https://youtube.com/watch?v=abc123def45", output_dir=tmp_path,
        group_id="123", publish_delay_hours=0, thumbnail_enabled=False, wallpost=False,
    )
    config = AppConfig(defaults=DefaultsConfig(
        ozvuchka=mode != "disabled", cleanup_after_upload=True,
    ))
    result = DownloadResult(original, "title", "", None, 1, "", ctx.youtube_url)
    calls = []

    def download(*_args):
        calls.append("download")
        return result

    def voiceover(*_args, **_kwargs):
        calls.append("voiceover")
        if mode == "failure":
            raise VoiceoverError("test VOT/FFmpeg failure")
        return mixed

    mocker.patch("vk_uploader.pipeline._stage_download", side_effect=download)
    dub = mocker.patch("vk_uploader.pipeline.add_voiceover", side_effect=voiceover)
    factory = mocker.patch("vk_uploader.pipeline.VkClient")
    vk = factory.return_value

    def save(**_kwargs):
        calls.append("save")
        return VkSaveResponse("https://example.test/", 1, -1)

    def upload(_url, path, **_kwargs):
        calls.append("upload")
        assert path == (mixed if mode == "success" else original)
        return UploadResult(1, -1, {})

    vk.video_save.side_effect = save
    vk.upload_video_file.side_effect = upload
    run_pipeline(console, ctx, config)
    if mode == "failure":
        assert ctx.stage is PipelineStage.ERROR
        assert "not sent to VK" in ctx.error_message
        assert calls == ["download", "voiceover"]
        factory.assert_not_called()
        assert original.exists() and sidecar.exists()
    else:
        assert ctx.stage is PipelineStage.COMPLETED
        assert not original.exists() and not sidecar.exists()
        if mode == "disabled":
            dub.assert_not_called()
            assert calls == ["download", "save", "upload"]
            assert mixed.exists()
        else:
            assert calls == ["download", "voiceover", "save", "upload"]
            assert not mixed.exists()


@pytest.mark.parametrize(("duration", "success"), [(60, True), (60, False), (0, True)])
def test_mix_bar_runs_only_during_ffmpeg_and_finishes_only_on_success(
    mocker, tmp_path, duration, success,
):
    console = mocker.MagicMock()
    progress = mocker.patch("vk_uploader.pipeline.create_download_progress").return_value
    ctx = JobContext("https://youtube.com/watch?v=abc123def45", tmp_path, "123", 0, False, False)
    source = tmp_path / "original.mp4"
    target = tmp_path / "voiced.mp4"
    result = DownloadResult(source, "title", "", None, duration, "", ctx.youtube_url)

    def voiceover(*_args, on_mix_progress, **_kwargs):
        progress.__enter__.assert_not_called()
        for seconds in (0, 30, 20, 70):
            on_mix_progress(seconds)
        if not success:
            raise VoiceoverError("test FFmpeg failure")
        return target

    mocker.patch("vk_uploader.pipeline.add_voiceover", side_effect=voiceover)
    voiced = _stage_voiceover(console, ctx, result)
    progress.add_task.assert_called_once_with("Mixing voice-over", total=duration or None)
    progress.__exit__.assert_called_once()
    values = [call.kwargs["completed"] for call in progress.update.call_args_list]
    if duration:
        assert values[:4] == pytest.approx([0, 30, 30, 59.4])
    else:
        assert values == [100]
    if success:
        assert voiced.file_path == target
        assert values[-1] == (duration or 100)
    else:
        assert voiced is None
        assert ctx.stage is PipelineStage.ERROR
        assert len(values) == 4
