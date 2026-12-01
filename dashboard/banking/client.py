"""Enable Banking API client: account information only (no payment endpoints exist here).

Every request carries a fresh RS256 JWT signed with the application's private key. Response bodies hold bank
data, so they are never logged; errors keep only the vendor error code.
"""

import logging
import stat
import time
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import jwt

logger = logging.getLogger(__name__)
# httpx logs every request URL at INFO, and those carry account uids and continuation keys.
logging.getLogger("httpx").setLevel(logging.WARNING)

DEFAULT_BASE_URL = "https://api.enablebanking.com"
TOKEN_TTL_SECONDS = 3600  # the API accepts up to 86400
MAX_TOKEN_TTL_SECONDS = 86400

EXPIRED_SESSION = "EXPIRED_SESSION"
CLOSED_SESSION = "CLOSED_SESSION"
REVOKED_SESSION = "REVOKED_SESSION"
ASPSP_RATE_LIMIT_EXCEEDED = "ASPSP_RATE_LIMIT_EXCEEDED"
PSU_HEADER_NOT_PROVIDED = "PSU_HEADER_NOT_PROVIDED"
WRONG_TRANSACTIONS_PERIOD = "WRONG_TRANSACTIONS_PERIOD"
NETWORK_ERROR = "NETWORK_ERROR"
SESSION_ERRORS = frozenset({EXPIRED_SESSION, CLOSED_SESSION, REVOKED_SESSION})


class BankingError(Exception):
    """A failed call. `code` is the vendor `error` field, or a local code such as NETWORK_ERROR."""

    def __init__(self, code: str, status_code: int | None = None) -> None:
        super().__init__(code if status_code is None else f"{code} (HTTP {status_code})")
        self.code = code
        self.status_code = status_code


class SessionInvalidError(BankingError):
    """The session expired, was closed or revoked: the user must authorise again."""


class RateLimitError(BankingError):
    """The bank refuses more unattended fetches today; retry after about six hours."""


class BankingConfigError(BankingError):
    """The application id or private key is missing or unreadable."""


def _error_for(code: str, status_code: int | None) -> BankingError:
    if code in SESSION_ERRORS:
        return SessionInvalidError(code, status_code)
    if code == ASPSP_RATE_LIMIT_EXCEEDED or status_code == 429:
        return RateLimitError(code, status_code)
    return BankingError(code, status_code)


_warned_keys: set[str] = set()


def key_permissions_ok(key_path: Path) -> bool:
    """True when only the owner can read the key (0600 or stricter). Warns once per path otherwise."""
    mode = stat.S_IMODE(key_path.stat().st_mode)
    if mode & 0o077 == 0:
        return True
    if str(key_path) not in _warned_keys:
        _warned_keys.add(str(key_path))
        logger.warning("The Enable Banking key file is readable by other users (mode %o); run chmod 600 on it", mode)
    return False


class EnableBankingClient:
    def __init__(
        self,
        app_id: str,
        key_path: Path,
        base_url: str = DEFAULT_BASE_URL,
        transport: httpx.BaseTransport | None = None,
        token_ttl: int = TOKEN_TTL_SECONDS,
    ) -> None:
        if not app_id or not str(key_path):
            raise BankingConfigError("NOT_CONFIGURED")
        if not 0 < token_ttl <= MAX_TOKEN_TTL_SECONDS:
            raise ValueError("token_ttl must be between 1 and 86400 seconds")
        self.app_id = app_id
        self.key_path = Path(key_path)
        self.token_ttl = token_ttl
        self.request_count = 0  # every request, so callers can charge the bank's daily budget
        self._private_key: bytes | None = None
        self._http = httpx.Client(base_url=base_url, transport=transport, timeout=30.0)

    # ------------------------------------------------------------------ auth
    def _key(self) -> bytes:
        if self._private_key is None:
            try:
                key_permissions_ok(self.key_path)
                self._private_key = self.key_path.read_bytes()
            except OSError as exc:
                raise BankingConfigError("KEY_UNREADABLE") from exc
        return self._private_key

    def make_token(self, now: float | None = None) -> str:
        issued = int(time.time() if now is None else now)
        payload = {
            "iss": "enablebanking.com",
            "aud": "api.enablebanking.com",
            "iat": issued,
            "exp": issued + self.token_ttl,
        }
        return jwt.encode(payload, self._key(), algorithm="RS256", headers={"kid": self.app_id})

    # ------------------------------------------------------------------ transport
    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
        psu_headers: dict[str, str] | None = None,
    ) -> Any:
        headers = {"Authorization": f"Bearer {self.make_token()}", **(psu_headers or {})}
        clean_params = {k: v for k, v in (params or {}).items() if v is not None}
        self.request_count += 1
        try:
            response = self._http.request(method, path, params=clean_params, json=json, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("Enable Banking request failed before a response (%s)", type(exc).__name__)
            raise BankingError(NETWORK_ERROR) from exc
        if response.status_code >= 400:
            code = f"HTTP_{response.status_code}"
            try:
                body = response.json()
                if isinstance(body, dict) and body.get("error"):
                    code = str(body["error"])
            except ValueError:
                pass
            logger.warning("Enable Banking answered %s with %s", response.status_code, code)
            raise _error_for(code, response.status_code)
        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    # ------------------------------------------------------------------ endpoints
    def list_aspsps(self, country: str = "ES") -> list[dict]:
        return self._request("GET", "/aspsps", params={"country": country}).get("aspsps", [])

    def start_authorization(
        self,
        *,
        aspsp_name: str,
        country: str,
        redirect_url: str,
        state: str,
        valid_until: datetime,
        psu_type: str = "personal",
        language: str = "es",
    ) -> dict:
        body = {
            "access": {"valid_until": valid_until.isoformat()},
            "aspsp": {"name": aspsp_name, "country": country},
            "state": state,
            "redirect_url": redirect_url,
            "psu_type": psu_type,
            "language": language,
        }
        return self._request("POST", "/auth", json=body)

    def create_session(self, code: str) -> dict:
        return self._request("POST", "/sessions", json={"code": code})

    def get_session(self, session_id: str) -> dict:
        return self._request("GET", f"/sessions/{session_id}")

    def delete_session(self, session_id: str) -> None:
        self._request("DELETE", f"/sessions/{session_id}")

    def get_balances(self, account_uid: str, psu_headers: dict | None = None) -> dict:
        return self._request("GET", f"/accounts/{account_uid}/balances", psu_headers=psu_headers)

    def get_transactions(
        self,
        account_uid: str,
        *,
        date_from: str | None = None,
        date_to: str | None = None,
        strategy: str = "default",
        continuation_key: str | None = None,
        psu_headers: dict | None = None,
    ) -> dict:
        params = {
            "date_from": date_from,
            "date_to": date_to,
            "strategy": strategy,
            "continuation_key": continuation_key,
        }
        return self._request("GET", f"/accounts/{account_uid}/transactions", params=params, psu_headers=psu_headers)

    def iter_transactions(self, account_uid: str, **kwargs) -> Iterator[dict]:
        """Every transaction of every page. An empty page that still carries a key means "keep going"."""
        kwargs.pop("continuation_key", None)
        key: str | None = None
        while True:
            page = self.get_transactions(account_uid, continuation_key=key, **kwargs)
            yield from page.get("transactions") or []
            key = page.get("continuation_key")
            if not key:
                return

    def close(self) -> None:
        self._http.close()


def is_configured() -> bool:
    from dashboard.config import settings

    return bool(settings.enable_banking_app_id and settings.enable_banking_key_path)


def client_from_settings() -> EnableBankingClient:
    """The client for the configured application; BankingConfigError when the settings are empty."""
    from dashboard.config import settings

    if not is_configured():
        raise BankingConfigError("NOT_CONFIGURED")
    return EnableBankingClient(settings.enable_banking_app_id, Path(settings.enable_banking_key_path).expanduser())
