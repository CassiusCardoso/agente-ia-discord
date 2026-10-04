"""Cria/atualiza (ou remove) o webhook do tracker em todos os repositórios do dono.

Uso:
    python scripts/register_github_webhooks.py --dry-run
    python scripts/register_github_webhooks.py
    python scripts/register_github_webhooks.py --remove

Idempotente: o webhook é identificado pela URL (PUBLIC_BASE_URL + /webhooks/github).
O token precisa de "Webhooks: read/write" nos repositórios.
"""

import argparse
import os
import sys

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.config import settings  # noqa: E402

API_URL = "https://api.github.com"


def paginate(session: requests.Session, path: str, params: dict = None) -> list[dict]:
    items, page = [], 1
    while True:
        resp = session.get(f"{API_URL}{path}", params={**(params or {}), "per_page": 100, "page": page}, timeout=15)
        resp.raise_for_status()
        batch = resp.json()
        items.extend(batch)
        if len(batch) < 100:
            return items
        page += 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--remove", action="store_true", help="remove os webhooks do tracker")
    parser.add_argument("--dry-run", action="store_true", help="só mostra o que seria feito")
    args = parser.parse_args()

    base_url = settings.resolved_public_base_url()
    missing = [name for name, value in (
        ("GITHUB_TOKEN", settings.github_token),
        ("GITHUB_WEBHOOK_SECRET", settings.github_webhook_secret),
        ("PUBLIC_BASE_URL", base_url),
    ) if not value]
    if missing:
        print("Variáveis ausentes: " + ", ".join(missing))
        return 1

    hook_url = f"{base_url}/webhooks/github"
    config = {"url": hook_url, "content_type": "json", "secret": settings.github_webhook_secret}
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {settings.github_token}",
        "Accept": "application/vnd.github+json",
    })

    failures = 0
    for repo in paginate(session, "/user/repos", {"affiliation": "owner"}):
        name = repo["full_name"]
        try:
            hooks = paginate(session, f"/repos/{name}/hooks")
            existing = next((h for h in hooks if h.get("config", {}).get("url") == hook_url), None)
            if args.remove:
                action = "remover" if existing else "nada a remover"
            else:
                action = "atualizar" if existing else "criar"
            print(f"{name}: {action}")
            if args.dry_run or action == "nada a remover":
                continue

            if args.remove:
                session.delete(f"{API_URL}/repos/{name}/hooks/{existing['id']}", timeout=15).raise_for_status()
            elif existing:
                body = {"config": config, "events": ["*"], "active": True}
                session.patch(f"{API_URL}/repos/{name}/hooks/{existing['id']}", json=body, timeout=15).raise_for_status()
            else:
                body = {"name": "web", "config": config, "events": ["*"], "active": True}
                session.post(f"{API_URL}/repos/{name}/hooks", json=body, timeout=15).raise_for_status()
        except requests.RequestException as exc:
            failures += 1
            print(f"  falhou: {exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
