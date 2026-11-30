from sidepulse import pr_watch
from sidepulse.led_wasm import SdLedWasmController


def pr(n, author="benny"):
    return {"url": f"u{n}", "number": n, "title": "t", "repository": {"name": "orange-grove"},
            "author": {"login": author}, "isDraft": False}


def test_review_requests_and_green_after_new_commits(monkeypatch):
    lists = {"--review-requested=@me": [], "--reviewed-by=@me": [pr(2)]}
    monkeypatch.setattr(pr_watch, "search", lambda owner, flag: lists[flag])
    heads = {"u2": ("a", []), "u1": ("x", [])}
    view = lambda url: {"headRefOid": heads[url][0], "statusCheckRollup": heads[url][1]}
    state = {"requested": [], "heads": {}}

    assert pr_watch.tick(state, "o", "me", False, view) == []  # first pass seeds only
    lists["--review-requested=@me"] = [pr(1, "jay")]
    assert pr_watch.tick(state, "o", "me", True, view) == ["jay requested review: orange-grove#1"]
    heads["u2"] = ("b", [{"status": "IN_PROGRESS", "conclusion": ""}])
    assert pr_watch.tick(state, "o", "me", True, view) == []  # pushed, CI still running
    heads["u2"] = ("b", [{"conclusion": "SUCCESS"}, {"state": "SUCCESS"}])
    assert pr_watch.tick(state, "o", "me", True, view) == ["benny's PR is green: orange-grove#2"]
    assert pr_watch.tick(state, "o", "me", True, view) == []  # once per push


def test_flash_programs_parse():
    for n in (2, 8):
        SdLedWasmController(n).parse(pr_watch.flash_program(n), 0)
