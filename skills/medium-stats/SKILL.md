---
name: medium-stats
description: Show the user's Medium story stats - presentations, views, reads, publish date, and views and reads per day adjusted for how long each story has been live. Use when the user asks which of their Medium articles are popular, getting traction or underperforming, or asks for their Medium stats. Uses a signed-in Chrome profile or a session cookie, not browser tools.
---

# Medium story stats

Run `medium_stats.py` (next to this file). It makes the same API call as https://medium.com/me/stats and changes nothing
on Medium.

- `medium_stats.py` prints a table, best views per day first.
- `--sort views_per_day|reads_per_day|views|reads|presentations|published` changes the order.
- `--json` prints the same data for further work, with story ids and the member-only flag.

## Sign-in

- **Chrome (default):** uses the profile of the `medium-post` skill, which must sit next to this one. When it is signed
  out, a window opens and the script waits. The user signs in; never type their password.
- **Session token:** if `MEDIUM_SID` is set, the script calls the API directly and starts no browser. Medium has no JWT
  for this: the value is the `sid` cookie of a signed-in medium.com session. It gives full access to the account, so the
  user sets it in their own shell. Never ask them to paste it in chat, print it, pass it as an argument or commit it.

## Reading the numbers

- All counts are lifetime totals, and the per-day columns are averages since publication. Stories under a day old count
  as one day.
- New stories get a launch spike, so a high rate in the first days is not yet traction. Say so, and say when the counts
  are too small to rank.
- Many presentations with few views points at the title or thumbnail. Many views with few reads points at the opening.
- This API gives no monthly numbers per story. They are on each story's own page, `https://medium.com/me/stats/post/ID`.

The API is internal to Medium. If a query fails with a GraphQL error, compare it with what the stats page sends now.
