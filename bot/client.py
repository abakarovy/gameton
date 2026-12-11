"""HTTP client for the DatsEscape server.

Auth is the team token in the X-Auth-Token header. The token is read from the
environment or a local .env file and is never written to logs.
"""

from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_dotenv(path: Path | None = None) -> None:
    env_path = path or (ROOT / ".env")
    if not env_path.is_file():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def load_token() -> str:
    load_dotenv()
    token = os.environ.get("DATS_TOKEN") or os.environ.get("X_AUTH_TOKEN") or ""
    token = token.strip()
    if token:
        return token
    file_var = os.environ.get("DATS_TOKEN_FILE", "").strip()
    if file_var:
        return Path(file_var).read_text(encoding="utf-8").strip()
    return ""


class GameClient:
    def __init__(self, base_url: str, token: str, log_path: Path | None = None) -> None:
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"bad base url: {base_url}")
        self.base_url = base_url.rstrip("/")
        self.scheme = parsed.scheme
        self.host = parsed.hostname
        self.port = parsed.port or (443 if parsed.scheme == "https" else 80)
        self.token = token
        self.log_path = log_path
        self._conn: HTTPConnection | None = None
        self._last_request = 0.0
        self._cooldown_until = 0.0
        # Two calls per 1.5s turn is enough. A third poll is what trips the 3/s cap.
        # 0.45s still leaves the sustained rate at ~1.3 req/s, and the move gets posted
        # 0.25s earlier in its turn, which is the difference between accepted and stale
        # when the test server answers slowly.
        self.min_interval = 0.45

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def get_arena(self) -> tuple[int, dict | list | None, str]:
        return self.request("GET", "/api/arena")

    def get_logs(self) -> tuple[int, dict | list | None, str]:
        return self.request("GET", "/api/logs")

    def get_rounds(self) -> tuple[int, dict | list | None, str]:
        return self.request("GET", "/api/rounds")

    def post_move(self, payload: dict) -> tuple[int, dict | list | None, str]:
        return self.request("POST", "/api/move", payload)

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict | list | None, str]:
        self._pace()
        raw = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        headers = {
            "Accept": "application/json",
            "X-Auth-Token": self.token,
            "Connection": "keep-alive",
        }
        if raw is not None:
            headers["Content-Type"] = "application/json"
        # POST is not retried: the server may have stored the command already,
        # and a second try comes back as "already submitted" and burns the rate limit.
        try:
            conn = self._connection()
            conn.request(method, path, body=raw, headers=headers)
            response = conn.getresponse()
            text = response.read().decode("utf-8", errors="replace")
            status = response.status
            data = _parse_json(text)
            self._log(method, path, status, body, data, text)
            if status == 429 or (isinstance(data, dict) and data.get("errCode") == 24):
                self.close()
                self._cooldown_until = time.monotonic() + 0.35
            return status, data, text
        except Exception as exc:  # noqa: BLE001 - surface transport errors to the caller
            self.close()
            self._log(method, path, 0, body, None, str(exc))
            return 0, None, str(exc)

    def _connection(self) -> HTTPConnection:
        if self._conn is not None:
            return self._conn
        if self.scheme == "https":
            self._conn = HTTPSConnection(self.host, self.port, timeout=8, context=ssl.create_default_context())
        else:
            self._conn = HTTPConnection(self.host, self.port, timeout=8)
        return self._conn

    def _pace(self) -> None:
        now = time.monotonic()
        wait = max(self.min_interval - (now - self._last_request), self._cooldown_until - now)
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def _log(self, method: str, path: str, status: int, body: dict | None, data, text: str) -> None:
        if self.log_path is None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        record = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "method": method,
            "path": path,
            "status": status,
            "request": body,
            "response": data if data is not None else text[:500],
        }
        line = json.dumps(record, ensure_ascii=False)
        if self.token:
            line = line.replace(self.token, "***")
        with self.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def _parse_json(text: str):
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def move_accepted(status: int, data) -> bool:
    if status != 200 or not isinstance(data, dict):
        return False
    if data.get("error"):
        return False
    errors = data.get("errors") or []
    return not errors


def error_message(status: int, data, text: str) -> str:
    if isinstance(data, dict):
        if data.get("error"):
            code = data.get("errCode", data.get("code"))
            return f"HTTP {status} errCode={code} {data.get('error')}"
        if data.get("errors"):
            return f"HTTP {status} code={data.get('code')} {data.get('errors')}"
    snippet = (text or "").strip().replace("\n", " ")[:240]
    return f"HTTP {status} {snippet}"
