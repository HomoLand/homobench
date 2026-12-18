"""Arena GitHub device login. Only submit reads the endpoint-scoped credential."""

import json
import math
import tempfile
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit


def api_endpoint(value: str) -> str:
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or any(c.isspace() or c == "\\" for c in value)):
        raise ValueError("Expected an HTTP(S) Arena base URL without credentials, query or fragment")
    return value.rstrip("/")


def _auth_path() -> Path:
    return Path.home() / ".homobench" / "auth.json"


def saved_token(endpoint: str) -> str | None:
    try:
        data = json.loads(_auth_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict) or data.get("endpoint") != endpoint:
        return None
    token = data.get("token")
    return token if isinstance(token, str) and token else None


def _save(data: dict) -> None:
    path = _auth_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # A new private inode also fixes permissions on any existing auth.json.
    stream = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(data, stream)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _post(endpoint: str, action: str, body: dict) -> dict:
    req = urllib.request.Request(f"{endpoint}/api/auth/device/{action}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as response:
        data = json.load(response)
    if not isinstance(data, dict):
        raise ValueError("Unexpected device authorization response")
    return data


def _seconds(value) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid device authorization timing")
    return value


def login(endpoint: str) -> str:
    endpoint = api_endpoint(endpoint)
    start = _post(endpoint, "start", {})
    if not all(isinstance(start.get(k), str) and start[k] for k in ("verification_uri", "user_code", "device_code")):
        raise ValueError("Missing GitHub device authorization fields")
    print(f"Open {start['verification_uri']} and enter {start['user_code']}", flush=True)
    deadline = time.monotonic() + _seconds(start.get("expires_in", 900))
    interval = max(1, _seconds(start.get("interval", 5)))
    while time.monotonic() + interval < deadline:
        time.sleep(interval)
        result = _post(endpoint, "poll", {"device_code": start["device_code"]})
        status = result.get("status") or result.get("error")
        if status in ("pending", "authorization_pending"):
            continue
        if status == "slow_down":
            interval = max(interval + 5, _seconds(result.get("interval", 0)))
            continue
        if result.get("error") or status == "error":
            raise ValueError("GitHub device authorization failed or was denied")
        user = result.get("user", result)
        if not isinstance(user, dict):
            raise ValueError("Invalid GitHub profile")
        token = result.get("token")
        name = user.get("github_login") or user.get("login")
        if not all(isinstance(v, str) and v.strip() for v in (token, name)):
            raise ValueError("GitHub device authorization failed or was denied")
        _save(dict(endpoint=endpoint, token=token, github_login=name,
                   github_avatar_url=user.get("github_avatar_url") or user.get("avatar_url", ""),
                   github_profile_url=user.get("github_profile_url") or user.get("profile_url")
                   or user.get("html_url") or f"https://github.com/{name}"))
        return name
    raise ValueError("GitHub device authorization expired; run login again")
