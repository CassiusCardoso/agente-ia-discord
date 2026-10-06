import asyncio
import hashlib
import hmac
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from src.bot import github_routes as gr
from src.core import dashboard_auth
from src.integrations.github.broker import broker
from src.integrations.github.store import GitHubStore

SECRET = "segredo"
PUSH = json.dumps({"ref": "refs/heads/main", "commits": [{"message": "x"}],
                   "repository": {"name": "api"}, "sender": {"login": "c"}}).encode()


@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setattr(gr.settings, "github_webhook_secret", SECRET)
    monkeypatch.setattr(dashboard_auth.settings, "dashboard_signing_key", "chave")
    (tmp_path / "index.html").write_text("<h1>dash</h1>")
    monkeypatch.setattr(gr, "STATIC_DIR", tmp_path)
    store = GitHubStore(str(tmp_path / "gh.db"))
    monkeypatch.setattr(gr, "get_store", lambda: store)
    return store


def run_with_client(scenario):
    async def main():
        app = web.Application()
        gr.register_github_routes(app)
        async with TestClient(TestServer(app)) as client:
            await scenario(client)
    asyncio.run(main())


def signed(body: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()


def test_webhook_assinatura_e_dedupe(store):
    async def scenario(c):
        h = {"X-GitHub-Event": "push", "X-GitHub-Delivery": "d1"}
        assert (await c.post("/webhooks/github", data=PUSH, headers=h)).status == 401
        bad = {**h, "X-Hub-Signature-256": "sha256=00"}
        assert (await c.post("/webhooks/github", data=PUSH, headers=bad)).status == 401

        ok = {**h, "X-Hub-Signature-256": signed(PUSH)}
        first = await c.post("/webhooks/github", data=PUSH, headers=ok)
        assert first.status == 202 and (await first.json())["stored"] is True
        again = await c.post("/webhooks/github", data=PUSH, headers=ok)
        assert (await again.json())["stored"] is False

        ping = {"X-GitHub-Event": "ping", "X-Hub-Signature-256": signed(b"{}")}
        assert (await c.post("/webhooks/github", data=b"{}", headers=ping)).status == 200

    run_with_client(scenario)
    assert len(store.events()) == 1


def test_dashboard_token_cookie_e_api(store):
    async def scenario(c):
        assert (await c.get("/github")).status == 401
        assert (await c.get("/github?t=lixo")).status == 401
        assert (await c.get("/api/github/summary")).status == 401

        token = dashboard_auth.sign("1", 60)
        resp = await c.get(f"/github?t={token}", allow_redirects=False)
        assert resp.status == 302 and resp.headers["Location"] == "/github"
        assert resp.cookies["gh_dash"].value == token

        assert "dash" in await (await c.get("/github")).text()
        summary = await (await c.get("/api/github/summary?window=7d")).json()
        assert summary["window"] == "7d" and "kpis" in summary
        assert (await (await c.get("/api/github/events")).json())["events"] == []
        assert (await c.get("/github/static/index.html")).status == 200
        assert (await c.get("/github/static/..%2Fgithub_routes.py")).status == 404

    run_with_client(scenario)


def test_stream_requer_cookie_e_entrega_eventos(store):
    async def scenario(c):
        assert (await c.get("/github/stream")).status == 401
        resp = await c.get("/github/stream", cookies={"gh_dash": dashboard_auth.sign("1", 60)})
        assert resp.headers["Content-Type"].startswith("text/event-stream")
        while not broker._queues:
            await asyncio.sleep(0.01)
        broker.publish({"id": 5, "type": "push"})
        chunk = await asyncio.wait_for(resp.content.readuntil(b"\n\n"), 2)
        assert chunk.startswith(b"id: 5\nevent: gh\n")
        resp.close()

    run_with_client(scenario)


def test_api_day(store, monkeypatch):
    monkeypatch.setattr(gr.settings, "github_owner", "acme")
    monkeypatch.setattr(gr.settings, "github_owner_type", "user")

    async def scenario(c):
        assert (await c.get("/api/github/day")).status == 401
        cookies = {"gh_dash": dashboard_auth.sign("1", 60)}
        assert (await c.get("/api/github/day?date=ontem", cookies=cookies)).status == 400

        today = await (await c.get("/api/github/day", cookies=cookies)).json()
        assert today["is_today"] is True and today["owner"] == "acme"
        assert set(today) >= {"date", "totals", "members", "inactive", "events"}
        assert today["totals"]["commits"] == 0 and today["inactive"] == []

        past = await (await c.get("/api/github/day?date=2020-01-02", cookies=cookies)).json()
        assert past["date"] == "2020-01-02" and past["is_today"] is False

    run_with_client(scenario)
