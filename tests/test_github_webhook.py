import hashlib
import hmac

from src.integrations.github.webhook import normalize, verify_signature

REPO = {"name": "api", "full_name": "cassius/api", "html_url": "https://github.com/cassius/api"}
SENDER = {"login": "cassius", "avatar_url": "https://a/1"}


def ev(event_type, payload):
    return normalize(event_type, {"repository": REPO, "sender": SENDER, **payload}, owner_type="user")


def test_assinatura():
    body = b'{"a":1}'
    good = "sha256=" + hmac.new(b"s", body, hashlib.sha256).hexdigest()
    assert verify_signature(body, good, "s")
    assert not verify_signature(body, good, "outro")
    assert not verify_signature(body, None, "s")
    assert not verify_signature(body, good, None)


def test_push():
    e = ev("push", {"ref": "refs/heads/main", "after": "abcdef123456",
                    "commits": [{"message": "a"}, {"message": "b"}],
                    "head_commit": {"message": "feat: x\n\ncorpo", "timestamp": "2026-10-02T09:00:00-03:00"}})
    assert (e.type, e.repo, e.actor, e.title) == ("push", "api", "cassius", "feat: x")
    assert e.meta == {"commits": 2, "branch": "main", "head": "abcdef1"}
    assert e.ts == "2026-10-02T12:00:00Z"


def test_pr_merged_e_ignorados():
    pr = {"number": 7, "title": "Fix", "html_url": "u", "merged": True,
          "created_at": "2026-10-01T10:00:00Z", "merged_at": "2026-10-02T10:00:00Z"}
    e = ev("pull_request", {"action": "closed", "pull_request": pr})
    assert e.action == "merged" and e.meta["number"] == 7 and e.ts == "2026-10-02T10:00:00Z"
    closed = {**pr, "merged": False, "merged_at": None}
    assert ev("pull_request", {"action": "closed", "pull_request": closed}).action == "closed"
    assert ev("pull_request", {"action": "synchronize", "pull_request": pr}) is None


def test_workflow_run_so_completed():
    run = {"name": "CI", "conclusion": "success", "html_url": "u",
           "run_started_at": "2026-10-02T10:00:00Z", "updated_at": "2026-10-02T10:02:30Z"}
    e = ev("workflow_run", {"action": "completed", "workflow_run": run})
    assert e.meta["conclusion"] == "success" and e.meta["duration_s"] == 150
    assert ev("workflow_run", {"action": "requested", "workflow_run": run}) is None


def test_issue_release_review():
    assert ev("issues", {"action": "opened", "issue": {"number": 1, "title": "Bug"}}).title == "Bug"
    assert ev("release", {"action": "published", "release": {"tag_name": "v1", "name": ""}}).meta == {"tag": "v1"}
    review = {"action": "submitted", "pull_request": {"number": 3}, "review": {"state": "APPROVED"}}
    assert ev("pull_request_review", review).meta["state"] == "approved"


def test_member_so_em_org_e_ping_ignorado():
    payload = {"repository": REPO, "sender": SENDER, "action": "added", "member": {"login": "x"}}
    assert normalize("member", payload, owner_type="user") is None
    assert normalize("member", payload, owner_type="org").title == "x"
    assert ev("ping", {}) is None
    assert ev("desconhecido", {}) is None
