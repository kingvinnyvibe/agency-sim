"""Stores platform credentials on this machine, outside the project folder.

Uses the OS keychain through `keyring` when it is installed and working. Otherwise falls back to
~/.agency_sim/credentials.json with owner-only permissions (0600). Credentials are never written to
the database, to logs, or returned by the web API.
"""

import json
import os
import threading

from . import config

_lock = threading.Lock()
SERVICE = "agency-sim"


def _keyring():
    try:
        import keyring
        from keyring.backends import fail
        if isinstance(keyring.get_keyring(), fail.Keyring):
            return None
        return keyring
    except Exception:
        return None


def _file():
    return config.SECRETS_DIR / "credentials.json"


def _read_file() -> dict:
    try:
        return json.loads(_file().read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _write_file(data: dict):
    config.SECRETS_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(config.SECRETS_DIR, 0o700)
    f = _file()
    fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(f, 0o600)


def backend_name() -> str:
    return "OS keychain" if _keyring() else f"file {_file()} (permissions 0600)"


def save(account_id: int, secret: dict):
    with _lock:
        kr = _keyring()
        if kr:
            kr.set_password(SERVICE, f"account-{account_id}", json.dumps(secret))
        else:
            data = _read_file()
            data[f"account-{account_id}"] = secret
            _write_file(data)


def load(account_id: int) -> dict | None:
    kr = _keyring()
    if kr:
        v = kr.get_password(SERVICE, f"account-{account_id}")
        return json.loads(v) if v else None
    return _read_file().get(f"account-{account_id}")


def delete(account_id: int):
    with _lock:
        kr = _keyring()
        if kr:
            try:
                kr.delete_password(SERVICE, f"account-{account_id}")
            except Exception:
                pass
        else:
            data = _read_file()
            data.pop(f"account-{account_id}", None)
            _write_file(data)
