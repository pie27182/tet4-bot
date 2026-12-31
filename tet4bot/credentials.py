"""Per-account secrets in the user's private config directory (0600 files)."""

import os
import secrets
from pathlib import Path
from urllib.parse import quote

APP = "tet4-bot"


def config_root(root=None):
    if root is not None:
        return Path(root)
    configured = os.environ.get("TET4_BOT_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".config") / APP


def credential_path(host, account, root=None):
    return (config_root(root) / "credentials" / quote(host.strip().lower(), safe="")
            / quote(account.strip().lower(), safe=""))


def load_password(host, account, root=None):
    try:
        return credential_path(host, account, root).read_text("utf-8").strip() or None
    except OSError:
        return None


def save_password(host, account, password, root=None):
    path = credential_path(host, account, root)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(password + "\n")
        os.replace(temporary, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except BaseException:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise
    return path


def generate_password():
    return secrets.token_urlsafe(24)


def password_for(host, account, root=None):
    """Return (password, must_register, should_save).

    An explicit TET4_BOT_PASSWORD wins and is remembered after a successful login.
    Otherwise a saved secret is used, or a fresh account password is generated.
    """
    saved = load_password(host, account, root)
    provided = os.environ.get("TET4_BOT_PASSWORD")
    if provided:
        return provided, False, provided != saved
    if saved:
        return saved, False, False
    return generate_password(), True, True
