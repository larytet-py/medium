#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["playwright>=1.50", "beautifulsoup4>=4.12"]
# ///
"""Post an article folder to Medium through a real, signed-in Chrome window.

  medium_post.py login                  open Chrome and wait until you are signed in (once)
  medium_post.py check  ARTICLE         validate the article and its meta.json, no browser
  medium_post.py post   ARTICLE         create or update the draft, set SEO, add the friend link
  medium_post.py post   ARTICLE --publish   the same, then publish (or republish) it

ARTICLE is a folder with one .html file, or the .html file itself. Next to it:
  thumbnail.png   goes to the top, under the title (optional)
  meta.json       {"seo_title": "", "seo_description": "", "subtitle": "", "topics": ["", ...]}
  medium.json     written by this script: story id, URL, friend link. Its presence means "update, don't create".
"""
import argparse, base64, json, mimetypes, os, re, subprocess, sys, time, urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from bs4 import BeautifulSoup, Comment

PROFILE = Path(os.environ.get("MEDIUM_POST_PROFILE", "~/.config/medium-post/chrome")).expanduser()
PORT = int(os.environ.get("MEDIUM_POST_PORT", "9377"))
FRIEND_TEXT = "Not a Medium member? Read this story for free."
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def say(*parts):
    print(*parts, flush=True)


def fail(message):
    sys.exit("ERROR: " + message)


# ---------- the article ----------

class Article:
    def __init__(self, target):
        target = Path(target).expanduser().resolve()
        if target.is_dir():
            pages = sorted(target.glob("*.html"))
            if len(pages) != 1:
                fail(f"{target} has {len(pages)} .html files, pass the one to post: {[p.name for p in pages]}")
            target = pages[0]
        if not target.is_file():
            fail(f"no such article: {target}")
        self.path, self.dir = target, target.parent
        named = self.dir / f"{target.stem}.meta.json"
        self.meta_path = named if named.exists() else self.dir / "meta.json"
        # several articles may share a folder: then the state file carries the article name
        single = len(list(self.dir.glob("*.html"))) == 1
        self.state_path = self.dir / ("medium.json" if single else f"{target.stem}.medium.json")
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}
        self.meta = json.loads(self.meta_path.read_text()) if self.meta_path.exists() else {}
        soup = BeautifulSoup(target.read_text(encoding="utf-8"), "html.parser")
        self.body = soup.body or soup
        for tag in self.body(["script", "style", "link", "meta", "title"]):
            tag.decompose()
        for comment in self.body.find_all(string=lambda s: isinstance(s, Comment)):
            comment.extract()
        heading = self.body.find("h1")
        if not heading:
            fail("the article has no <h1> title")
        self.title = heading.get_text(" ", strip=True)
        self.thumbnail = next((p for p in (self.dir / f"{target.stem}-thumbnail.png", self.dir / "thumbnail.png") if p.exists()), None)
        if self.thumbnail and not any(self.local(i) == self.thumbnail for i in self.body.find_all("img")):
            figure = soup.new_tag("figure")
            figure.append(soup.new_tag("img", src=self.thumbnail.name, alt=self.meta.get("thumbnail_alt", "")))
            heading.insert_after(figure)
        self.soup = soup

    def local(self, img):
        src = img.get("src", "")
        return None if re.match(r"https?:|data:", src) else (self.dir / src).resolve()

    def images(self):
        return list(dict.fromkeys(p for p in map(self.local, self.body.find_all("img")) if p))

    def problems(self):
        errors, warnings = [], []
        for path in self.images():
            if not path.is_file():
                errors.append(f"image not found: {path}")
            elif path.suffix.lower() not in IMAGE_TYPES:
                errors.append(f"Medium does not take {path.suffix} images, export a PNG: {path.name}")
            elif path.stat().st_size > 25_000_000:
                errors.append(f"image over 25 MB: {path.name}")
        if self.body.find("table"):
            errors.append("Medium has no tables, turn them into an image or a list")
        title, text, topics = (self.meta.get(k) for k in ("seo_title", "seo_description", "topics"))
        if not title or not text or not topics:
            errors.append(f"{self.meta_path.name} needs seo_title, seo_description and topics")
        if title and not 40 <= len(title) <= 60:
            warnings.append(f"seo_title is {len(title)} characters, aim for 40-50")
        if text and not 140 <= len(text) <= 156:
            warnings.append(f"seo_description is {len(text)} characters, aim for 140-156")
        if topics and len(topics) > 5:
            errors.append("Medium takes at most five topics")
        if not self.meta.get("subtitle"):
            warnings.append("no subtitle: Medium will use the first paragraph in previews")
        elif len(self.meta["subtitle"]) > 140:
            errors.append("subtitle is over 140 characters")
        if not self.thumbnail:
            warnings.append("no thumbnail.png")
        return errors, warnings

    def html(self, uploaded, friend_link):
        body = BeautifulSoup(str(self.body), "html.parser")
        for img in body.find_all("img"):
            path = self.local(img)
            if path:
                img["src"] = uploaded[path]
        for quoted in body.select("blockquote > p:only-child"):   # the inner <p> leaves an empty line
            quoted.unwrap()
        for quote in body.find_all("blockquote"):
            for edge in (quote.contents[:1] + quote.contents[-1:]):
                if isinstance(edge, str) and not edge.strip():
                    edge.extract()
        for pre in body.find_all("pre"):   # <pre><code> would show up as inline code inside the block
            pre.string = pre.get_text().strip("\n")
        if friend_link:
            line = body.new_tag("p")
            em, link = body.new_tag("em"), body.new_tag("a", href=friend_link)
            link.string = FRIEND_TEXT
            em.append(link)
            line.append(em)
            anchor = body.find("h1")
            after = anchor.find_next_sibling()
            (after if after and after.name == "figure" else anchor).insert_after(line)
        inner = (body.body or body)
        return "".join(str(child) for child in inner.children if str(child).strip())

    def save_state(self, **values):
        self.state.update(values)
        self.state_path.write_text(json.dumps(self.state, indent=2) + "\n")


# ---------- the browser ----------

def chrome_running():
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=2).read()
        return True
    except OSError:
        return False


def open_chrome(play, url="https://medium.com/me/stories/drafts"):
    if not chrome_running():
        PROFILE.mkdir(parents=True, exist_ok=True)
        PROFILE.chmod(0o700)
        subprocess.Popen(["google-chrome", f"--user-data-dir={PROFILE}", f"--remote-debugging-port={PORT}", "--remote-debugging-address=127.0.0.1",
                          "--no-first-run", "--no-default-browser-check", "--window-size=1300,1000", url],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        for _ in range(60):
            if chrome_running():
                break
            time.sleep(0.5)
        else:
            fail("Chrome did not start")
    return play.chromium.connect_over_cdp(f"http://127.0.0.1:{PORT}")


def signed_in(context):
    # Medium gives every visitor a uid cookie; for visitors it starts with "lo_"
    names = {c["name"]: c["value"] for c in context.cookies("https://medium.com")}
    return bool(names.get("sid")) and not names.get("uid", "lo_").startswith("lo_")


def require_login(context, wait_seconds):
    deadline, told = time.time() + wait_seconds, False
    while not signed_in(context):
        if not told:
            say("Sign in to Medium in the Chrome window that just opened. Waiting ...")
            told = True
        if time.time() > deadline:
            fail("not signed in; run: medium_post.py login")
        time.sleep(2)


PASTE = """([html, files]) => {
  const data = new DataTransfer();
  for (const f of files) data.items.add(new File([Uint8Array.from(atob(f.b64), c => c.charCodeAt(0))], f.name, {type: f.type}));
  if (html) { data.setData('text/html', html); data.setData('text/plain', 'article'); }
  const node = getSelection().anchorNode, target = node && (node.nodeType === 1 ? node : node.parentElement);
  if (!target || !target.closest('[contenteditable=true]')) return 'the cursor is not in the editor';
  const event = new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true});
  target.dispatchEvent(event);
  return event.defaultPrevented ? '' : 'the editor ignored the paste';
}"""
IMAGES = "() => [...document.querySelectorAll('.graf--figure img')].map(i => i.src)"
OUTLINE = """() => [...document.querySelectorAll('.graf')].map(g => {
  const copy = g.cloneNode(true); copy.querySelectorAll('button, select, [contenteditable=false]').forEach(x => x.remove());
  return [g.tagName, copy.textContent, !!g.querySelector('img')] })"""


def open_editor(page, story):
    page.goto(f"https://medium.com/p/{story}/edit" if story else "https://medium.com/new-story", wait_until="domcontentloaded")
    page.wait_for_selector(".graf--title, h3.graf", timeout=45000)
    page.wait_for_timeout(1500)


def clear_editor(page):
    page.locator(".graf--title, h3.graf").first.click()
    for _ in range(3):
        page.keyboard.press("Control+a")
        page.keyboard.press("Backspace")
        page.wait_for_timeout(400)
        if not page.evaluate(IMAGES) and not "".join(t for _, t, _ in page.evaluate(OUTLINE)).strip("\u200b\n "):
            return
    fail("could not empty the editor")


def paste(page, html="", files=()):
    problem = page.evaluate(PASTE, [html, list(files)])
    if problem:
        fail(problem)


def wait_saved(page):
    page.wait_for_timeout(2500)
    page.wait_for_function("() => [...document.querySelectorAll('span')].some(e => !e.children.length && e.textContent.trim() === 'Saved')", timeout=60000)


def upload(page, path):
    before = set(page.evaluate(IMAGES))
    kind = mimetypes.guess_type(path.name)[0]
    paste(page, files=[{"name": path.name, "type": kind, "b64": base64.b64encode(path.read_bytes()).decode()}])
    for _ in range(240):
        new = [s for s in page.evaluate(IMAGES) if s not in before and re.match(r"https://(cdn-images-1|miro)\.medium\.com/", s)]
        if new:
            say("  uploaded", path.name)
            page.keyboard.press("ArrowDown")
            page.keyboard.press("Enter")
            page.wait_for_timeout(500)
            return new[0]
        page.wait_for_timeout(500)
    fail(f"upload of {path.name} did not finish")


def squash(text):
    return re.sub(r"[\s\u200b\ufeff]+", "", text).translate(str.maketrans("‘’“”–—", "''\"\"--")).replace("…", "...").replace("--", "-")


def verify(page, html):
    """The editor must hold every block of text, in order, and every image."""
    outline = page.evaluate(OUTLINE)
    have = squash("".join(text for _, text, _ in outline))
    source = BeautifulSoup(html, "html.parser")
    position = 0
    for block in source.find_all(["h1", "h2", "h3", "h4", "p", "pre", "li", "blockquote", "figcaption"]):
        if block.find(["p", "li", "blockquote"]):
            continue
        want = squash(block.get_text())
        found = have.find(want, position)
        if want and found < 0:
            fail(f"text missing in the draft: {block.get_text()[:80]!r}")
        position = max(position, found + len(want)) if want else position
    images, wanted = sum(1 for *_, image in outline if image), len(source.find_all("img"))
    if images != wanted:
        fail(f"{images} images in the draft, expected {wanted}")
    say(f"  draft verified: {len(outline)} blocks, {images} images")


def open_settings(page, story):
    page.goto(f"https://medium.com/p/{story}/settings", wait_until="domcontentloaded")
    page.get_by_text("Friend Link", exact=True).first.wait_for(timeout=45000)
    page.wait_for_timeout(1500)


def friend_link(page, story):
    find = """story => [...document.querySelectorAll('p, input')].map(e => e.value || e.textContent.trim())
      .find(t => t.startsWith('https://') && t.includes(story) && /source=friends_link&sk=[0-9a-f]{16,}$/.test(t)) || null"""
    try:
        return page.wait_for_function(find, arg=story, timeout=30000).json_value()
    except Exception:
        fail("friend link not found on the settings page")


def set_seo(page, story, meta):
    for label, value in (("SEO Title", meta["seo_title"]), ("SEO Description", meta["seo_description"])):
        field = page.locator(f"xpath=//*[normalize-space(text())='{label}']/following::*[self::input or self::textarea][1]")
        if field.input_value() == value:
            continue
        field.fill(value)
        page.locator(f"xpath=//*[normalize-space(text())='{label}']/following::button[normalize-space()='Save'][1]").click()
        page.wait_for_timeout(2000)
    open_settings(page, story)
    for label, value in (("SEO Title", meta["seo_title"]), ("SEO Description", meta["seo_description"])):
        got = page.locator(f"xpath=//*[normalize-space(text())='{label}']/following::*[self::input or self::textarea][1]").input_value()
        if got != value:
            fail(f"{label} was not saved: {got!r}")
    say("  SEO title and description saved")


def set_topics(page, topics):
    for button in page.get_by_role("button", name=re.compile("^Remove ")).all()[::-1]:
        button.click()
        page.wait_for_timeout(300)
    for topic in topics:
        box = page.locator("input[aria-label='Add a topic...'], input[aria-label='Add more topics...']").first
        box.click()
        box.press_sequentially(topic, delay=40)
        options = page.get_by_role("option")
        options.first.wait_for(timeout=15000)
        page.wait_for_timeout(1500)
        exact = options.filter(has_text=re.compile(rf"^\s*{re.escape(topic)} \([\d.,]+[KM]?\)\s*$", re.I))
        if exact.count():
            exact.first.click()
        else:
            say(f"warning: {topic!r} is not an existing Medium topic, adding it as new")
            options.first.click()
        page.get_by_role("button", name=re.compile(rf"^Remove {re.escape(topic)}$", re.I)).wait_for(timeout=10000)
    say("  topics:", ", ".join(topics))


def sk(link):
    return parse_qs(urlparse(link or "").query).get("sk", [""])[0]


def write_story(page, article, story, uploaded, link):
    html = article.html(uploaded, link)
    open_editor(page, story)
    clear_editor(page)
    last_save = [time.time()]
    # the editor saves a long story in many small requests, and shows an old "Saved" between them
    page.on("request", lambda request: last_save.__setitem__(0, time.time()) if request.method == "POST" and story in request.url else None)
    paste(page, html)
    page.wait_for_timeout(3000)
    verify(page, html)
    deadline = time.time() + 120
    while time.time() - last_save[0] < 6 and time.time() < deadline:
        page.wait_for_timeout(500)
    wait_saved(page)
    open_editor(page, story)   # what the server has, not what the editor shows
    count = len(BeautifulSoup(html, "html.parser").find_all("img"))
    try:
        page.wait_for_function("count => document.querySelectorAll('.graf--figure img').length >= count", arg=count, timeout=20000)
    except Exception:
        fail("Medium saved only a part of the story, run the script again")
    verify(page, html)


def publish(page, article, notify):
    published = bool(article.state.get("published"))
    page.get_by_role("button", name=re.compile(r"^(Publish|Save and publish)$")).first.click()
    if not published:
        title = page.get_by_label("Story preview title")
        title.wait_for(timeout=30000)
        title.fill(article.title[:100])
        if article.meta.get("subtitle"):
            page.get_by_label("Story preview subtitle").fill(article.meta["subtitle"])
        set_topics(page, article.meta["topics"])
        box = page.locator("input[type=checkbox]").first
        if box.count() and box.is_checked() != notify:
            box.evaluate("e => e.click()")   # the real checkbox is hidden outside the viewport
            page.wait_for_timeout(1000)
        if not notify and (not box.count() or box.is_checked()):
            fail("could not turn off the email to subscribers, not published")
        page.get_by_role("button", name="Publish", exact=True).click()
    page.wait_for_url(lambda url: "/edit" not in url and "/submission" not in url, timeout=60000)
    page.wait_for_timeout(3000)
    return page.url.split("?")[0]


def post(args):
    from playwright.sync_api import sync_playwright
    article = Article(args.article)
    report(article)
    with sync_playwright() as play:
        context = open_chrome(play).contexts[0]
        require_login(context, 600)
        page = context.new_page()
        page.set_viewport_size({"width": 1280, "height": 1000})
        story = args.story or article.state.get("story")
        say("editing story", story) if story else say("creating a new draft")
        open_editor(page, story)
        if article.state.get("published") and not args.publish:
            fail("this story is already published; editing it needs --publish")
        uploaded = {}
        if not story:
            page.locator(".graf--title, h3.graf").first.click()
            page.keyboard.type(article.title)
            page.keyboard.press("Enter")
            page.wait_for_url(re.compile(r"/p/[0-9a-f]+/edit"), timeout=60000)
            story = re.search(r"/p/([0-9a-f]+)/edit", page.url)[1]
            article.save_state(story=story)
            say("  draft created:", story)
        else:
            clear_editor(page)
            page.keyboard.type(article.title)
            page.keyboard.press("Enter")
        for path in article.images():
            uploaded[path] = upload(page, path)
        wait_saved(page)
        open_settings(page, story)
        link = friend_link(page, story)
        set_seo(page, story, article.meta)
        write_story(page, article, story, uploaded, link)
        article.save_state(story=story, friend_link=link, draft_url=f"https://medium.com/p/{story}/edit")
        if not args.publish:
            say("DRAFT READY:", article.state["draft_url"])
            page.close()
            return
        url = publish(page, article, not args.no_notify)
        article.save_state(published=True, url=url)
        say("PUBLISHED:", url)
        open_settings(page, story)
        final = friend_link(page, story)
        if sk(final) != sk(link):
            say("the friend link changed on publishing, updating the story")
            write_story(page, article, story, uploaded, final)
            publish(page, article, False)
        article.save_state(friend_link=final)
        say("FRIEND LINK:", final)
        page.close()


def report(article):
    errors, warnings = article.problems()
    for warning in warnings:
        say("warning:", warning)
    if errors:
        fail("\n       ".join(errors))
    say(f"{article.title!r}: {len(article.images())} images, thumbnail {'yes' if article.thumbnail else 'no'}")


def login(_):
    from playwright.sync_api import sync_playwright
    with sync_playwright() as play:
        context = open_chrome(play, "https://medium.com/m/signin").contexts[0]
        require_login(context, 900)
    say("SIGNED IN. The session is kept in", PROFILE)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("login")
    commands.add_parser("check").add_argument("article")
    p = commands.add_parser("post")
    p.add_argument("article")
    p.add_argument("--publish", action="store_true", help="publish or republish, visible to everyone")
    p.add_argument("--story", help="use this existing story id instead of creating a draft")
    p.add_argument("--no-notify", action="store_true", help="do not email subscribers on first publish")
    args = parser.parse_args()
    {"login": login, "check": lambda a: report(Article(a.article)), "post": post}[args.command](args)


if __name__ == "__main__":
    main()
