---
name: medium-post
description: Post or update an article on Medium from a local HTML file or folder - images, thumbnail, SEO title and description, topics, friend link, publish. Use when the user asks to post, publish, republish or update an article on Medium, or to prepare its SEO. Drives a separate signed-in Chrome with a Python script, not with browser tools.
---

# Post an article to Medium

`medium_post.py` (next to this file) does all the browser work. Do not drive Chrome by hand for this.

## Input

A folder with one `.html` file, or the path of the `.html` file. Images are referenced from the HTML with relative
paths. Next to the HTML:

- `thumbnail.png` goes under the title. If several articles share the folder, `<name>-thumbnail.png`.
- `meta.json` (or `<name>.meta.json` when several articles share the folder), see below.
- `medium.json` / `<name>.medium.json` is written by the script: story id, URL, friend link. Keep it. With it the script
  updates the story, without it the script creates a new one.

## Steps

1. Read the article. If `meta.json` is missing or incomplete, write it from the article's real content:

   ```json
   {"seo_title": "40-50 characters, with the words people search for",
    "seo_description": "140-156 characters, says what the reader gets",
    "subtitle": "hook for previews, at most 140 characters",
    "topics": ["up to five existing Medium topics, most specific first"]}
   ```

   Count characters with the script's `check`, never by eye. Do not claim anything the article does not say.
2. `medium_post.py check ARTICLE`. Fix errors. Tables and SVG images must become PNG images or lists.
3. If the user asked to publish: `medium_post.py post ARTICLE --publish`. Otherwise, or when they asked for a draft or a
   preview, run it without `--publish` and give them the draft link. Publishing is public and emails subscribers
   (`--no-notify` turns the email off), so never add `--publish` on your own.
4. Report the URL, the friend link, the SEO texts and topics used, and any warning the script printed.

## Good to know

- **Sign-in:** the script uses its own Chrome profile in `~/.config/medium-post/chrome`. When it is signed out it opens
  the window and waits. The user signs in; never type their password or copy cookies from their normal browser.
- **Friend link:** it exists before the first publish, so the script puts it under the thumbnail in the draft. After
  publishing it compares the link and republishes only if it changed.
- **Existing stories:** for one that was not posted by the script pass `--story ID` (the hex at the end of its URL). The
  script replaces the whole text with the local HTML, so edits made on Medium only are lost: tell the user first.
  If that story is already public, put `{"story": "ID", "published": true}` in the state file instead.
- **Failures:** the script stops with `ERROR:` and leaves the draft and the tab open. It checks that every block of text
  and every image arrived before it publishes. If a button or field is not found, Medium changed its page: fix the
  selector in the script, test on a draft, and commit.
