"""API keys live in the operating system's credential store (Windows Credential Manager) through
`keyring`. They are never written to config.yaml, the database, logs or exports."""

from __future__ import annotations

import keyring
from keyring.errors import KeyringError

SERVICE = "reddit-miner"


class KeyStoreError(Exception):
    """The credential store could not be used. The message is plain language."""


def _account(provider_id: str) -> str:
    return f"api-key:{provider_id}"


def get_key(provider_id: str) -> str | None:
    try:
        return keyring.get_password(SERVICE, _account(provider_id)) or None
    except KeyringError as exc:
        raise KeyStoreError("The Windows Credential Manager could not be read, so the API key "
                            "is not available.") from exc


def set_key(provider_id: str, key: str) -> None:
    key = (key or "").strip()
    if not key:
        raise KeyStoreError("The API key is empty.")
    try:
        keyring.set_password(SERVICE, _account(provider_id), key)
    except KeyringError as exc:
        raise KeyStoreError("The API key could not be saved in the Windows Credential "
                            "Manager.") from exc


def delete_key(provider_id: str) -> None:
    try:
        keyring.delete_password(SERVICE, _account(provider_id))
    except keyring.errors.PasswordDeleteError:
        pass
    except KeyringError as exc:
        raise KeyStoreError("The API key could not be removed from the Windows Credential "
                            "Manager.") from exc


def key_hint(key: str | None) -> str | None:
    """A masked form for display: only the last 4 characters."""
    if not key:
        return None
    return "•" * 8 + key[-4:] if len(key) > 8 else "•" * 8
