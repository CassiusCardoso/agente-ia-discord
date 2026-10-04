from src.core import dashboard_auth as auth


def test_sign_verify_roundtrip():
    data = auth.verify(auth.sign("42", 60, key="k"), key="k")
    assert data["uid"] == "42"


def test_token_expirado():
    assert auth.verify(auth.sign("42", -1, key="k"), key="k") is None


def test_token_adulterado_ou_chave_errada():
    token = auth.sign("42", 60, key="k")
    payload, sig = token.split(".")
    assert auth.verify(f"{payload}x.{sig}", key="k") is None
    assert auth.verify(token, key="outra") is None
    assert auth.verify("lixo", key="k") is None


def test_sem_chave_falha_fechado(monkeypatch):
    monkeypatch.setattr(auth.settings, "dashboard_signing_key", None)
    assert auth.verify("a.b") is None
