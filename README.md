# Spotify Network Analysis

Maps who follows whom on Spotify and lets you explore the result as an interactive graph with everybody's picture and name.

A browser (Selenium + Chrome) reads public profile pages, the people and follow links are stored once each in a local SQLite database, and NetworkX powers the analysis.

## Disclaimer
This is an unofficial personal and educational project. It is not affiliated with, endorsed by or supported by Spotify, and "Spotify" is a trademark of Spotify AB.

- **Terms of Service.** The tool reads profile pages in a browser the way a visitor would, but automated access may be against Spotify's Terms of Service. Whether and how you use it is your decision and your responsibility. Keep the built-in pacing; do not try to get around rate limits.
- **Privacy.** The data it collects (names, pictures, who follows whom) describes real people. Use it only for your own analysis, keep it on your own machine, and do not publish, share or sell it. Depending on where you live, laws such as GDPR or KVKK may apply to you. Nothing under `data/` is part of this repository.
- **Guesses, not facts.** Friend groups, "closest people" and bot detection are estimates from partial data. Closed profiles hide their lists, so missing links are common. Do not treat a result as a statement about a real person.
- **No warranty.** The software is provided as is, without warranty of any kind. Spotify can change its pages at any time and break it. The authors accept no liability for any use of it.

## Features
- **No login needed** for public profiles, so no password or session has to be stored at all.
- **Every person stored once.** Share links, `spotify:user:` URIs and encoded links all reduce to one ID, and every follow link is kept once.
- **Fast and resumable.** Several browser sessions crawl in parallel, known profiles are never opened again, and progress is saved as it goes. Stop with Ctrl+C and run the same command to continue. If the computer sleeps, the crawl pauses; on waking it opens fresh browser sessions and carries on by itself.
- **Polite.** When Spotify answers "too many requests", all sessions pause and then carry on.
- **Interactive graph view** (`visualize`): pictures, names, search, groups, mutual follows and a detail panel per person.
- **Analysis**: network summary and rankings (`stats`), triangles (`analyze-loops`), GraphML export for Gephi (`export-graph`).

## Prerequisites
- macOS or Linux with Python 3.10+
- Google Chrome. Selenium downloads the matching driver by itself.

## Quick Start
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
spotify-graph scrape https://open.spotify.com/user/<profile_id> --depth 1
spotify-graph visualize --open
```
`python -m spotify_graph.cli ...` works too after the install.

## Crawling
```bash
spotify-graph scrape <profile id, link or share link> --depth 1
```
- Followers are traversed breadth-first up to `--depth` hops. Depth 1 reads the starting profile's followers and each follower's followers.
- Spotify limits how fast pages can be opened: about one page every 2 seconds in testing. The crawler keeps a steady pace just under that, widens it when Spotify answers "too many requests", and shows a progress bar with the time left. More `--workers` (default 3) therefore do not make it faster.
- Only the starting profile's own page is opened. Everybody else is read straight from their lists: one page per person signed out, two signed in. `--counts` also opens each profile page to record Spotify's follower counts, at the cost of one more page per person.
- Depth 1 is usually what you want for your own network: it reads you and everybody linked to you, which gives all links among your friends. Depth 2 also opens every friend of a friend, often hundreds of profiles.
- `--max-profiles N` stops after opening N profiles. Run again to continue.
- `--refresh` re-reads profiles that are already stored.
- From lists with `FOLLOWERS_DOWNLOAD_LIMIT` (250) or more people, only links to people already in the graph are kept, so a popular account does not flood it with strangers. The profile you start from is always read in full. Spotify itself shows at most 1000 people per list.
- A page that fails to load is not recorded as private or empty. It is retried on the next run.

Signed out, only follower lists of open profiles can be read. A closed profile (one that hides its followers and following lists) looks empty, and Spotify never shows "following" lists to signed-out visitors. To crawl your own closed profile, sign in as described below. With `--login` the crawl is a hybrid, because Spotify limits a signed-in account far more tightly than anonymous visitors. Your login is used only where it shows more: your own profile, and "following" lists. Everybody else's public follower list is read signed out, at full pace. `--following` chooses whose following lists are read: `root` (only you), `friends` (the default: you and everybody directly linked to you), `all` (everybody, slow) or `none`.

### Signing in (optional)
Needed for your own closed profile, and it also adds "following" lists to the graph. Other people's closed profiles stay hidden either way.
```bash
spotify-graph login                      # opens a window, you log in by hand
spotify-graph scrape <profile> --login   # reuses the saved session
```
The session is saved to `data/cookies.json`, readable only by your user. Signing in by hand means your password is never written to a file. `--auto-login` fills the form from `.env` instead, which is less safe and breaks whenever Spotify changes its login page.

## The app (best for large networks)

```bash
(cd server && cargo build --release)         # once: builds the server (needs Rust)
(cd web && npm install && npm run build)     # once: builds the pages (needs Node 20+)
spotify-graph serve                          # opens http://127.0.0.1:8765
```

A small server on your own computer reads the database and the browser asks it only for what is on screen. Half a million people load in a few seconds.

- **Everybody at once.** Each dot is a person, coloured by group and drawn with the graphics card. Zoom in and the links, names and pictures of that neighbourhood appear.
- **Search** by name or by pasting a profile link.
- **A person's panel** shows mutual follows, followers and following, their friend circles, the closest people they are not linked to yet, and a note when Spotify did not show everything.
- **Routes** between two people: the shortest ones, optionally one step longer, and the ways round a direct link. Routes never pass through bots.
- **Analyses** of the whole network: an overview in numbers and charts (how far apart people are, how many links they have, how big the groups are), the groups and which other groups each is most tied to, the most followed people, the people with the most two-way follows, and the bridges between groups.
- **Steps from a person.** One click rearranges everybody into rings around a person, one ring for each step away, with the groups as coloured wedges and a count for every ring.
- **Compare the ways of grouping.** One panel puts the five groupings side by side: what each is good for, how many groups it finds, how big the largest is, and where the chosen person lands in each.
- **Five shapes.** *Bubbles* packs the groups as tidy discs. *Blocks* lines them up as squares from the biggest down, the easiest way to compare sizes. *Wheel* makes every group a slice of one disc, best connected people at the hub. *Clouds* lets groups blur into each other where they meet. *Universe* draws every group as a glowing spiral galaxy over a field of stars. Switch at the bottom of the app.
- **Movement.** The dots fly from one arrangement to the next, the chosen person pulses and routes flow in their direction. All of it is switched off when your system asks for reduced motion.
- **Live while crawling.** The app re-reads the database every 10 minutes when it has grown (`--refresh-minutes`), or when you press "update now".

### How people are grouped

Groups are found by **label spreading**. Everybody starts with a label of their own and then, again and again, takes the label that the largest share of their ties carries. Tight groups agree on one label quickly, and labels stop at the thin places between groups. Two additions keep the result useful on a large network: a label's pull weakens as it grows (more firmly for whole groups than for single people), so no group swallows the rest, and the small groups of one round become the single points of the next, so they can join into larger ones; of those rounds, the app keeps the one with the fewest groups among those that leave nearly as many ties inside groups (beyond what chance would give) as the best round. Label spreading is sensitive to small changes, so the groups can shift when new data is loaded. What counts as a tie is your choice, at the bottom of the app:

| Group by | What a tie is | Good for |
| --- | --- | --- |
| Every link counts the same | A follow in either direction, weight 1 | The broad map: who sits in whose audience |
| Closer ties count more | Mutual follows count double, and each connection two people share adds half again (up to 8) | Communities built on real closeness rather than on one popular account |
| Only people who follow each other | Mutual follows only, strengthened by shared connections | Likely real friend groups; everybody else is set aside in grey |
| Unbalanced spreading | Every link, with nothing holding big labels back | Seeing the one large mass and the thousands of small tight groups around it |
| Core layers | No ties at all: peel away everybody with one connection, then with two, and so on; your layer is the round you fall off in | Telling the dense heart of the network from its fringe, whoever you know |

Bots are left out of every grouping. A person's **friend circles** are found by plain label spreading among that person's own connections. **Closest people** are ranked by shared connections, where a shared connection who knows few people counts for more than one who knows thousands (Adamic-Adar). A mutual follow can only be seen when both people's lists were read, so the two-way groupings get better the deeper the crawl goes.

The server listens on `127.0.0.1` only, refuses requests addressed to any other host name, and never writes to the database. Code: `server/` (Rust) and `web/` (plain TypeScript and WebGL, no framework).

## Exploring the result

`spotify-graph visualize` writes the same network as one self-contained HTML file instead. It needs nothing running, but gets heavy beyond roughly 100,000 people (`--min-links 2` leaves out the loose ends).

```bash
spotify-graph visualize --open     # data/graph.html
spotify-graph route "Ann" "Bob"     # how Ann reaches Bob: shortest route and other ways
spotify-graph closest "Ann"        # who shares the most connections with Ann
spotify-graph groups               # friend groups
spotify-graph stats                # size, groups, best-connected people
spotify-graph analyze-loops        # triangles, full list in data/loops.txt
spotify-graph export-graph         # data/graph.graphml for Gephi or Cytoscape
```
The graph view is a single HTML file. It has two screens:

- **Selected people** (the start screen). Search for someone and click them: only they and the people around them are drawn. "+ Add a person" puts up to four people in the same picture, with the routes between them in green. Clicking a friend group draws just that group.
- **Whole network.** Everybody at once, drawn by the graphics card (WebGL, via sigma.js): dots coloured by friend group, names appearing as you zoom in. Tens of thousands of people are fine. The arrangement runs for up to 45 seconds and then stops; "Rearrange" runs it again. Without WebGL the page falls back to drawing the best-connected people only.
 Circle size shows how many people in the network follow someone, colour shows the group they belong to, and a thick two-way line is a mutual follow. Click a person to see their counts and who they follow. With a large network only the best-connected people are drawn at first (the "Draw" menu changes how many); anyone you search for or click is added with their links.

- **Routes.** Click a person, choose "Find a route from this person", then click or search the person to reach. The page lists every shortest route and some longer ones; click a route to highlight it. "Only along follows" keeps routes where each person follows the next.
- **Friend groups.** The "Friend groups" tab lists small groups of people who are densely linked to each other (at most about 40 people; bigger ones are split). Everyone in a group has at least two links inside it, so people who only follow one popular account are in no group. A person's panel lists the groups they touch. Click one to see only that group.
- **Closest people.** A person's panel lists who shares the most connections with them, including people they are not linked to yet.

People can be named by profile link, id or part of their name in the `route` and `closest` commands.

### Bots
Follow-bots follow huge numbers of strangers, so they appear in everybody's follower list and would join unrelated people together. A profile is treated as a bot when it follows 5,000 or more accounts, when its name starts with `!` (a trick to appear first in lists), or when it follows several people here and none of the ones that can be checked follow back. Bots are hidden on the page unless you tick "Show bot-like profiles" (a search still finds them), and they are kept out of friend groups, routes and "closest people".

The guess can be wrong, so your word overrules it:
```bash
spotify-graph bots                  # who is treated as a bot, and why
spotify-graph mark-bot "name or id"    # treat as a bot
spotify-graph unmark-bot "name or id"  # treat as a real person (--auto: back to the guess)
```
Rebuild the page with `spotify-graph visualize` afterwards. The page needs an internet connection to load the pictures and the drawing libraries (vis-network, sigma.js and graphology, each pinned by integrity hash).

## Where data lives
| Path | Content |
| --- | --- |
| `data/graph.db` | All people and follow links, in one SQLite database. Data from older versions in `data/master/*.json` is imported the first time and then left alone as a backup |
| `data/results/<time>_<name>/` | What one crawl touched |
| `data/archive/<time>/` | Copy of the master files after each crawl |
| `data/cookies.json` | Saved session, only if you signed in |

Files are written atomically, so an interrupted run cannot leave a half-written file. A damaged file is reported and never overwritten. Data written by older versions is cleaned up on load: duplicate people and links are merged.

## Settings (`.env`, all optional)
See `.env.example`. The useful ones are `CRAWL_WORKERS`, `FOLLOWERS_DOWNLOAD_LIMIT`, `PAGE_TIMEOUT_SECONDS` and `REQUEST_DELAY_SECONDS`.

## Development
```bash
pytest
```
Tests run without a browser. Page selectors live in `src/spotify_graph/crawlers/profile_page.py`; if Spotify changes its site, that is the file to adjust.

## Security & Compliance
- `data/` and `.env` are ignored by git and created with owner-only permissions. Treat `data/cookies.json` like a password.
- Names and pictures from other people's profiles are treated as untrusted: the graph view never inserts them as HTML and runs under a strict content security policy.
- The data describes real people. Keep it private and do not publish it.
- Automated access may violate Spotify's Terms of Service. Proceed only if you accept that risk.

<img width="525" height="475" alt="image" src="https://github.com/user-attachments/assets/c65ba924-b3d1-44ff-a94a-87bfd4f55706" />
