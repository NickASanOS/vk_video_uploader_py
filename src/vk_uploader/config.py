"""Config file management: load/save ~/.config/vk_uploader/config.yaml."""

from __future__ import annotations

import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

import yaml

from vk_uploader.models import (
    AppConfig,
    ConfigError,
    DefaultsConfig,
    DownloadConfig,
    UsageError,
    VkConfig,
    YandexConfig,
    parse_bool,
    parse_ozvuchka_type,
)

CONFIG_DIR = "~/.config/vk_uploader"
CONFIG_FILENAME = "config.yaml"


class ConfigFile:
    """Loads and saves config from ~/.config/vk_uploader/config.yaml."""

    def __init__(self, config_dir: str = CONFIG_DIR, filename: str = CONFIG_FILENAME):
        self._dir = Path(config_dir).expanduser()
        self._path = self._dir / filename

    @property
    def path(self) -> Path:
        return self._path

    def load(self) -> AppConfig:
        """Load config from YAML. Returns defaults if file does not exist."""
        if not self._path.exists():
            return AppConfig()

        try:
            data = yaml.safe_load(Path(self._path).read_text())
        except yaml.YAMLError:
            # Parser errors can contain YAML lines with secrets.
            raise ConfigError(f"Failed to parse config file: {self._path}") from None

        if data is None:
            return AppConfig()

        if not isinstance(data, dict):
            raise ConfigError(f"Config must be a YAML mapping, got: {type(data).__name__}")

        return self._dict_to_config(data)

    def save(self, config: AppConfig) -> None:
        """Save config to YAML. Creates parent directories if needed."""
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)

        data: dict[str, Any] = {
            "vk": {
                "access_token": config.vk.access_token,
                "group_id": config.vk.group_id,
                "app_id": config.vk.app_id,
            },
            "defaults": {
                "publish_delay_hours": config.defaults.publish_delay_hours,
                "thumbnail": config.defaults.thumbnail,
                "wallpost": config.defaults.wallpost,
                "translation": config.defaults.translation,
                "subtitles": config.defaults.subtitles,
                "ozvuchka": config.defaults.ozvuchka,
                "ozvuchka_type": config.defaults.ozvuchka_type,
                "lang": config.defaults.lang,
                "cookies_from_browser": config.defaults.cookies_from_browser,
                "cleanup_after_upload": config.defaults.cleanup_after_upload,
            },
            "download": {
                "output_dir": config.download.output_dir,
                "video_format": config.download.video_format,
            },
        }
        # Only write optional fields if they have values.
        if config.yandex.oauth_token:
            data["yandex"] = {"oauth_token": config.yandex.oauth_token}
        if config.vk.expires_at:
            data["vk"]["expires_at"] = config.vk.expires_at
        if config.vk.user_id:
            data["vk"]["user_id"] = config.vk.user_id

        # Write tokens to a private 0600 file from the start, then replace atomically.
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=self._dir, prefix=".config-", delete=False
        ) as file:
            tmp = Path(file.name)
            try:
                yaml.safe_dump(data, file, allow_unicode=True, sort_keys=False)
                file.close()
                tmp.replace(self._path)
            finally:
                tmp.unlink(missing_ok=True)

    def resolve_output_dir(self, config: AppConfig) -> Path:
        """Expand ~ in output_dir and return as Path."""
        return normalize_path(config.download.output_dir)

    def _dict_to_config(self, data: dict[str, Any]) -> AppConfig:
        vk_data = _config_section(data, "vk")
        defaults_data = _config_section(data, "defaults")
        download_data = _config_section(data, "download")
        yandex_data = _config_section(data, "yandex")

        vk = VkConfig(
            access_token=str(vk_data.get("access_token") or ""),
            group_id=str(vk_data.get("group_id") or ""),
            app_id=str(vk_data.get("app_id") or ""),
            expires_at=vk_data.get("expires_at"),
            user_id=vk_data.get("user_id"),
        )
        try:
            d = defaults_data
            defaults = DefaultsConfig(
                publish_delay_hours=int(d.get("publish_delay_hours", 24)),
                thumbnail=parse_bool(d.get("thumbnail", True), "defaults.thumbnail"),
                wallpost=parse_bool(d.get("wallpost", False), "defaults.wallpost"),
                translation=parse_bool(d.get("translation", False), "defaults.translation"),
                subtitles=parse_bool(d.get("subtitles", False), "defaults.subtitles"),
                ozvuchka=parse_bool(d.get("ozvuchka", False), "defaults.ozvuchka"),
                ozvuchka_type=parse_ozvuchka_type(d.get("ozvuchka_type", "lovely")),
                lang=str(d.get("lang", "")),
                cookies_from_browser=str(d.get("cookies_from_browser", "")),
                cleanup_after_upload=parse_bool(
                    d.get("cleanup_after_upload", False), "defaults.cleanup_after_upload"
                ),
            )
        except UsageError as e:
            raise ConfigError(str(e)) from e
        except ValueError as e:
            raise ConfigError(
                f"Invalid value in config defaults: {e}"
            ) from e
        download = DownloadConfig(
            output_dir=normalize_config_path(str(download_data.get("output_dir", "~/Downloads"))),
            video_format=str(
                download_data.get("video_format", DownloadConfig().video_format)
            ),
        )
        yandex = YandexConfig(oauth_token=str(yandex_data.get("oauth_token") or ""))
        return AppConfig(vk=vk, defaults=defaults, download=download, yandex=yandex)


def _config_section(data: dict[str, Any], name: str) -> dict[str, Any]:
    section = data.get(name, {})
    if section is None:
        return {}
    if not isinstance(section, Mapping):
        raise ConfigError(
            f"Config section {name!r} must be a mapping, got: {type(section).__name__}"
        )
    return dict(section)


def normalize_config_path(value: str) -> str:
    """Normalize path values while preserving config-friendly notation."""
    raw_value = value.strip()
    parsed = urlparse(raw_value)
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return raw_value


def normalize_path(value: str) -> Path:
    """Normalize user-provided filesystem paths."""
    return Path(normalize_config_path(value)).expanduser()