"""Read-only dependency diagnostics and explicit, non-destructive installation."""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from urllib.parse import quote

import requests
from rich.console import Console
from rich.table import Table

from vk_uploader import __version__
from vk_uploader.models import DownloadError, VoiceoverError
from vk_uploader.voiceover import _find_tool
from vk_uploader.yandex_auth import TOKEN_ENV
from vk_uploader.ytdlp_downloader import _deno_path, _find_ffmpeg, _find_ytdlp

_ASSET_LIMIT = 128 * 1024**2
_BINARY_LIMIT = 256 * 1024**2


@dataclass(frozen=True)
class Check:
    name: str
    required: bool
    path: str | None
    version: str | None

    @property
    def status(self) -> str:
        if self.version is not None:
            return "OK"
        return "Missing" if self.path is None else "Cannot run"


@dataclass(frozen=True)
class Release:
    repo: str
    asset: str
    destination: Path
    member: str | None = None


class InstallError(Exception):
    """A dependency could not be installed safely."""


def run_doctor(console: Console, *, fix: bool = False) -> int:
    """Show dependency versions; install missing tools only with explicit fix."""
    checks = _checks()
    console.print(f"vk_uploader {__version__} · Python {platform.python_version()}")
    _show_checks(console, checks)
    if not fix:
        if any(c.path is not None and c.version is None for c in checks):
            console.print("Existing executables that cannot run need manual repair.")
        if any(c.path is None for c in checks):
            console.print("Run vk_uploader doctor fix to install missing tools.")
        return int(any(c.required and c.version is None for c in checks))

    missing = {c.name for c in checks if c.path is None}
    if not missing:
        if any(c.version is None for c in checks):
            console.print("Existing executables could not run; repair them manually.")
            return 1
        console.print("Nothing to install.")
        return 0

    failed = False
    installers: list[tuple[str, Callable[[], None]]] = []
    if missing & {"ffmpeg", "ffprobe", "ffmpeg (voice-over)"}:
        installers.append(("FFmpeg / ffprobe", _install_ffmpeg))
    for name in ("yt-dlp", "deno", "vot-cli"):
        if name in missing:
            installers.append((name, partial(_install_named_release, name)))
    for label, install in installers:
        console.print(f"Installing {label}…")
        try:
            install()
        except (InstallError, OSError, requests.RequestException, ValueError,
                tarfile.TarError, zipfile.BadZipFile) as exc:
            detail = str(exc) if isinstance(exc, InstallError) else type(exc).__name__
            console.print(f"Could not install {label}: {detail}", markup=False)
            failed = True

    console.print("After installation:")
    checks = _checks()
    _show_checks(console, checks)
    return int(failed or any(c.version is None for c in checks))


def _checks() -> list[Check]:
    try:
        ytdlp = _find_ytdlp()
    except DownloadError:
        ytdlp = None
    ffmpeg = _find_ffmpeg()
    ffprobe = None
    if ffmpeg:
        ffprobe = shutil.which(str(Path(ffmpeg).with_name("ffprobe")))
    ffprobe = ffprobe or shutil.which("ffprobe")
    try:
        vot = _find_tool("vot-cli")
    except VoiceoverError:
        vot = None
    try:
        mixer = _find_tool("ffmpeg")
    except VoiceoverError:
        mixer = None
    specs = [
        ("yt-dlp", True, ytdlp, "--version"),
        ("ffmpeg", True, ffmpeg, "-version"),
        ("ffprobe", True, ffprobe, "-version"),
        ("deno", False, _deno_path(), "--version"),
        ("vot-cli", False, vot, "--version"),
    ]
    if mixer != ffmpeg:
        specs.append(("ffmpeg (voice-over)", False, mixer, "-version"))
    return [
        Check(name, required, path, _version(path, flag))
        for name, required, path, flag in specs
    ]


def _show_checks(console: Console, checks: list[Check]) -> None:
    table = Table("Component", "Use", "Status", "Version")
    table.add_column("Executable", overflow="fold", ratio=2)
    for check in checks:
        table.add_row(
            check.name, "required" if check.required else "optional",
            check.status, check.version or "—", check.path or "—",
        )
    console.print(table, markup=False)
    ready = sum(check.version is not None for check in checks)
    console.print(f"Ready: {ready}/{len(checks)} components.")


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env.pop(TOKEN_ENV, None)
    return env


def _version(path: str | None, flag: str) -> str | None:
    if path is None:
        return None
    try:
        proc = subprocess.run(
            [path, flag], stdin=subprocess.DEVNULL, capture_output=True, text=True,
            errors="replace", timeout=10, env=_env(), check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = (proc.stdout or proc.stderr).strip().splitlines()
    if proc.returncode != 0 or not lines:
        return None
    return " ".join(lines[0].split()[:3]) if flag == "-version" else lines[0]


def _install_ffmpeg() -> None:
    apt = shutil.which("apt-get")
    if sys.platform != "linux" or not apt:
        raise InstallError("install FFmpeg and ffprobe with your system package manager")
    cmd = [apt, "install", "--no-upgrade", "ffmpeg"]
    if os.geteuid() != 0:
        sudo = shutil.which("sudo")
        if not sudo or not sys.stdin.isatty():
            raise InstallError("run sudo apt-get install ffmpeg in an interactive terminal")
        cmd.insert(0, sudo)
    if subprocess.run(cmd, env=_env(), check=False).returncode:
        raise InstallError("APT did not install FFmpeg; check the package manager output")


def _release(name: str) -> Release:
    arch = platform.machine().lower()
    if sys.platform != "linux" or arch not in {"x86_64", "amd64", "aarch64", "arm64"}:
        raise InstallError("automatic binary installation supports Linux x86-64 and ARM64")
    x64 = arch in {"x86_64", "amd64"}
    home = Path.home()
    if name == "yt-dlp":
        asset = "yt-dlp_linux" if x64 else "yt-dlp_linux_aarch64"
        return Release("yt-dlp/yt-dlp-nightly-builds", asset, home / ".local/bin/yt-dlp")
    if name == "deno":
        cpu = "x86_64" if x64 else "aarch64"
        return Release("denoland/deno", f"deno-{cpu}-unknown-linux-gnu.zip",
                       home / ".deno/bin/deno", "deno")
    if name == "vot-cli":
        member = "vot-linux-x64" if x64 else "vot-linux-arm64"
        return Release("FOSWLY/vot-cli", f"{member}.tar.gz", home / ".local/bin/vot-cli", member)
    raise InstallError("unknown dependency")


def _install_named_release(name: str) -> None:
    _install_release(_release(name))


def _install_release(release: Release) -> None:
    destination = release.destination
    if os.path.lexists(destination):
        raise InstallError(f"refusing to overwrite {destination}")
    api_url = f"https://api.github.com/repos/{release.repo}/releases/latest"
    metadata = requests.get(api_url, timeout=15)
    metadata.raise_for_status()
    data = metadata.json()
    if not isinstance(data, dict) or not isinstance(data.get("assets"), list):
        raise InstallError("invalid official release metadata")
    tag = data.get("tag_name")
    asset = next((
        a for a in data["assets"] if isinstance(a, dict) and a.get("name") == release.asset
    ), {})
    digest, size = asset.get("digest"), asset.get("size")
    if (
        not isinstance(tag, str) or not re.fullmatch(r"[A-Za-z0-9._-]+", tag)
        or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        or type(size) is not int or not 0 < size <= _ASSET_LIMIT
    ):
        raise InstallError("official release asset or SHA-256 digest unavailable")
    tag_path = quote(tag, safe="")
    url = f"https://github.com/{release.repo}/releases/download/{tag_path}/{release.asset}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".vk-uploader-", dir=destination.parent) as temp:
        work = Path(temp)
        archive = work / release.asset
        _download_asset(url, archive, size, digest)
        executable = _extract_binary(release, archive, work / "executable")
        executable.chmod(0o755)
        if _version(str(executable), "--version") is None:
            raise InstallError("downloaded binary did not pass its version check")
        # Atomic publication without replacing a file created by another process.
        os.link(executable, destination)


def _download_asset(url: str, archive: Path, size: int, digest: str) -> None:
    sha = hashlib.sha256()
    received = 0
    with requests.get(url, timeout=(10, 30), stream=True) as response, archive.open("wb") as file:
        response.raise_for_status()
        for chunk in response.iter_content(chunk_size=1024**2):
            received += len(chunk)
            if received > size:
                raise InstallError("download exceeds the published asset size")
            sha.update(chunk)
            file.write(chunk)
    if received != size or f"sha256:{sha.hexdigest()}" != digest:
        raise InstallError("download failed the size or SHA-256 check")


def _extract_binary(release: Release, archive: Path, output: Path) -> Path:
    member = release.member
    if member is None:
        return archive
    if release.asset.endswith(".zip"):
        with zipfile.ZipFile(archive) as bundle:
            try:
                info = bundle.getinfo(member)
            except KeyError:
                raise InstallError("executable is missing in ZIP archive") from None
            if not 0 < info.file_size <= _BINARY_LIMIT:
                raise InstallError("unexpected ZIP member size")
            with bundle.open(info) as source, output.open("wb") as target:
                shutil.copyfileobj(source, target)
    else:
        with tarfile.open(archive, "r:gz") as tar:
            try:
                entry = tar.getmember(member)
            except KeyError:
                raise InstallError("executable is missing in tar archive") from None
            if not entry.isfile() or not 0 < entry.size <= _BINARY_LIMIT:
                raise InstallError("unexpected tar member type or size")
            tar_member = tar.extractfile(entry)
            if tar_member is None:
                raise InstallError("executable is missing in tar archive")
            with tar_member, output.open("wb") as target:
                shutil.copyfileobj(tar_member, target)
    return output