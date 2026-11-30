import json
import subprocess
from types import SimpleNamespace

import pytest

from sidepulse import pr_watch
from sidepulse.led_wasm import SdLedWasmController

URL = "https://github.com/o/r/pull/7"


def pr(n, author="benny", updated="t0"):
    return {"url": f"u{n}", "number": n, "title": "t", "repository": {"name": "orange-grove"},
            "author": {"login": author}, "isDraft": False, "updatedAt": updated}


# ---- tick ---------------------------------------------------------------------------------------

@pytest.fixture
def lists(monkeypatch):
    lists = {"--review-requested=@me": [], "--involves=@me": [pr(2), pr(3, "me")]}
    monkeypatch.setattr(pr_watch, "search", lambda owner, flag: lists[flag])
    return lists


def test_requests_alert_and_involved_prs_go_through_triage(lists):
    contexts = {"u2": ("pending", None)}
    asked = []
    context = lambda url, me, decided, pending: contexts[url]
    decide = lambda ctx: (asked.append(ctx) or ctx["alert"], "Jay fixed it")
    state = {"requested": []}

    assert pr_watch.tick(state, "o", "me", False, context, decide) == []  # baseline only
    lists["--review-requested=@me"] = [pr(1, "jay")]
    assert pr_watch.tick(state, "o", "me", True, context, decide) == [
        ("jay requested review: orange-grove#1", "t")]

    lists["--involves=@me"] = [pr(2, updated="t1")]
    assert pr_watch.tick(state, "o", "me", True, context, decide) == []  # CI pending: retried
    assert "sha" not in state["decided"]["u2"] and "u2" in state["pending"]
    contexts["u2"] = ("ask", {"sha": "b", "at": "x", "alert": True})
    assert pr_watch.tick(state, "o", "me", True, context, decide) == [
        ("Look at orange-grove#2 (benny)", "Jay fixed it")]
    assert state["pending"] == {}
    assert pr_watch.tick(state, "o", "me", True, context, decide) == []  # same updatedAt: no re-ask
    assert len(asked) == 1


def test_one_failing_pr_does_not_drop_other_alerts(lists):
    lists["--involves=@me"] = [pr(2), pr(4)]
    state = {"requested": [], "seen": {}, "decided": {}}

    def context(url, *_):
        if url == "u2":
            raise subprocess.CalledProcessError(1, "gh")
        return "ask", {"sha": "s", "at": "x"}

    lists["--review-requested=@me"] = [pr(1, "jay")]
    events = pr_watch.tick(state, "o", "me", True, context, lambda ctx: (True, "ready"))
    assert [t for t, _ in events] == ["jay requested review: orange-grove#1", "Look at orange-grove#4 (benny)"]
    assert "u2" not in state["seen"]  # retried next poll


def test_old_state_file_still_alerts_review_requests(lists):
    state = {"requested": [], "heads": {"u2": "a"}}  # pre-AI state: no "seen"
    lists["--review-requested=@me"] = [pr(1, "jay")]
    events = pr_watch.tick(state, "o", "me", True, lambda *a: pytest.fail("baseline must not fetch"))
    assert [t for t, _ in events] == ["jay requested review: orange-grove#1"]
    assert "heads" not in state and "u2" in state["seen"]


def test_failed_send_keeps_old_state_so_the_alert_retries(lists):
    lists["--review-requested=@me"] = [pr(1, "jay")]
    state = {"requested": [], "seen": {}, "decided": {}}
    saved = []

    def boom(*_):
        raise OSError("bridge down")

    with pytest.raises(OSError):
        pr_watch.poll(state, "o", "me", True, True, False, send=boom, save=saved.append)
    assert state["requested"] == [] and saved == []
    sent = []
    new = pr_watch.poll(state, "o", "me", True, True, False, send=lambda e, *_: sent.append(e), save=saved.append)
    assert sent and new["requested"] == ["u1"] and saved == [new]


# ---- review_context -----------------------------------------------------------------------------

def view(head="h2", ci="SUCCESS", comments=(), reviews=None):
    return {"title": "Fee calc", "body": "b", "author": {"login": "jay"}, "headRefOid": head,
            "statusCheckRollup": [{"conclusion": ci}],
            "comments": list(comments),
            "reviews": reviews if reviews is not None else [
                {"author": {"login": "me"}, "authorAssociation": "MEMBER", "state": "CHANGES_REQUESTED",
                 "submittedAt": "2026-11-30T10:00:00Z", "commit": {"oid": "h1"}, "body": "round fees"}]}


@pytest.fixture
def gh(monkeypatch):
    calls = {"view": view(), "inline": [], "compare": {
        "commits": [{"commit": {"message": "fix rounding\n\nbody"}}],
        "files": [{"filename": "fee.ts", "additions": 3, "deletions": 1, "patch": "@@ -1 +1 @@"}]}}

    def fake(*args):
        if args[0] == "pr":
            return calls["view"]
        if "/compare/" in args[1]:
            if isinstance(calls["compare"], Exception):
                raise calls["compare"]
            return calls["compare"]
        return calls["inline"]

    monkeypatch.setattr(pr_watch, "gh_json", fake)
    return calls


def test_commit_made_before_review_but_pushed_after_counts(gh):
    # Commit dates are not consulted at all: head h2 differs from the reviewed h1.
    status, ctx = pr_watch.review_context(URL, "me", None)
    assert status == "ask" and ctx["new_commits"] and ctx["sha"] == "h2"
    assert "fix rounding" in ctx["text"] and "fee.ts +3 -1" in ctx["text"]


def test_bots_and_integrations_are_not_talk(gh):
    gh["view"] = view(head="h1", comments=[
        {"author": {"login": "linear-code"}, "authorAssociation": "NONE", "createdAt": "2026-11-30T11:00:00Z", "body": "x"},
        {"author": {"login": "coderabbitai"}, "authorAssociation": "NONE", "createdAt": "2026-11-30T11:00:00Z", "body": "x"}])
    gh["inline"] = [{"user": {"login": "luxor-code-review", "type": "Bot"}, "author_association": "MEMBER",
                     "created_at": "2026-11-30T11:00:00Z", "path": "a", "body": "x"}]
    status, ctx = pr_watch.review_context(URL, "me", None)
    assert status == "nothing" and ctx["sha"] == "h1"


def test_teammate_question_is_asked_even_while_ci_runs(gh):
    gh["view"] = view(ci="", comments=[{"author": {"login": "benny"}, "authorAssociation": "MEMBER",
                                        "createdAt": "2026-11-30T11:00:00Z", "body": "@me ok?"}])
    status, ctx = pr_watch.review_context(URL, "me", None)
    assert status == "ask" and ctx["talk"] and ctx["mentions_me"] and "Checks: pending" in ctx["text"]


def test_pending_ci_defers_commits_until_capped(gh):
    gh["view"] = view(ci="")
    assert pr_watch.review_context(URL, "me", None, pending_since=pr_watch.utcnow())[0] == "pending"
    assert pr_watch.review_context(URL, "me", None, pending_since="2026-01-01T00:00:00Z")[0] == "ask"


def test_pending_review_with_null_timestamp_and_force_push(gh):
    gh["view"] = view(reviews=[
        {"author": {"login": "me"}, "state": "COMMENTED", "submittedAt": "2026-11-30T10:00:00Z", "commit": {"oid": "h1"}, "body": ""},
        {"author": {"login": "me"}, "state": "PENDING", "submittedAt": None, "commit": None, "body": ""}])
    gh["compare"] = subprocess.CalledProcessError(1, "gh")
    status, ctx = pr_watch.review_context(URL, "me", None)
    assert status == "ask" and "history rewritten" in ctx["text"]


def test_decided_sha_is_the_baseline_after_a_decision(gh):
    assert pr_watch.review_context(URL, "me", {"sha": "h2", "at": "2026-11-30T12:00:00Z"})[0] == "nothing"


# ---- triage -------------------------------------------------------------------------------------

def test_ask_haiku_parses_structured_output_and_caps_reason():
    reply = json.dumps({"structured_output": {"alert": True, "reason": "x" * 400}})
    alert, reason = pr_watch.ask_haiku("me", "ctx", run=lambda *a, **k: SimpleNamespace(stdout=reply))
    assert alert and len(reason) == pr_watch.REASON_CHARS


def test_triage_fallback_without_claude():
    def missing(*_):
        raise FileNotFoundError("claude")
    ctx = {"text": "", "talk": False, "new_commits": True, "ci": "green"}
    assert pr_watch.triage("me", ctx, ask=missing)[0]
    assert pr_watch.triage("me", {**ctx, "ci": "failing"}, ask=missing)[0] is False
    assert pr_watch.triage("me", {**ctx, "ci": "failing", "talk": True}, ask=missing)[0] is False
    assert pr_watch.triage("me", {**ctx, "ci": "failing", "mentions_me": True}, ask=missing) == (
        True, "A teammate mentioned you")


def test_notify_survives_one_failed_transport(monkeypatch):
    import sidepulse.links as links
    import sidepulse.program_transport as transport
    sent = []
    monkeypatch.setattr(links, "load_ios_links", lambda: ["iphone"])
    monkeypatch.setattr(links, "send_ios_program", lambda link, *a, **k: sent.append(link))

    def pro_down(*a, **k):
        raise OSError("daemon down")
    monkeypatch.setattr(transport, "write_daemon_program", pro_down)
    pr_watch.notify([("t", "b")], phone=True, pro=True)  # phone delivered: no raise
    assert sent == ["iphone"]
    monkeypatch.setattr(links, "load_ios_links", lambda: [])
    with pytest.raises(OSError):
        pr_watch.notify([("t", "b")], phone=True, pro=True)


def test_ci_state():
    assert pr_watch.ci_state([{"conclusion": "SUCCESS"}, {"state": "SUCCESS"}]) == "green"
    assert pr_watch.ci_state([{"status": "IN_PROGRESS", "conclusion": ""}]) == "pending"
    assert pr_watch.ci_state([{"conclusion": "FAILURE"}]) == "failing"


def test_flash_programs_parse():
    for n in (2, 8):
        SdLedWasmController(n).parse(pr_watch.flash_program(n), 0)
