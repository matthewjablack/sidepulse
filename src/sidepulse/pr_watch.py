"""Yellow alerts for PRs that need you. Polls GitHub through the `gh` CLI every minute.

- A review request (or re-request) alerts right away.
- Any other open PR you're involved in (reviewed, commented, mentioned) that sees new commits or
  new comments from teammates goes to Claude Haiku, which decides whether you should look now and
  writes the one-line reason shown in the notification. Without `claude`, it falls back to
  "a teammate commented, or new commits and checks green".

    python -m sidepulse.pr_watch --owner YOUR-ORG --phone    # push to linked phones
    python -m sidepulse.pr_watch --owner YOUR-ORG --pro      # flash the SidePulse Pro
"""
from __future__ import annotations

import argparse
import copy
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

YELLOW = "#FFC800"
OFF = "#000000"
FLASH_REPEATS = 30  # 300 ms on + 200 ms off, about 15 s
GREEN = {"SUCCESS", "NEUTRAL", "SKIPPED"}
# Bots and integrations (Linear, Luxor, CodeRabbit, Codex...) comment as NONE; teammates don't.
TEAM = {"OWNER", "MEMBER", "COLLABORATOR", "CONTRIBUTOR"}
PENDING_CAP = timedelta(minutes=30)  # judge anyway if CI never settles
STATE_PATH = Path.home() / ".local/state/sidepulse/pr-watch.json"
PR_FIELDS = "url,number,title,repository,author,isDraft,updatedAt"
VIEW_FIELDS = "title,body,author,headRefOid,statusCheckRollup,reviews,comments"
DIFF_CHARS = 8000
REASON_CHARS = 110

TRIAGE_PROMPT = """You decide whether GitHub user {me} should look at a pull request right now.
They were NOT explicitly asked to review; they are involved because they reviewed, commented or
were mentioned before. Alert only when it is worth interrupting them:
- the author pushed changes that respond to their review or meaningfully change code they reviewed,
  and checks are not failing;
- someone asks them a question, asks for their input or approval, or mentions them;
- what they asked for looks done and the PR looks ready for their approval.
Do not alert for: merges/rebases of the base branch, formatting-only or CI-only changes,
conversations between others that don't need them, or work still clearly in progress.
The reason is a plain-English phone notification line under 110 characters, e.g.
"Jay addressed your fee rounding comment; small diff, CI green".

{context}"""
SCHEMA = json.dumps({"type": "object", "required": ["alert", "reason"],
                     "properties": {"alert": {"type": "boolean"},
                                    "reason": {"type": "string", "maxLength": REASON_CHARS}}})


def flash_program(led_count: int) -> str:
    on, off = " ".join([YELLOW] * led_count), " ".join([OFF] * led_count)
    return f"brightness 255\n{on} 300ms none\n{off} 200ms none\nrepeat {FLASH_REPEATS}"


def utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def gh_json(*args: str):
    return json.loads(subprocess.run(["gh", *args], check=True, capture_output=True, text=True,
                                     timeout=60).stdout)


def search(owner: str, flag: str) -> list[dict]:
    return gh_json("search", "prs", flag, "--state=open", f"--owner={owner}", "--sort=updated",
                   "--limit=100", "--json", PR_FIELDS)


def ci_state(rollup: list[dict]) -> str:
    # CheckRun entries carry conclusion (empty while running); legacy StatusContext entries carry state.
    results = [c.get("conclusion") or c.get("state") or "PENDING" for c in rollup]
    if any(r in ("PENDING", "EXPECTED", "QUEUED", "IN_PROGRESS") for r in results):
        return "pending"
    return "green" if all(r in GREEN for r in results) else "failing"


def label(pr: dict) -> str:
    return f"{pr['repository']['name']}#{pr['number']}"


def review_context(url: str, me: str, decided: dict | None, pending_since: str | None = None):
    """Returns ("pending", None), ("nothing", {sha, at}) or ("ask", {sha, at, ci, new_commits, talk, text})."""
    decided = decided or {}
    at = utcnow()  # taken before fetching, so nothing posted mid-poll falls between two checks
    info = gh_json("pr", "view", url, "--json", VIEW_FIELDS)
    ci = ci_state(info["statusCheckRollup"] or [])
    mine = [r for r in info["reviews"] if r["author"]["login"] == me and r.get("submittedAt")]
    my_times = [r["submittedAt"] for r in mine] + [c["createdAt"] for c in info["comments"]
                                                     if c["author"]["login"] == me and c.get("createdAt")]
    # A PR you were only just mentioned in starts a day back, not at the beginning of time.
    day_ago = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    since = decided.get("at") or max(my_times, default=day_ago)
    # Compare commit SHAs, not commit dates: a commit made earlier can be pushed later.
    base = decided.get("sha") or next((r["commit"]["oid"] for r in reversed(mine) if r.get("commit")), None)
    head = info["headRefOid"]
    new_commits = base is not None and head != base

    owner, repo, _, number = url.split("/")[-4:]
    inline = gh_json("api", f"repos/{owner}/{repo}/pulls/{number}/comments?since={since}&per_page=100")
    talk = ([(c["author"]["login"], c.get("authorAssociation"), c.get("createdAt"), c["body"]) for c in info["comments"]]
            + [(r["author"]["login"], r.get("authorAssociation"), r.get("submittedAt"), f"[review {r['state']}] {r['body']}")
               for r in info["reviews"]]
            + [(c["user"]["login"], c.get("author_association") if c["user"].get("type") != "Bot" else "NONE",
                c.get("created_at"), f"[on {c['path']}] {c['body']}") for c in inline])
    talk = sorted((t, a, b) for a, assoc, t, b in talk if t and t > since and a != me and assoc in TEAM)

    if new_commits and ci == "pending" and not talk:
        waited = pending_since and datetime.now(timezone.utc) - _parse(pending_since) > PENDING_CAP
        if not waited:
            return "pending", None  # judge new commits once CI settles
    if not new_commits and not talk:
        return "nothing", {"sha": head, "at": at}

    lines = [f"PR: {info['title']} by {info['author']['login']}", f"Checks: {ci}",
             f"Their last review: {mine[-1]['state'] + ' at ' + mine[-1]['submittedAt'] if mine else 'none'}",
             f"Description:\n{(info['body'] or '')[:1500]}"]
    if new_commits:
        try:
            compare = gh_json("api", f"repos/{owner}/{repo}/compare/{base}...{head}")
            commits = "\n".join(f"- {c['commit']['message'].splitlines()[0]}" for c in compare["commits"][-30:])
            diff = "\n".join(f"{f['filename']} +{f['additions']} -{f['deletions']}\n{f.get('patch', '')[:1500]}"
                             for f in compare.get("files", []))[:DIFF_CHARS]
        except subprocess.CalledProcessError:
            commits, diff = "(history rewritten since their review)", ""
        lines += [f"New commits since then:\n{commits}", f"Changes since then:\n{diff}" if diff else ""]
    lines.append("New teammate comments since then:\n"
                 + ("\n".join(f"- {a} ({t}): {b[:600]}" for t, a, b in talk) or "none"))
    return "ask", {"sha": head, "at": at, "ci": ci, "new_commits": new_commits, "talk": bool(talk),
                   "mentions_me": any(f"@{me}".lower() in b.lower() for _, _, b in talk),
                   "text": "\n\n".join(line for line in lines if line)}


def _parse(stamp: str) -> datetime:
    return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def ask_haiku(me: str, text: str, run=subprocess.run) -> tuple[bool, str]:
    # Bare-bones run: no tools, MCP, settings or hooks (so it never shows up as an agent session).
    out = run(
        ["claude", "-p", "--model", "claude-haiku-5-5", "--tools", "", "--no-session-persistence",
         "--strict-mcp-config", "--setting-sources", "", "--disable-slash-commands",
         "--settings", '{"disableAllHooks":true}', "--system-prompt", "You triage pull requests.",
         "--output-format", "json", "--json-schema", SCHEMA, TRIAGE_PROMPT.format(me=me, context=text)],
        check=True, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL, cwd="/tmp")
    result = json.loads(out.stdout)["structured_output"]
    return bool(result["alert"]), result["reason"].strip()[:REASON_CHARS]


def triage(me: str, ctx: dict, ask=ask_haiku) -> tuple[bool, str]:
    try:
        return ask(me, ctx["text"])
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
        print(f"pr-watch: haiku unavailable ({exc}); using the fallback rule", file=sys.stderr)
        if ctx.get("mentions_me"):
            return True, "A teammate mentioned you"
        return ctx["new_commits"] and ctx["ci"] == "green", "New commits and checks are green"


def tick(state: dict, owner: str, me: str, seeded: bool, context=None, decide=None) -> list[tuple[str, str]]:
    """Returns (title, body) notifications for anything new. Mutates state.

    `seeded` covers review requests; involved PRs baseline on their own the first time the state
    has no "seen" key (e.g. a state file from before the AI triage)."""
    context = context or review_context
    decide = decide or (lambda ctx: triage(me, ctx))
    # Searches run before any state change, so a failed search leaves state untouched.
    requested = {p["url"]: p for p in search(owner, "--review-requested=@me") if not p["isDraft"]}
    involved = {p["url"]: p for p in search(owner, "--involves=@me")
                if not p["isDraft"] and p["author"]["login"] != me and p["url"] not in requested}
    events = []

    # Review requests: alert once per request; a re-request after you review alerts again.
    for url, pr in requested.items():
        if url not in state["requested"] and seeded:
            events.append((f"{pr['author']['login']} requested review: {label(pr)}", pr["title"]))
    state["requested"] = sorted(requested)

    baseline = "seen" not in state
    seen, decided = state.setdefault("seen", {}), state.setdefault("decided", {})
    pending = state.setdefault("pending", {})
    for url, pr in involved.items():
        if seen.get(url) == pr["updatedAt"]:
            continue
        if baseline:
            seen[url], decided[url] = pr["updatedAt"], {"at": utcnow()}  # never replay old activity
            continue
        try:
            status, ctx = context(url, me, decided.get(url), pending.get(url))
            if status == "pending":
                pending.setdefault(url, utcnow())
                continue  # retry next minute without marking seen
            alert, reason = decide(ctx) if status == "ask" else (False, "")
        except Exception as exc:  # one broken PR must not block the others
            print(f"pr-watch: {label(pr)} skipped this poll: {exc}", file=sys.stderr, flush=True)
            continue
        pending.pop(url, None)
        seen[url], decided[url] = pr["updatedAt"], {"sha": ctx["sha"], "at": ctx["at"]}
        if status == "ask":
            print(f"pr-watch: {label(pr)} alert={alert} {reason}", flush=True)
            if alert:
                events.append((f"Look at {label(pr)} ({pr['author']['login']})", reason))
    for key in ("seen", "decided", "pending"):
        state[key] = {u: v for u, v in state[key].items() if u in involved}
    state.pop("heads", None)  # pre-AI state
    return events


def notify(events: list[tuple[str, str]], phone: bool, pro: bool, program=None, tag: str = "pr-watch") -> None:
    """Delivers to each transport independently; raises only if nothing got through."""
    title = events[0][0] + (f" (+{len(events) - 1} more)" if len(events) > 1 else "")
    message = "\n".join(body if i == 0 else f"{t}: {body}" for i, (t, body) in enumerate(events))
    program = program or flash_program
    print(f"{tag}: notify {title} | {message}", flush=True)
    sends = []
    if phone:
        from .links import load_ios_links, send_ios_program
        sends += [lambda link=link: send_ios_program(link, program(2), title=title, message=message,
                                                     sound="default") for link in load_ios_links()]
    if pro:
        from .program_transport import write_daemon_program
        sends.append(lambda: write_daemon_program(program(8), device_path=Path("/Volumes/SidePulse/LEDS.LED"),
                                                  hold_seconds=16))
    errors = []
    for send in sends:
        try:
            send()
        except Exception as exc:
            errors.append(exc)
            print(f"{tag}: delivery failed: {exc}", file=sys.stderr, flush=True)
    if sends and len(errors) == len(sends):
        raise errors[0]


def poll(state: dict, owner: str, me: str, seeded: bool, phone: bool, pro: bool,
         send=notify, save=None) -> dict:
    """One poll. State is saved only after alerts go out, so a failed send retries next minute."""
    save = save or (lambda s: (STATE_PATH.parent.mkdir(parents=True, exist_ok=True),
                               STATE_PATH.write_text(json.dumps(s))))
    draft = copy.deepcopy(state)
    events = tick(draft, owner, me, seeded)
    if events:
        send(events, phone, pro)
    save(draft)
    return draft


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
    seeded = state is not None
    state = state or {"requested": []}
    while True:
        try:
            # ponytail: skipping the poll in Dark Hours defers alerts to the morning; nothing is lost.
            if not load_settings().dark_hours.is_active():
                state = poll(state, args.owner, me, seeded, args.phone, args.pro)
                seeded = True
        except Exception as exc:  # gh/network hiccups: log and retry next minute with the old state
            print(f"pr-watch: {exc}", file=sys.stderr, flush=True)
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
