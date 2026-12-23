"""Secrets in data/, encrypted so that only this Windows account can read them."""
import json


def save(file, state):
    import win32crypt
    file.parent.mkdir(exist_ok=True)
    file.write_bytes(win32crypt.CryptProtectData(json.dumps(state).encode()))


def load(file):
    """The saved state, or None."""
    import win32crypt
    return json.loads(win32crypt.CryptUnprotectData(file.read_bytes())[1]) if file.exists() else None
