"""Yandex OAuth validation, hidden setup, and safe fallback."""

from __future__ import annotations

from io import StringIO
from stat import S_IMODE

import pytest
import requests
from rich.console import Console

from vk_uploader.config import ConfigFile
from vk_uploader.yandex_auth import TOKEN_ENV, _parse_token, _verify_token, ensure_yandex_token


@pytest.mark.parametrize(
    ("status", "data", "expected"),
    [(200, {"id": "123"}, True), (401, {}, False), (403, {}, False),
     (429, {}, None), (500, {}, None), (302, {}, None), (200, {}, None)],
)
def test_yandex_verifies_via_user_info(mocker, status, data, expected):
    get = mocker.patch("vk_uploader.yandex_auth.requests.get")
    get.return_value.status_code = status
    get.return_value.json.return_value = data
    assert _verify_token("test-only") is expected
    get.assert_called_once_with(
        "https://login.yandex.ru/info", params={"format": "json"},
        headers={"Authorization": "OAuth test-only"}, timeout=10, allow_redirects=False,
    )


def test_network_failure_does_not_confirm_or_reject(mocker):
    mocker.patch("vk_uploader.yandex_auth.requests.get", side_effect=requests.Timeout)
    assert _verify_token("test-only") is None


@pytest.mark.parametrize(
    ("value", "expected"),
    [("y0_test-token", "y0_test-token"),
     ("https://oauth.yandex.ru/verification_code#access_token=y0_test&expires_in=3600", "y0_test"),
     ("https://other.invalid/#access_token=y0_test", ""),
     ("https://oauth.yandex.ru/verification_code#error=access_denied", ""),
     ("token\nextra", "")],
)
def test_parse_token(value, expected):
    assert _parse_token(value) == expected


def test_interactive_flow_saves_valid_token_beside_vk_without_displaying_it(
    mocker, monkeypatch, tmp_path,
):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    file = ConfigFile(config_dir=str(tmp_path))
    cfg = file.load()
    cfg.vk.access_token = "stored-vk-token"
    file.save(cfg)
    token = "y0_test-only-do-not-display"
    mocker.patch("vk_uploader.yandex_auth.sys.stdin.isatty", return_value=True)
    prompt = mocker.patch("vk_uploader.yandex_auth.getpass.getpass", return_value=token)
    verify = mocker.patch("vk_uploader.yandex_auth._verify_token", return_value=True)
    out = StringIO()
    console = Console(file=out)
    assert ensure_yandex_token(console, file, "") == token
    assert "oauth.yandex.ru/authorize?" in out.getvalue()
    assert token not in out.getvalue()
    verify.assert_called_once_with(token)
    prompt.assert_called_once()
    saved = file.load()
    assert saved.vk.access_token == "stored-vk-token"
    assert saved.yandex.oauth_token == token
    assert token not in repr(saved)
    assert S_IMODE(file.path.stat().st_mode) == 0o600


@pytest.mark.parametrize("interactive", [True, False])
def test_skip_or_noninteractive_falls_back_without_saving(
    mocker, monkeypatch, tmp_path, interactive,
):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    file = ConfigFile(config_dir=str(tmp_path))
    mocker.patch("vk_uploader.yandex_auth.sys.stdin.isatty", return_value=interactive)
    prompt = mocker.patch("vk_uploader.yandex_auth.getpass.getpass", return_value="")
    verify = mocker.patch("vk_uploader.yandex_auth._verify_token")
    out = StringIO()
    assert ensure_yandex_token(Console(file=out), file, "") == ""
    assert prompt.call_count == int(interactive)
    assert "regular voices" in out.getvalue()
    assert not file.path.exists()
    verify.assert_not_called()


def test_env_token_overrides_saved_without_persisting(mocker, monkeypatch, tmp_path):
    monkeypatch.setenv(TOKEN_ENV, "test-env-token")
    file = ConfigFile(config_dir=str(tmp_path))
    cfg = file.load()
    cfg.yandex.oauth_token = "test-saved-token"
    file.save(cfg)
    verify = mocker.patch("vk_uploader.yandex_auth._verify_token", return_value=True)
    prompt = mocker.patch("vk_uploader.yandex_auth.getpass.getpass")
    assert ensure_yandex_token(Console(file=StringIO()), file, cfg.yandex.oauth_token) == (
        "test-env-token"
    )
    verify.assert_called_once_with("test-env-token")
    prompt.assert_not_called()
    assert file.load().yandex.oauth_token == "test-saved-token"


def test_rejected_new_token_never_overwrites_saved_token(mocker, monkeypatch, tmp_path):
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    file = ConfigFile(config_dir=str(tmp_path))
    cfg = file.load()
    cfg.yandex.oauth_token = "test-saved-token"
    file.save(cfg)
    mocker.patch("vk_uploader.yandex_auth.sys.stdin.isatty", return_value=True)
    mocker.patch("vk_uploader.yandex_auth.getpass.getpass", return_value="bad-token")
    mocker.patch("vk_uploader.yandex_auth._verify_token", return_value=False)
    out = StringIO()
    assert ensure_yandex_token(Console(file=out), file, cfg.yandex.oauth_token) == ""
    assert "bad-token" not in out.getvalue()
    assert "regular voices" in out.getvalue()
    assert file.load().yandex.oauth_token == "test-saved-token"