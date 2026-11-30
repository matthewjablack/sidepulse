"""Yellow alerts for PRs that need you. Polls GitHub through the `gh` CLI every minute.

- A review request (or re-request) alerts right away.
- Any other open PR you're involved in (reviewed, commented, mentioned) that sees new commits or
  new human comments goes to Claude Haiku, which decides whether you should look now and writes
  the one-line reason shown in the notification. Without `claude`, it falls back to
  "new commits and checks green".

    python -m sidepulse.pr_watch --owner YOUR-ORG --phone    # push to linked phones
    python -m sidepulse.pr_watch --owner YOUR-ORG --pro      # flash the SidePulse Pro
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

YELLOW = "#FFC800"
OFF = "#000000"
FLASH_REPEATS = 30  # 300 ms on + 200 ms off, about 15 s
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
STATE_PATH = Path.home() / ".local/state/sidepulse/pr-watch.json"
PR_FIELDS = "url,number,title,repository,author,isDraft,updatedAt"
VIEW_FIELDS = "title,body,author,headRefOid,statusCheckRollup,reviews,comments,commits"
DIFF_CHARS = 8000

TRIAGE_PROMPT = """You decide whether GitHub user {me} should look at a pull request right now.
They were NOT explicitly asked to review; they are involved because they reviewed, commented or
were mentioned before. Alert only when it is worth interrupting them:
- the author pushed changes that respond to their review or meaningfully change code they reviewed,
  and checks are not failing;
- someone asks them a question, asks for their input or approval, or mentions them;
- what they asked for looks done and the PR looks ready for their approval.
Do not alert for: bot comments, merges/rebases of the base branch, formatting-only or CI-only
changes, conversations between others that don't need them, or work still clearly in progress.
The reason is a plain-English phone notification line under 110 characters, e.g.
"Jay addressed your fee rounding comment; small diff, CI green".

{context}"""
SCHEMA = json.dumps({"type": "object", "required": ["alert", "reason"],
                     "properties": {"alert": {"type": "boolean"}, "reason": {"type": "string"}}})


def flash_program(led_count: int) -> str:
    on, off = " ".join([YELLOW] * led_count), " ".join([OFF] * led_count)
    return f"brightness 255\n{on} 300ms none\n{off} 200ms none\nrepeat {FLASH_REPEATS}"


def gh_json(*args: str):
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout)


def search(owner: str, flag: str) -> list[dict]:
    return gh_json("search", "prs", flag, "--state=open", f"--owner={owner}", "--limit=50", "--json", PR_FIELDS)


def ci_state(rollup: list[dict]) -> str:
    # CheckRun entries carry conclusion (empty while running); legacy StatusContext entries carry state.
    results = [c.get("conclusion") or c.get("state") or "PENDING" for c in rollup]
    if any(r in ("PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS") for r in results):
        return "pending"
    return "green" if all(r in GREEN for r in results) else "failing"


def is_bot(login: str) -> bool:
    login = login.lower()
    return any(word in login for word in ("bot", "coderabbit", "greptile", "copilot", "codex", "github-actions"))


def label(pr: dict) -> str:
    return f"{pr['repository']['name']}#{pr['number']}"


def review_context(url: str, me: str, decided: dict | None):
    """Returns ("pending"|"nothing", None) or ("ask", {...}) with text for the model."""
    info = gh_json("pr", "view", url, "--json", VIEW_FIELDS)
    ci = ci_state(info["statusCheckRollup"] or [])
    mine = [r for r in info["reviews"] if r["author"]["login"] == me]
    my_times = [r["submittedAt"] for r in mine] + [c["createdAt"] for c in info["comments"]
                                                     if c["author"]["login"] == me]
    since = (decided or {}).get("at") or max(my_times, default="1970-01-01T00:00:00Z")
    commits = [c for c in info["commits"] if c["committedDate"] > since]
    head = info["headRefOid"]
    new_commits = bool(commits) and head != (decided or {}).get("sha")
    if new_commits and ci == "pending":
        return "pending", None  # decide once CI settles
    owner, repo, _, number = url.split("/")[-4:]
    inline = gh_json("api", f"repos/{owner}/{repo}/pulls/{number}/comments?since={since}&per_page=50")
    talk = ([(c["author"]["login"], c["createdAt"], c["body"]) for c in info["comments"]]
            + [(r["author"]["login"], r["submittedAt"], f"[review {r['state']}] {r['body']}")
               for r in info["reviews"]]
            + [(c["user"]["login"], c["created_at"], f"[on {c['path']}] {c['body']}") for c in inline])
    talk = sorted(t for t in talk if t[1] > since and t[0] != me and not is_bot(t[0]))
    if not new_commits and not talk:
        return "nothing", {"sha": head}

    diff = ""
    base = (decided or {}).get("sha") or (mine[-1]["commit"]["oid"] if mine else None)
    if new_commits and base:
        try:
            files = gh_json("api", f"repos/{owner}/{repo}/compare/{base}...{head}", "--jq", ".files")
            diff = "\n".join(f"{f['filename']} +{f['additions']} -{f['deletions']}\n{f.get('patch', '')[:1500]}"
                             for f in files)[:DIFF_CHARS]
        except subprocess.CalledProcessError:
            diff = "(diff since their review unavailable, likely a force-push)"
    lines = [f"PR: {info['title']} by {info['author']['login']}", f"Checks: {ci}",
             f"Their last review: {mine[-1]['state'] + ' at ' + mine[-1]['submittedAt'] if mine else 'none'}",
             f"Description:\n{(info['body'] or '')[:1500]}",
             "New commits since then:\n" + ("\n".join(f"- {c['messageHeadline']}" for c in commits) or "none"),
             "New human comments since then:\n" + ("\n".join(f"- {a} ({t}): {b[:600]}" for a, t, b in talk) or "none")]
    if diff:
        lines.append(f"Changes since their review:\n{diff}")
    return "ask", {"sha": head, "ci": ci, "new_commits": new_commits, "text": "\n\n".join(lines)}


def ask_haiku(me: str, text: str) -> tuple[bool, str]:
    # Bare-bones run: no tools, MCP, settings or hooks (so it never shows up as an agent session).
    out = subprocess.run(
        ["claude", "-p", "--model", "claude-haiku-5-5", "--tools", "", "--no-session-persistence",
         "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
         "--settings", '{"disableAllHooks":true}', "--system-prompt", "You triage pull requests.",
         "--output-format", "json", "--json-schema", SCHEMA, TRIAGE_PROMPT.format(me=me, context=text)],
        check=True, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, cwd="/tmp")
    result = json.loads(out.stdout)["structured_output"]
    return bool(result["alert"]), result["reason"].strip()


def triage(me: str, ctx: dict) -> tuple[bool, str]:
    try:
        return ask_haiku(me, ctx["text"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        print(f"pr-watch: haiku unavailable ({exc}); using the green-after-commits rule", file=sys.stderr)
        return ctx["new_commits"] and ctx["ci"] == "green", "New commits and checks are green"


def tick(state: dict, owner: str, me: str, seeded: bool, context=None, decide=None) -> list[tuple[str, str]]:
    """Returns (title, body) notifications for anything new. Mutates state."""
    context = context or review_context
    decide = decide or (lambda ctx: triage(me, ctx))
    ours = lambda p: not p["isDraft"] and p["author"]["login"] != me
    requested = {p["url"]: p for p in search(owner, "--review-requested=@me") if not p["isDraft"]}
    involved = {p["url"]: p for p in search(owner, "--involves=@me") if ours(p) and p["url"] not in requested}
    events = []

    # Review requests: alert once per request; a re-request after you review alerts again.
    for url, pr in requested.items():
        if url not in state["requested"] and seeded:
            events.append((f"{pr['author']['login']} requested review: {label(pr)}", pr["title"]))
    state["requested"] = sorted(requested)

    seen, decided = state.setdefault("seen", {}), state.setdefault("decided", {})
    for url, pr in involved.items():
        if seen.get(url) == pr["updatedAt"]:
            continue
        if not seeded:
            seen[url] = pr["updatedAt"]  # first run: baseline only, never replay old activity
            continue
        status, ctx = context(url, me, decided.get(url))
        if status == "pending":
            continue  # retry next minute without marking seen
        seen[url] = pr["updatedAt"]
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        decided[url] = {"sha": ctx["sha"], "at": now}
        if status == "ask":
            alert, reason = decide(ctx)
            print(f"pr-watch: {label(pr)} alert={alert} {reason}", flush=True)
            if alert:
                events.append((f"Look at {label(pr)} ({pr['author']['login']})", reason))
    for key in ("seen", "decided"):
        state[key] = {u: v for u, v in state[key].items() if u in involved}
    state.pop("heads", None)  # pre-AI state
    return events


def notify(events: list[tuple[str, str]], phone: bool, pro: bool) -> None:
    title = events[0][0] + (f" (+{len(events) - 1} more)" if len(events) > 1 else "")
    message = "\n".join(body if i == 0 else f"{t}: {body}" for i, (t, body) in enumerate(events))
    print(f"pr-watch: notify {title} | {message}", flush=True)
    if phone:
        from .links import load_ios_links, send_ios_program
        for link in load_ios_links():
            send_ios_program(link, flash_program(2), title=title, message=message, sound="default")
    if pro:
        from .program_transport import write_daemon_program
        write_daemon_program(flash_program(8), device_path=Path("/Volumes/SidePulse/LEDS.LED"),
                             hold_seconds=16)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--owner", required=True, help="GitHub org or user to watch")
    parser.add_argument("--phone", action="store_true")
    parser.add_argument("--pro", action="store_true")
    parser.add_argument("--interval", type=float, default=60)
    args = parser.parse_args()
    from .settings import load_settings

    me = gh_json("api", "user")["login"]
    state = json.loads(STATE_PATH.read_text()) if STATE_PATH.exists() else None
    # An older state file without "seen" re-baselines involved PRs once.
    seeded = state is not None and "seen" in state
    state = state or {"requested": []}
    while True:
        try:
            # ponytail: skipping the poll in Dark Hours defers alerts to the morning; nothing is lost.
            if not load_settings().dark_hours.is_active():
                events = tick(state, args.owner, me, seeded)
                seeded = True
                STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
                STATE_PATH.write_text(json.dumps(state))
                if events:
                    notify(events, args.phone, args.pro)
        except Exception as exc:  # gh/network hiccups: log and retry next minute
            print(f"pr-watch: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
