import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from src.bot import github_views as gv
from src.core import dashboard_auth
from src.integrations.github.store import GitHubStore


def fake_interaction():
    it = MagicMock()
    it.user.id = 99
    it.response.defer = AsyncMock()
    it.response.send_message = AsyncMock()
    it.followup.send = AsyncMock()
    return it


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.setattr(gv.settings, "github_owner", "cassius")
    monkeypatch.setattr(gv.settings, "dashboard_signing_key", "chave")
    monkeypatch.setattr(dashboard_auth.settings, "dashboard_signing_key", "chave")
    monkeypatch.setattr(gv.settings, "public_base_url", "https://x.up.railway.app/")
    store = GitHubStore(str(tmp_path / "gh.db"))
    monkeypatch.setattr(gv, "get_store", lambda: store)


def test_resposta_efemera_com_link_assinado(configured):
    it = fake_interaction()
    asyncio.run(gv.open_github(it))
    it.response.defer.assert_awaited_once_with(ephemeral=True)
    kw = it.followup.send.await_args.kwargs
    assert kw["ephemeral"] is True
    assert kw["embed"].title.endswith("GitHub · cassius")
    assert "expira em 60 min" in kw["embed"].description
    url = kw["view"].children[0].url
    assert url.startswith("https://x.up.railway.app/github?t=")
    assert dashboard_auth.verify(url.split("?t=")[1])["uid"] == "99"


def test_config_ausente_mostra_erro(monkeypatch):
    monkeypatch.setattr(gv.settings, "github_owner", None)
    monkeypatch.setattr(gv.settings, "dashboard_signing_key", None)
    monkeypatch.setattr(gv.settings, "public_base_url", None)
    monkeypatch.setattr(gv.settings, "railway_public_domain", None)
    it = fake_interaction()
    asyncio.run(gv.open_github(it))
    kw = it.response.send_message.await_args.kwargs
    assert kw["ephemeral"] is True and kw["embed"].color.value == 0xDC2626
    assert "GITHUB_OWNER" in kw["embed"].description
    assert "DASHBOARD_SIGNING_KEY" in kw["embed"].description
