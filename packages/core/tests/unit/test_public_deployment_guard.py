"""The fail-closed guard on OE_PUBLIC_DEPLOYMENT.

An internet-reachable instance with no BACKEND_SHARED_SECRET serves an
unauthenticated API. Deployments declare themselves public by setting
OE_PUBLIC_DEPLOYMENT, and create_app() then refuses to boot without the secret
rather than logging a warning and carrying on.
"""

from __future__ import annotations

import pytest

from fastapi.testclient import TestClient

from openexecutive.api.main import _cors_origins, _is_public_deployment, create_app


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OE_PUBLIC_DEPLOYMENT", raising=False)
    monkeypatch.delenv("BACKEND_SHARED_SECRET", raising=False)
    monkeypatch.delenv("BACKEND_ALLOWED_ORIGINS", raising=False)


def test_public_deployment_without_secret_refuses_to_boot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OE_PUBLIC_DEPLOYMENT", "1")

    with pytest.raises(RuntimeError, match="BACKEND_SHARED_SECRET is required"):
        create_app()


def test_public_deployment_with_secret_boots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OE_PUBLIC_DEPLOYMENT", "1")
    monkeypatch.setenv("BACKEND_SHARED_SECRET", "s" * 32)

    assert create_app() is not None


def test_local_dev_without_secret_still_boots() -> None:
    """The unset default stays permissive — `make dev` must keep working."""
    assert create_app() is not None


@pytest.mark.parametrize("value", ["", "0", "false", "FALSE", "no", "off", "  "])
def test_falsey_values_do_not_arm_the_guard(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("OE_PUBLIC_DEPLOYMENT", value)

    assert _is_public_deployment() is False
    assert create_app() is not None


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", "production"])
def test_truthy_and_unrecognised_values_arm_the_guard(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """An unrecognised value must arm the guard, not silently skip it — for a
    fail-closed check the safe default is to require the secret."""
    monkeypatch.setenv("OE_PUBLIC_DEPLOYMENT", value)

    assert _is_public_deployment() is True
    with pytest.raises(RuntimeError, match="BACKEND_SHARED_SECRET is required"):
        create_app()


def test_local_dev_allows_the_dev_ui_origin() -> None:
    assert _cors_origins() == ["http://localhost:3000", "http://127.0.0.1:3000"]


def test_public_deployment_drops_localhost_origins(monkeypatch: pytest.MonkeyPatch) -> None:
    """Credentialed CORS for localhost on a public instance would let whatever
    a visitor runs on localhost:3000 read the API's answers."""
    monkeypatch.setenv("OE_PUBLIC_DEPLOYMENT", "1")
    monkeypatch.setenv("BACKEND_SHARED_SECRET", "s" * 32)
    monkeypatch.setenv("BACKEND_ALLOWED_ORIGINS", "https://exec.example.com, ,https://exec.other.com")

    assert _cors_origins() == ["https://exec.example.com", "https://exec.other.com"]

    client = TestClient(create_app())
    preflight = {"Access-Control-Request-Method": "GET"}
    refused = client.options("/health", headers={"Origin": "http://localhost:3000", **preflight})
    assert "access-control-allow-origin" not in refused.headers
    allowed = client.options("/health", headers={"Origin": "https://exec.example.com", **preflight})
    assert allowed.headers["access-control-allow-origin"] == "https://exec.example.com"
    assert allowed.headers["access-control-allow-credentials"] == "true"


async def _raw_asgi_status(
    app,
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    body: bytes = b"",
) -> int:
    sent: list[dict] = []
    body_sent = False

    async def receive() -> dict:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message: dict) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8000),
    }
    await app(scope, receive, send)
    return next(m["status"] for m in sent if m["type"] == "http.response.start")


@pytest.mark.asyncio
async def test_shared_secret_gate_rejects_non_ascii_api_key_with_401(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Non-ASCII latin-1 bytes in X-API-Key must return 401 rather than TypeError/500."""
    monkeypatch.setenv("BACKEND_SHARED_SECRET", "s" * 32)
    monkeypatch.delenv("OE_LOCAL_LOGIN", raising=False)
    app = create_app()
    status = await _raw_asgi_status(
        app,
        "GET",
        "/api/version",
        [(b"host", b"127.0.0.1:8000"), (b"x-api-key", b"caf\xe9")],
    )
    assert status == 401


@pytest.mark.asyncio
async def test_local_login_gate_rejects_duplicate_host_and_sec_fetch_site(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Duplicate Host or Sec-Fetch-Site headers must not bypass _local_login_gate."""
    monkeypatch.setenv("OE_LOCAL_LOGIN", "1")
    app = create_app()
    dup_host = await _raw_asgi_status(
        app,
        "GET",
        "/health",
        [(b"host", b"127.0.0.1:8000"), (b"host", b"evil.example")],
    )
    assert dup_host == 403

    dup_fetch_site = await _raw_asgi_status(
        app,
        "POST",
        "/health",
        [
            (b"host", b"127.0.0.1:8000"),
            (b"sec-fetch-site", b"same-origin"),
            (b"sec-fetch-site", b"cross-site"),
        ],
    )
    assert dup_fetch_site == 403
