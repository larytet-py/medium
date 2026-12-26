#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright>=1.50", "beautifulsoup4>=4.12"]
# ///
"""Show lifetime stats of your Medium stories, adjusted for how long each story has been live. Read-only.

  medium_stats.py                  table, best views per day first
  medium_stats.py --sort reads     order by another column
  medium_stats.py --json           the same data as JSON

Signs in with the Chrome profile of the medium-post skill. If MEDIUM_SID is set (the value of the "sid" cookie of a
signed-in medium.com session), it calls the API directly with it and starts no browser.
"""
import argparse, json, os, sys, urllib.error, urllib.request
from datetime import datetime, timezone
from pathlib import Path

API = "https://medium.com/_/graphql"
VIEWER = "query ViewerQuery { viewer { id username } }"
# the query behind https://medium.com/me/stats, without the fields only its layout needs
STORIES = """query UserLifetimeStoryStatsPostsQuery($username: ID!, $first: Int!, $after: String!, $orderBy: UserPostsOrderBy, $filter: UserPostsFilter) {
  user(username: $username) { id postsConnection(first: $first, after: $after, orderBy: $orderBy, filter: $filter) {
    edges { node { id title firstPublishedAt readingTime isLocked totalStats { presentations views reads } } }
    pageInfo { endCursor hasNextPage } } } }"""
FETCH = """async ([url, body]) => {
  const r = await fetch(url, {method: 'POST', credentials: 'include', headers: {'content-type': 'application/json'}, body});
  return [r.status, await r.text()] }"""
SORTS = ["views_per_day", "reads_per_day", "views", "reads", "presentations", "published"]


def fail(message):
    sys.exit("ERROR: " + message)


class NoRedirect(urllib.request.HTTPRedirectHandler):   # never carry the cookie to another address
    def redirect_request(self, *args):
        return None


def http_send(sid):
    if any(c in sid for c in "; \r\n"):
        fail("MEDIUM_SID must be only the value of the sid cookie")
    opener = urllib.request.build_opener(NoRedirect)

    def send(body):
        request = urllib.request.Request(API, body.encode(), {"content-type": "application/json", "cookie": f"sid={sid}",
                                                              "user-agent": "medium-stats/1.0"})
        try:
            with opener.open(request, timeout=30) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode(errors="replace")
        except urllib.error.URLError as error:
            fail(f"cannot reach Medium: {error.reason}")
    return send


def query(send, name, text, variables):
    status, answer = send(json.dumps({"operationName": name, "query": text, "variables": variables}))
    if status != 200:
        blocked = "Just a moment" in answer or "cf-chl" in answer
        fail(f"{name}: HTTP {status}" + (", Cloudflare refused the request; use the Chrome sign-in (unset MEDIUM_SID)" if blocked else ""))
    try:
        result = json.loads(answer)
    except ValueError:
        fail(f"{name}: the answer is not JSON")
    if result.get("errors"):
        fail(f"{name}: " + "; ".join(e.get("message", "?") for e in result["errors"]))
    return result["data"]


def fetch_stories(send):
    viewer = query(send, "ViewerQuery", VIEWER, {}).get("viewer")
    if not viewer or not viewer.get("username"):
        fail("not signed in to Medium, or the session has expired")
    stories, after = [], ""
    while True:
        user = query(send, "UserLifetimeStoryStatsPostsQuery", STORIES,
                     {"username": viewer["username"], "first": 50, "after": after,
                      "orderBy": {"publishedAt": "DESC"}, "filter": {"published": True}})["user"]
        page = user["postsConnection"]
        stories += [edge["node"] for edge in page["edges"]]
        cursor = page["pageInfo"]["endCursor"]
        if not page["pageInfo"]["hasNextPage"]:
            return stories
        if not cursor or cursor == after:
            fail(f"Medium has more stories than the {len(stories)} it returned, but gave no next page")
        after = cursor


def row(node, now):
    published = datetime.fromtimestamp(node["firstPublishedAt"] / 1000, timezone.utc)
    age = (now - published).total_seconds() / 86400
    days = max(age, 1)   # a story a few hours old would get an absurd rate
    stats = node["totalStats"]
    return {"id": node["id"], "title": node["title"], "published": published.isoformat(timespec="minutes"), "days_live": round(age, 1),
            "minutes": round(node["readingTime"]), "member_only": node["isLocked"],
            "presentations": stats["presentations"], "views": stats["views"], "reads": stats["reads"],
            "views_per_day": round(stats["views"] / days, 2), "reads_per_day": round(stats["reads"] / days, 2)}


def table(rows):
    print(f"{'published':10} {'days':>6} {'shown':>7} {'views':>6} {'reads':>6} {'views/d':>8} {'reads/d':>8}  story")
    for r in rows:
        print(f"{r['published'][:10]:10} {r['days_live']:6.1f} {r['presentations']:7} {r['views']:6} {r['reads']:6} "
              f"{r['views_per_day']:8.2f} {r['reads_per_day']:8.2f}  {r['title']}")
    total = {k: sum(r[k] for r in rows) for k in ("presentations", "views", "reads")}
    print(f"{'total':10} {'':6} {total['presentations']:7} {total['views']:6} {total['reads']:6} {'':8} {'':8}  {len(rows)} stories")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sort", choices=SORTS, default=SORTS[0])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--wait", type=int, default=300, help="seconds to wait for the sign-in in Chrome")
    args = parser.parse_args()
    sid = os.environ.get("MEDIUM_SID", "").strip()
    if sid:
        stories = fetch_stories(http_send(sid))
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "medium-post"))
        import medium_post
        from playwright.sync_api import sync_playwright
        medium_post.say = lambda *parts: print(*parts, file=sys.stderr, flush=True)   # keep stdout clean for --json
        with sync_playwright() as play:
            context = medium_post.open_chrome(play).contexts[0]
            medium_post.require_login(context, args.wait)
            page = context.new_page()
            try:
                page.goto("https://medium.com/me/stats", wait_until="domcontentloaded")
                page.wait_for_function("() => !/just a moment/i.test(document.title)", timeout=60000)
                stories = fetch_stories(lambda body: page.evaluate(FETCH, [API, body]))
            finally:
                page.close()
    now = datetime.now(timezone.utc)
    rows = sorted((row(node, now) for node in stories), key=lambda r: r[args.sort], reverse=True)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        table(rows)


if __name__ == "__main__":
    main()
