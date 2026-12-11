"""Synthetic Enable Banking API for tests: an httpx.MockTransport with scripted answers. No real data."""

import json
import os
from pathlib import Path

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

APP_ID = "00000000-test-app-0000-000000000000"
FAKE_HASH = "hash-account-one-0000000000000000"


def write_key(directory: Path, mode: int = 0o600) -> tuple[Path, rsa.RSAPublicKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = directory / f"{APP_ID}.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    os.chmod(path, mode)
    return path, key.public_key()


def tx(day: str, amount: str, indicator: str = "DBIT", ref: str | None = None, status: str = "BOOK", text: str = "Compra sintetica"):
    item = {
        "transaction_amount": {"currency": "EUR", "amount": amount},
        "credit_debit_indicator": indicator,
        "status": status,
        "booking_date": day,
        "value_date": day,
        "remittance_information": [text],
    }
    if ref:
        item["entry_reference"] = ref
    return item


class FakeBank:
    """Routes keyed by (method, path); each value is a list of responses served in order (the last repeats)."""

    def __init__(self) -> None:
        self.routes: dict[tuple[str, str], list[tuple[int, dict]]] = {}
        self.requests: list[httpx.Request] = []

    def on(self, method: str, path: str, *answers: tuple[int, dict]) -> "FakeBank":
        self.routes[(method, path)] = list(answers)
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        answers = self.routes.get((request.method, request.url.path))
        if not answers:
            return httpx.Response(404, json={"error": "NOT_FOUND"})
        status, body = answers.pop(0) if len(answers) > 1 else answers[0]
        return httpx.Response(status, json=body)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def calls(self, method: str, path: str) -> list[httpx.Request]:
        return [r for r in self.requests if r.method == method and r.url.path == path]


def session_answer(session_id: str = "sess-1", uid: str = "uid-1", identification_hash: str = FAKE_HASH) -> dict:
    return {
        "session_id": session_id,
        "aspsp": {"name": "Banco Sintetico", "country": "ES"},
        "access": {"valid_until": "2027-06-01T10:00:00+00:00"},
        "accounts": [
            {
                "uid": uid,
                "identification_hash": identification_hash,
                "identification_hashes": [identification_hash],
                "account_id": {"iban": "ES0000000000000000001234"},
                "name": "Cuenta sintetica",
                "currency": "EUR",
            }
        ],
    }


def json_body(request: httpx.Request) -> dict:
    return json.loads(request.content or b"{}")
