from sidepulse import pr_watch
from sidepulse.led_wasm import SdLedWasmController


def pr(n, author="benny", updated="t0"):
    return {"url": f"u{n}", "number": n, "title": "t", "repository": {"name": "orange-grove"},
            "author": {"login": author}, "isDraft": False, "updatedAt": updated}


def test_requests_alert_and_involved_prs_go_through_triage(monkeypatch):
    lists = {"--review-requested=@me": [], "--involves=@me": [pr(2), pr(3, "me")]}
    monkeypatch.setattr(pr_watch, "search", lambda owner, flag: lists[flag])
    contexts = {"u2": ("pending", None)}
    asked = []
    context = lambda url, me, decided: contexts[url]
    decide = lambda ctx: (asked.append(ctx) or ctx["alert"], "Jay fixed it")
    state = {"requested": []}

    assert pr_watch.tick(state, "o", "me", False, context, decide) == []  # baseline only
    lists["--review-requested=@me"] = [pr(1, "jay")]
    assert pr_watch.tick(state, "o", "me", True, context, decide) == [
        ("jay requested review: orange-grove#1", "t")]

    lists["--involves=@me"] = [pr(2, updated="t1")]
    assert pr_watch.tick(state, "o", "me", True, context, decide) == []  # CI pending: retried
    assert "u2" not in state["decided"]
    contexts["u2"] = ("ask", {"sha": "b", "alert": True})
    assert pr_watch.tick(state, "o", "me", True, context, decide) == [
        ("Look at orange-grove#2 (benny)", "Jay fixed it")]
    assert pr_watch.tick(state, "o", "me", True, context, decide) == []  # same updatedAt: no re-ask
    assert len(asked) == 1


def test_ci_state():
    assert pr_watch.ci_state([{"conclusion": "SUCCESS"}, {"state": "SUCCESS"}]) == "green"
    assert pr_watch.ci_state([{"status": "IN_PROGRESS", "conclusion": ""}]) == "pending"
    assert pr_watch.ci_state([{"conclusion": "FAILURE"}]) == "failing"


def test_flash_programs_parse():
    for n in (2, 8):
        SdLedWasmController(n).parse(pr_watch.flash_program(n), 0)
