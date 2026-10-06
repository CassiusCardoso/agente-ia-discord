"""Rotas HTTP do GitHub Tracker: webhook, dashboard, API de resumo/eventos e stream SSE.

Acesso ao dashboard: `/github?t=TOKEN` (link assinado, gerado pelo /github no Discord)
troca o token por um cookie HttpOnly e redireciona para `/github`.
O webhook não usa cookie: é protegido pela assinatura HMAC.
"""

import asyncio
import json
import time
from datetime import date, datetime, time as dt_time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from aiohttp import web

from src.config import settings
from src.core import dashboard_auth
from src.integrations.github.broker import broker
from src.integrations.github.client import GitHubError, get_github_client
from src.integrations.github.store import get_store
from src.integrations.github.webhook import normalize, verify_signature

COOKIE = "gh_dash"
STATIC_DIR = (Path(__file__).parent / "static" / "github").resolve()
PING_SECONDS = 15
DAY_TZ = ZoneInfo("America/Sao_Paulo")

EXPIRED_HTML = """<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Link expirado</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#0A0E17;color:#e2e8f0;
font-family:system-ui,sans-serif;padding:16px;text-align:center}h1{font-size:1.25rem}p{color:#94a3b8}</style></head>
<body><main><h1>Link expirado</h1><p>Link expirado — abra /github no Discord</p></main></body></html>"""


def _authorized(request: web.Request) -> bool:
    return dashboard_auth.verify(request.cookies.get(COOKIE)) is not None


def _unauthorized_json() -> web.Response:
    return web.json_response({"error": "unauthorized"}, status=401)


def _int_param(request: web.Request, name: str):
    try:
        return int(request.query[name])
    except (KeyError, ValueError):
        return None


async def handle_webhook(request: web.Request) -> web.Response:
    body = await request.read()
    if not verify_signature(body, request.headers.get("X-Hub-Signature-256"), settings.github_webhook_secret):
        return web.json_response({"error": "invalid signature"}, status=401)

    event_type = request.headers.get("X-GitHub-Event", "")
    if event_type == "ping":
        return web.json_response({"ok": True})
    try:
        payload = json.loads(body)
    except ValueError:
        return web.json_response({"error": "invalid json"}, status=400)

    event = normalize(event_type, payload, delivery_id=request.headers.get("X-GitHub-Delivery"))
    stored = await asyncio.to_thread(get_store().insert, event) if event else None
    if stored:
        broker.publish(stored.to_dict())
    return web.json_response({"ok": True, "stored": stored is not None}, status=202)


async def handle_dashboard(request: web.Request) -> web.Response:  # NOSONAR: aiohttp exige handler async
    token = request.query.get("t")
    if token:
        data = dashboard_auth.verify(token)
        if data is None:
            return web.Response(text=EXPIRED_HTML, status=401, content_type="text/html")
        redirect = web.HTTPFound("/github")
        redirect.set_cookie(
            COOKIE, token, max_age=max(int(data["exp"] - time.time()), 1), path="/",
            httponly=True, samesite="Lax", secure=request.url.host not in ("localhost", "127.0.0.1"),
        )
        raise redirect

    if not _authorized(request):
        return web.Response(text=EXPIRED_HTML, status=401, content_type="text/html")
    return web.FileResponse(STATIC_DIR / "index.html")


async def handle_static(request: web.Request) -> web.StreamResponse:  # NOSONAR: aiohttp exige handler async
    path = (STATIC_DIR / request.match_info["name"]).resolve()
    if not path.is_relative_to(STATIC_DIR) or not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path)


async def handle_summary(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized_json()
    summary = await asyncio.to_thread(
        get_store().summary, request.query.get("window", "24h"), request.query.get("repo") or None
    )
    return web.json_response({"owner": settings.github_owner, "owner_type": settings.github_owner_type, **summary})


async def handle_events(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized_json()
    limit = _int_param(request, "limit") or 50
    events = await asyncio.to_thread(
        get_store().events, _int_param(request, "before"),
        request.query.get("type") or None, request.query.get("repo") or None, limit,
    )
    next_before = events[-1].id if events and len(events) >= limit else None
    return web.json_response({"events": [e.to_dict() for e in events], "next_before": next_before})


def _inactive_members(active: set[str]) -> list[str]:
    if settings.github_owner_type != "org":
        return []
    try:
        members = get_github_client().list_org_members()
    except GitHubError:
        return []
    return sorted(m for m in members if m not in active)


async def handle_day(request: web.Request) -> web.Response:
    if not _authorized(request):
        return _unauthorized_json()
    today = datetime.now(DAY_TZ).date()
    try:
        day = date.fromisoformat(request.query["date"]) if "date" in request.query else today
    except ValueError:
        return web.json_response({"error": "invalid date"}, status=400)

    start = datetime.combine(day, dt_time.min, DAY_TZ)
    end = datetime.combine(day + timedelta(days=1), dt_time.min, DAY_TZ)
    data = await asyncio.to_thread(get_store().day, start.astimezone(timezone.utc), end.astimezone(timezone.utc))
    inactive = await asyncio.to_thread(_inactive_members, {m["actor"] for m in data["members"]})
    return web.json_response({
        "date": day.isoformat(), "is_today": day == today,
        "owner": settings.github_owner, "owner_type": settings.github_owner_type,
        **data, "inactive": inactive,
    })


def _sse(event: dict) -> bytes:
    return f"id: {event['id']}\nevent: gh\ndata: {json.dumps(event)}\n\n".encode()


async def handle_stream(request: web.Request) -> web.StreamResponse:
    if not _authorized(request):
        return _unauthorized_json()

    response = web.StreamResponse(headers={
        "Content-Type": "text/event-stream",
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    })
    await response.prepare(request)

    queue = broker.subscribe()  # antes do replay, para não perder eventos no intervalo
    try:
        raw_last = request.headers.get("Last-Event-ID") or request.query.get("last_id")
        seen = int(raw_last) if raw_last and raw_last.isdigit() else None
        if seen is not None:
            for event in await asyncio.to_thread(get_store().since_id, seen):
                await response.write(_sse(event.to_dict()))
                seen = event.id
        while True:
            try:
                event = await asyncio.wait_for(queue.get(), PING_SECONDS)
            except asyncio.TimeoutError:
                await response.write(b": ping\n\n")
                continue
            if seen is None or event["id"] > seen:
                await response.write(_sse(event))
                seen = event["id"]
    except ConnectionResetError:
        pass
    finally:
        broker.unsubscribe(queue)
    return response


def register_github_routes(app: web.Application) -> None:
    app.router.add_post("/webhooks/github", handle_webhook)
    app.router.add_get("/github", handle_dashboard)
    app.router.add_get("/github/stream", handle_stream)
    app.router.add_get("/github/static/{name:.+}", handle_static)
    app.router.add_get("/api/github/summary", handle_summary)
    app.router.add_get("/api/github/events", handle_events)
    app.router.add_get("/api/github/day", handle_day)
