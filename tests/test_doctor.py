"""Dependency CLI, installer checks, and safe publication of binaries."""

from __future__ import annotations

import hashlib
import io
import subprocess
import sys
import tarfile
import zipfile
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from vk_uploader import doctor
from vk_uploader.cli import main


@pytest.mark.parametrize(("args", "fix"), [(["doctor"], False), (["doctor", "fix"], True)])
def test_doctor_dispatch_runs_without_configuration_or_auth(mocker, args, fix):
    mocker.patch.object(sys, "argv", ["vk_uploader", *args])
    config = mocker.patch("vk_uploader.cli.ConfigFile")
    run = mocker.patch("vk_uploader.doctor.run_doctor", return_value=0)
    main()
    run.assert_called_once()
    assert run.call_args.kwargs == {"fix": fix}
    config.assert_not_called()


def test_unknown_doctor_option_is_rejected(mocker):
    mocker.patch.object(sys, "argv", ["vk_uploader", "doctor", "update"])
    run = mocker.patch("vk_uploader.doctor.run_doctor")
    with pytest.raises(SystemExit) as exc:
        main()
    assert exc.value.code == 2
    run.assert_not_called()


@pytest.mark.parametrize(("required", "expected"), [(True, 1), (False, 0)])
def test_doctor_only_reports_missing_components(mocker, required, expected):
    mocker.patch("vk_uploader.doctor._checks", return_value=[
        doctor.Check("yt-dlp", required, None, None),
        doctor.Check("ffmpeg", True, "/usr/bin/ffmpeg", "ffmpeg version X"),
    ])
    install = mocker.patch("vk_uploader.doctor._install_release")
    out = StringIO()
    assert doctor.run_doctor(Console(file=out)) == expected
    assert "Missing" in out.getvalue()
    assert "Ready: 1/2" in out.getvalue()
    install.assert_not_called()


def test_fix_only_installs_missing_and_rechecks(mocker, tmp_path):
    absent = doctor.Check("vot-cli", False, None, None)
    present = doctor.Check("yt-dlp", True, "/local/yt-dlp", "1")
    broken = doctor.Check("deno", False, "/local/deno", None)
    installed = doctor.Check("vot-cli", False, "/local/vot-cli", "2")
    mocker.patch("vk_uploader.doctor._checks", side_effect=[
        [absent, present, broken], [installed, present, broken],
    ])
    apt = mocker.patch("vk_uploader.doctor._install_ffmpeg")
    release = doctor.Release("FOSWLY/vot-cli", "asset", tmp_path / "vot-cli")
    resolver = mocker.patch("vk_uploader.doctor._release", return_value=release)
    install = mocker.patch("vk_uploader.doctor._install_release")
    out = StringIO()
    assert doctor.run_doctor(Console(file=out), fix=True) == 1
    resolver.assert_called_once_with("vot-cli")
    install.assert_called_once_with(release)
    apt.assert_not_called()
    assert "After installation" in out.getvalue()
    assert "Ready: 2/3" in out.getvalue()


def test_apt_fix_uses_one_package_with_no_upgrade(mocker):
    mocker.patch("vk_uploader.doctor.sys.platform", "linux")
    mocker.patch("vk_uploader.doctor.os.geteuid", return_value=1000)
    mocker.patch("vk_uploader.doctor.sys.stdin.isatty", return_value=True)
    mocker.patch("vk_uploader.doctor.shutil.which", side_effect=lambda name: f"/bin/{name}")
    run = mocker.patch("vk_uploader.doctor.subprocess.run")
    run.return_value.returncode = 0
    doctor._install_ffmpeg()
    run.assert_called_once()
    assert run.call_args.args[0] == [
        "/bin/sudo", "/bin/apt-get", "install", "--no-upgrade", "ffmpeg",
    ]


def test_binary_version_timeout_is_not_reported_as_ready(mocker):
    mocker.patch(
        "vk_uploader.doctor.subprocess.run", side_effect=subprocess.TimeoutExpired("tool", 10),
    )
    assert doctor._version("/example/tool", "--version") is None


@pytest.mark.parametrize("valid", [True, False])
def test_github_install_verifies_digest_and_does_not_replace_existing(mocker, tmp_path, valid):
    destination = tmp_path / "bin" / "yt-dlp"
    release = doctor.Release("yt-dlp/yt-dlp-nightly-builds", "yt-dlp_linux", destination)
    payload = b"#!/bin/sh\nprintf 'test version\\n'\n"
    digest = hashlib.sha256(payload if valid else b"other").hexdigest()
    request = mocker.patch("vk_uploader.doctor.requests.get")
    response = mocker.MagicMock()
    response.json.return_value = {
        "tag_name": "1.2.3", "assets": [{
            "name": "yt-dlp_linux", "size": len(payload), "digest": f"sha256:{digest}",
        }],
    }
    download = mocker.MagicMock()
    download.__enter__.return_value = download
    download.iter_content.return_value = [payload[:5], payload[5:]]
    request.side_effect = [response, download]
    if valid:
        doctor._install_release(release)
        assert destination.read_bytes() == payload
        assert doctor._version(str(destination), "--version") == "test version"
        with pytest.raises(doctor.InstallError, match="refusing to overwrite"):
            doctor._install_release(release)
        assert destination.read_bytes() == payload
    else:
        with pytest.raises(doctor.InstallError, match="SHA-256"):
            doctor._install_release(release)
        assert not destination.exists()
    assert request.call_count == 2
    assert set(destination.parent.iterdir()) == ({destination} if valid else set())


@pytest.mark.parametrize("archive_type", ["zip", "tar.gz"])
def test_only_expected_archive_member_is_extracted(tmp_path, archive_type):
    archive_path = tmp_path / f"download.{archive_type}"
    executable = b"binary"
    unwanted = "../unwanted"
    if archive_type == "zip":
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr("program", executable)
            archive.writestr(unwanted, b"ignored")
    else:
        with tarfile.open(archive_path, "w:gz") as archive:
            for name, payload in [("program", executable), (unwanted, b"ignored")]:
                entry = tarfile.TarInfo(name)
                entry.size = len(payload)
                archive.addfile(entry, io.BytesIO(payload))
    release = doctor.Release("test/repo", archive_path.name, Path("program"), "program")
    output = doctor._extract_binary(release, archive_path, tmp_path / "executable")
    assert output.read_bytes() == executable
    assert {file.name for file in tmp_path.iterdir()} == {archive_path.name, "executable"}