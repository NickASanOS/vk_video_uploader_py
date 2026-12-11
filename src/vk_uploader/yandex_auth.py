"""Optional Yandex OAuth setup for the lively voice-over mode."""

from __future__ import annotations

import getpass
import os
import re
import sys
import warnings
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from rich.console import Console

from vk_uploader.config import ConfigFile

TOKEN_ENV = "YANDEX_OAUTH_TOKEN"
# Same public OAuth client and redirect as the VOT extension.
_CLIENT_ID = "1666fbe22f3749c581002a4f97b2592d"
_CALLBACK = "https://oauth.yandex.ru/verification_code"
_AUTH_URL = "https://oauth.yandex.ru/authorize?" + urlencode({
    "response_type": "token", "client_id": _CLIENT_ID, "redirect_uri": _CALLBACK,
})
_USER_INFO_URL = "https://login.yandex.ru/info"
_TOKEN_PATTERN = re.compile(r"[A-Za-z0-9._~+/-]+={0,2}")


def _parse_token(value: str) -> str:
    value = value.strip()
    if value.startswith(_CALLBACK + "#"):
        params = parse_qs(urlsplit(value).fragment)
        candidates = params.get("access_token", [])
        value = candidates[0] if len(candidates) == 1 and "error" not in params else ""
    return value if _TOKEN_PATTERN.fullmatch(value) else ""


def _verify_token(token: str) -> bool | None:
    """Return True if accepted, False if rejected, and None if unverified."""
    try:
        response = requests.get(
            _USER_INFO_URL, params={"format": "json"},
            headers={"Authorization": f"OAuth {token}"},
            timeout=10, allow_redirects=False,
        )
        if response.status_code in (401, 403):
            return False
        if response.status_code != 200:
            return None
        profile = response.json()
        if isinstance(profile, dict) and profile.get("id") and profile.get("status") != "error":
            return True
    except (requests.RequestException, ValueError):
        pass  # Never include exceptions, request headers, or profile data in user output.
    return None


def ensure_yandex_token(console: Console, config_file: ConfigFile, saved_token: str) -> str:
    """Return a verified token for lovely mode, or opt out to regular voices."""
    env_token = os.environ.get(TOKEN_ENV, "").strip()
    # The environment is an override for this run only. Never write it to the YAML.
    for value in dict.fromkeys((env_token, saved_token)):
        if not value:
            continue
        token = _parse_token(value)
        verified = _verify_token(token) if token else False
        if verified is True:
            return token
        if verified is None:
            console.print(
                "[yellow]Could not verify the Yandex token; using regular voices.[/yellow]"
            )
            return ""
        console.print("[yellow]Yandex token rejected or invalid.[/yellow]")

    if not sys.stdin.isatty():
        console.print("[yellow]No valid Yandex token; using regular voices.[/yellow]")
        return ""

    console.print("To use lively voices, sign in to Yandex at:")
    console.print(_AUTH_URL, markup=False, soft_wrap=True)
    console.print(
        "Copy the access_token or the full redirected URL. Enter skips to regular voices."
    )
    try:
        with warnings.catch_warnings():
            # Never fall back to visible input if the terminal cannot hide it.
            warnings.simplefilter("error", getpass.GetPassWarning)
            pasted = getpass.getpass("Yandex OAuth token (hidden, Enter to skip): ").strip()
    except (EOFError, OSError, getpass.GetPassWarning):
        pasted = ""
    if pasted:
        token = _parse_token(pasted)
        verified = _verify_token(token) if token else False
        if verified is True:
            # Load from disk to keep per-run CLI overrides (including a VK token) out of YAML.
            saved = config_file.load()
            saved.yandex.oauth_token = token
            config_file.save(saved)
            console.print("[green]Yandex OAuth token verified and saved.[/green]")
            return token
        if verified is None:
            console.print("[yellow]Could not verify the Yandex token; it was not saved.[/yellow]")
        else:
            console.print("[yellow]Yandex token rejected or invalid; it was not saved.[/yellow]")
    console.print("[yellow]Using regular voices.[/yellow]")
    return ""