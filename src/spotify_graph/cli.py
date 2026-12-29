from __future__ import annotations

import logging
import re
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

import typer

from spotify_graph.analysis.graph_builder import build_display_graph, export_graphml
from spotify_graph.analysis.loops import find_triangles
from spotify_graph.analysis.metrics import compute_metrics, top_people
from spotify_graph.analysis.paths import PersonNotFound, closest_people, find_person, find_routes, friend_groups, step_kind
from spotify_graph.analysis.viewer import write_viewer
from spotify_graph.config import PROJECT_ROOT, Settings, get_settings
from spotify_graph.crawlers.auth import SpotifyWebAuthenticator
from spotify_graph.crawlers.cookies import load_cookies, save_cookies
from spotify_graph.crawlers.crawler import ScraperPool, SpotifyGraphCrawler
from spotify_graph.crawlers.profile_page import ProfilePageScraper, SessionExpired
from spotify_graph.crawlers.webdriver import build_chrome_driver
from spotify_graph.ids import canonical_profile_id
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn, TimeElapsedColumn, TimeRemainingColumn

from spotify_graph.logging import configure_logging, console, get_logger
from spotify_graph.models.profile import utcnow
from spotify_graph.storage.json_store import StoreError, write_json_atomic
from spotify_graph.storage.sqlite_store import SqliteGraphStore
from spotify_graph.storage.repository import GraphRepository
from spotify_graph.storage.run_recorder import RunRecorder

app = typer.Typer(add_completion=False, help="Map Spotify follower networks and explore them.")
LOGGER = get_logger(__name__)
DEFAULT_COOKIE_FILE = Path("data/cookies.json")


def normalize_profile_identifier(identifier: str) -> str:
    """Reduce a profile link, share link, URI or ID to the bare profile ID."""
    profile_id = canonical_profile_id(identifier)
    if not profile_id:
        raise typer.BadParameter(f"{identifier!r} is not a Spotify profile link or ID")
    return profile_id


def root_url(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return url


def _fail(message: str) -> "typer.Exit":
    typer.secho(message, err=True, fg=typer.colors.RED)
    return typer.Exit(code=1)


def _load_settings() -> Settings:
    try:
        return get_settings()
    except Exception as exc:  # noqa: BLE001
        raise _fail(f"Failed to load settings: {exc}")


def ensure_session(
    settings: Settings,
    *,
    cookie_path: Path,
    manual_login: bool,
    headless: bool,
    use_cookies: bool = True,
    save: bool = True,
) -> None:
    """Make sure ``cookie_path`` holds a working Spotify session.

    Stored cookies are tried first. Only if they no longer work is a login
    performed, and a manual login always happens in a visible window.
    """
    base = root_url(settings.spotify_base_url)
    needs_window = manual_login or not settings.has_credentials

    driver = build_chrome_driver(headless=headless, settings=settings)
    try:
        auth = SpotifyWebAuthenticator(driver, settings=settings)
        if use_cookies and load_cookies(driver, cookie_path, base_domain=base) and auth.is_logged_in():
            typer.secho("Signed in with stored cookies", fg=typer.colors.GREEN)
            return
        if needs_window and headless:
            driver.quit()
            driver = build_chrome_driver(headless=False, settings=settings)
            auth = SpotifyWebAuthenticator(driver, settings=settings)
            typer.secho("Opening a browser window. Log in to Spotify there.", fg=typer.colors.YELLOW)
        result = auth.login(manual=needs_window)
        if not result.success:
            raise _fail(f"Login failed: {result.error}")
        typer.secho("Signed in", fg=typer.colors.GREEN)
        if save:
            save_cookies(driver, cookie_path, domains={base, root_url(settings.spotify_login_url)})
    finally:
        try:
            driver.quit()
        except Exception:  # noqa: BLE001
            pass


def _slugify(value: str) -> str:
    value = re.sub(r"[^a-z0-9_-]+", "-", value.strip().lower())
    return value.strip("-")[:60] or "profile"


def write_run_results(
    *,
    repository: GraphRepository,
    run_recorder: RunRecorder,
    root_profile_id: str,
    run_timestamp: datetime,
) -> Path:
    root_profile = repository.find_profile(root_profile_id)
    display_name = (root_profile.display_name if root_profile else None) or root_profile_id
    run_dir = repository.store.base_path / "results" / f"{run_timestamp.strftime('%Y%m%d-%H%M%S')}_{_slugify(display_name)}"

    profiles_payload = {
        pid: repository.profiles[pid].model_dump(mode="json")
        for pid in sorted(run_recorder.profile_ids)
        if pid in repository.profiles
    }
    edges_payload = [edge.model_dump(mode="json") for edge in run_recorder.edges]

    write_json_atomic(run_dir / "profiles.json", profiles_payload)
    write_json_atomic(run_dir / "edges.json", edges_payload)
    write_json_atomic(
        run_dir / "metadata.json",
        {
            "root_profile_id": root_profile_id,
            "display_name": display_name,
            "profile_count": len(profiles_payload),
            "edge_count": len(edges_payload),
            "generated_at": run_timestamp.isoformat(),
        },
    )
    return run_dir


def _resolve(path: Path) -> Path:
    path = path.expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


@app.command("login")
def login(
    manual_login: bool = typer.Option(True, "--manual-login/--auto-login", help="Log in by hand in the browser window (recommended), or auto-fill from .env."),
    cookie_file: Path = typer.Option(DEFAULT_COOKIE_FILE, help="Where to keep the session cookies."),
    use_cookies: bool = typer.Option(True, "--use-cookies/--no-use-cookies", help="Try stored cookies before logging in again."),
    save_cookies_flag: bool = typer.Option(True, "--save-cookies/--no-save-cookies", help="Store the session for later crawls."),
) -> None:
    """Sign in to Spotify once and keep the session for later crawls."""
    configure_logging()
    settings = _load_settings()
    ensure_session(
        settings,
        cookie_path=_resolve(cookie_file),
        manual_login=manual_login,
        headless=False,
        use_cookies=use_cookies,
        save=save_cookies_flag,
    )
    typer.secho("Login check completed", fg=typer.colors.GREEN)


# Kept so the old command name still works.
app.command("login-test", hidden=True)(login)


@app.command()
def scrape(
    profile: str = typer.Argument(..., help="Spotify profile ID, link or share link to start from."),
    depth: int = typer.Option(1, min=1, help="How many follower hops to crawl."),
    workers: Optional[int] = typer.Option(None, min=1, max=8, help="Browser sessions to run in parallel (default: CRAWL_WORKERS, 3)."),
    headless: bool = typer.Option(True, "--headless/--no-headless", help="Hide the browser windows."),
    login_flag: bool = typer.Option(False, "--login/--no-login", help="Crawl while signed in. Public profiles do not need it."),
    manual_login: bool = typer.Option(False, help="Sign in by hand in a browser window. Implies --login."),
    cookie_file: Path = typer.Option(DEFAULT_COOKIE_FILE, help="Session cookie file used with --login."),
    refresh: bool = typer.Option(False, help="Re-read profiles even when they are already stored."),
    max_profiles: Optional[int] = typer.Option(None, min=1, help="Stop after opening this many profiles."),
    following: str = typer.Option("friends", help="With --login, whose \"following\" lists to read: none, root (only the starting profile), friends (also everybody directly linked to it) or all. These pages count against your account's limit, so 'all' is slow."),
    counts: bool = typer.Option(False, "--counts/--no-counts", help="Also open every profile page to record Spotify's follower counts. One extra page per person, so slower."),
    skip_bots: bool = typer.Option(True, "--skip-bots/--include-bots", help="Do not open the lists of bot-like profiles."),
) -> None:
    """Crawl follower lists breadth-first and store everybody exactly once."""
    configure_logging()
    settings = _load_settings()
    if depth > settings.crawl_max_depth:
        settings = settings.model_copy(update={"crawl_max_depth": depth})
    if workers:
        settings = settings.model_copy(update={"crawl_workers": workers})

    root_id = normalize_profile_identifier(profile)
    use_login = login_flag or manual_login
    cookie_path = _resolve(cookie_file)
    base = root_url(settings.spotify_base_url)

    try:
        repository = GraphRepository(store=SqliteGraphStore())
    except StoreError as exc:
        raise _fail(str(exc))

    if use_login:
        ensure_session(settings, cookie_path=cookie_path, manual_login=manual_login, headless=headless)

    if following not in SpotifyGraphCrawler.FOLLOWING_MODES:
        raise typer.BadParameter("--following must be one of: " + ", ".join(SpotifyGraphCrawler.FOLLOWING_MODES))

    def new_scraper() -> ProfilePageScraper:
        driver = build_chrome_driver(headless=headless, settings=settings)
        return ProfilePageScraper(driver, settings=settings)

    def new_signed_scraper() -> ProfilePageScraper:
        driver = build_chrome_driver(headless=headless, settings=settings)
        load_cookies(driver, cookie_path, base_domain=base)
        return ProfilePageScraper(driver, settings=settings, require_login=True)

    run_timestamp = utcnow()
    run_recorder = RunRecorder()
    pool = ScraperPool(new_scraper, settings.crawl_workers)
    # One signed-in session is plenty: it only reads the starting profile
    # and the "following" lists, and Spotify limits accounts tightly.
    signed_pool = ScraperPool(new_signed_scraper, 1) if use_login else None
    crawler = SpotifyGraphCrawler(
        pool,
        signed_scrapers=signed_pool,
        following=following,
        skip_bots=skip_bots,
        repository=repository,
        settings=settings,
        run_recorder=run_recorder,
    )
    typer.secho(
        f"Crawling '{root_id}' to depth {depth} with {settings.crawl_workers} browser sessions"
        ""
        + (" (signed in for your own profile and following lists, signed out for everybody else)."
           if use_login else " (not signed in)."),
        fg=typer.colors.GREEN,
    )

    interrupted = False
    progress = Progress(
        SpinnerColumn(),
        TextColumn("{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        TextColumn("elapsed"),
        TimeElapsedColumn(),
        TextColumn("left"),
        TimeRemainingColumn(),
        console=console,
    )
    task = progress.add_task("Starting", total=None)
    label = {"text": "Starting"}

    def on_progress(level: int, done: int, total: int) -> None:
        label["text"] = f"Depth {level} of {depth}"
        progress.update(task, description=label["text"], completed=done, total=total or 1)
        if done == 0:
            progress.reset(task, description=label["text"], total=total or 1)

    def on_pause(seconds_left: float) -> None:
        progress.update(task, description=f"{label['text']} · Spotify limit, resuming in {seconds_left:.0f}s")

    def on_resume() -> None:
        progress.update(task, description=label["text"])

    crawler.on_progress = lambda level, done, total: (on_resume(), on_progress(level, done, total))
    crawler.throttle.on_pause = on_pause
    try:
        with progress:
            stats = crawler.crawl(
                root_id, max_depth=depth, refresh=refresh, max_profiles=max_profiles, with_counts=counts
            )
    except SessionExpired:
        raise _fail("The Spotify session expired. Progress was saved; run `spotify-graph login` and crawl again.")
    except KeyboardInterrupt:
        interrupted = True
        stats = None
    finally:
        pool.close()
        if signed_pool:
            signed_pool.close()

    if interrupted:
        typer.secho("Stopped. Progress so far was saved; run the same command to continue.", fg=typer.colors.YELLOW)
        raise typer.Exit(code=130)

    repository.archive_snapshot(run_timestamp)
    run_dir = write_run_results(
        repository=repository,
        run_recorder=run_recorder,
        root_profile_id=root_id,
        run_timestamp=run_timestamp,
    )

    rate = f", {stats.seconds / stats.visited:.1f}s per profile" if stats.visited else ""
    typer.secho(
        f"Done in {stats.seconds:.0f}s{rate}: opened {stats.visited} profiles, reused {stats.from_cache} from storage, "
        f"added {stats.new_profiles} people and {stats.new_edges} follow links.",
        fg=typer.colors.BLUE,
    )
    if stats.skipped_bots:
        typer.echo(f"Skipped {stats.skipped_bots} bot-like profiles (see `spotify-graph bots`).")
    if stats.failed or stats.incomplete:
        typer.secho(
            f"{stats.failed} profiles could not be opened and {stats.incomplete} follower lists did not load. "
            "Run the same command again to retry only those.",
            fg=typer.colors.YELLOW,
        )
    if stats.rate_limit_pauses:
        typer.secho(
            f"Spotify asked to slow down {stats.rate_limit_pauses} times "
            f"({stats.paused_seconds:.0f}s of waiting in total). The crawl adjusted its pace and carried on.",
            fg=typer.colors.YELLOW,
        )
    if stats.stopped_early:
        typer.secho("Stopped at --max-profiles. Run again to continue from here.", fg=typer.colors.YELLOW)
    root = repository.find_profile(root_id)
    if root and not use_login and not repository.get_neighbour_ids(root_id) and root.followers is None:
        typer.secho(
            f"'{root.display_name or root_id}' shows no followers to visitors who are not signed in, "
            "which is what a closed profile looks like. If it is your own profile, sign in to read it:\n"
            "  spotify-graph login\n"
            f"  spotify-graph scrape {root_id} --depth {depth} --login",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"Totals: {len(repository.profiles)} people, {len(repository.edges)} follow links. Run data: {run_dir}")
    typer.echo("Next: spotify-graph visualize --open")


@app.command()
def visualize(
    output: Path = typer.Option(Path("data/graph.html"), help="Where to write the interactive graph."),
    exclude_private: bool = typer.Option(False, "--exclude-private/--include-private", help="Leave out private profiles."),
    title: str = typer.Option("Spotify follow network", help="Heading shown in the viewer."),
    open_browser: bool = typer.Option(False, "--open/--no-open", help="Open the result in your browser."),
    min_links: int = typer.Option(
        1,
        min=1,
        help="Leave out people with fewer links than this whose own lists were never read. Use 2 or 3 to keep a very large network openable.",
    ),
) -> None:
    """Build an interactive graph showing everybody with their picture and name."""
    configure_logging()
    try:
        graph = build_display_graph(include_private=not exclude_private)
    except StoreError as exc:
        raise _fail(str(exc))
    if min_links > 1:
        total = graph.number_of_nodes()
        keep = [
            node
            for node, data in graph.nodes(data=True)
            if graph.degree(node) >= min_links or data.get("followers_fetch_attempted") or data.get("following_fetched")
        ]
        graph = graph.subgraph(keep).copy()
        typer.echo(f"Left out {total - graph.number_of_nodes()} of {total} people with fewer than {min_links} links.")
    destination = _resolve(output)
    payload = write_viewer(graph, destination, base_url=_load_settings().spotify_base_url, title=title)
    typer.secho(
        f"Graph view with {len(payload['nodes'])} people and {graph.number_of_edges()} follow links written to {destination}",
        fg=typer.colors.GREEN,
    )
    if open_browser:
        webbrowser.open(destination.resolve().as_uri())


@app.command()
def serve(
    port: int = typer.Option(8765, min=1024, max=65535, help="Port on this computer."),
    refresh_minutes: float = typer.Option(10.0, min=1.0, help="How often to pick up new data while a crawl is running."),
    open_browser: bool = typer.Option(True, "--open/--no-open", help="Open the app in your browser."),
) -> None:
    """Run the app: the whole network in your browser, read live from the database."""
    configure_logging()
    try:
        import uvicorn

        from spotify_graph.server.app import create_app
    except ImportError:
        raise _fail('The app needs a few extra packages. Install them with: pip install -e ".[app]"')
    database = PROJECT_ROOT / "data" / "graph.db"
    if not database.is_file():
        raise _fail("There is no data yet. Run `spotify-graph scrape <profile link>` first.")
    static = Path(__file__).parent / "server" / "static"
    if not (static / "index.html").is_file():
        raise _fail("The app's pages are not built yet. Run: cd web && npm install && npm run build")
    typer.echo("Reading the network. A large one takes up to a minute…")
    application = create_app(database, static, refresh_minutes=refresh_minutes)
    address = f"http://127.0.0.1:{port}"
    typer.secho(f"The app is running at {address}  (Ctrl+C stops it)", fg=typer.colors.GREEN)
    if open_browser:
        webbrowser.open(address)
    # 127.0.0.1 only: the app is for this computer, not for the network it is on.
    uvicorn.run(application, host="127.0.0.1", port=port, log_level="warning")


@app.command()
def stats(
    exclude_private: bool = typer.Option(False, "--exclude-private/--include-private", help="Leave out private profiles."),
    top: int = typer.Option(10, min=1, help="How many people to list per ranking."),
) -> None:
    """Summarize the stored network: size, groups and the best-connected people."""
    configure_logging()
    try:
        graph = build_display_graph(include_private=not exclude_private)
    except StoreError as exc:
        raise _fail(str(exc))
    metrics = compute_metrics(graph)
    for key, value in metrics["summary"].items():
        text = f"{value:.5f}" if isinstance(value, float) else f"{value:,}"
        typer.echo(f"{key.replace('_', ' '):>20}: {text}")
    for key, heading in (
        ("followers_in_graph", "Most followed in this network"),
        ("pagerank", "Most influential (PageRank)"),
        ("mutual", "Most mutual follows"),
    ):
        typer.secho(f"\n{heading}", fg=typer.colors.GREEN)
        for name, value in top_people(graph, metrics, key, top):
            typer.echo(f"  {value:.4f}  {name}" if isinstance(value, float) else f"  {value:>6,}  {name}")


@app.command()
def export_graph(
    output: Path = typer.Option(Path("data/graph.graphml"), help="Destination path for GraphML export."),
    exclude_private: bool = typer.Option(False, "--exclude-private/--include-private", help="Exclude private profiles from the graph."),
) -> None:
    """Export the network as GraphML for Gephi, Cytoscape or NetworkX."""
    configure_logging()
    try:
        graph = build_display_graph(include_private=not exclude_private)
    except StoreError as exc:
        raise _fail(str(exc))
    destination = _resolve(output)
    export_graphml(graph, destination)
    typer.secho(
        f"Graph exported with {graph.number_of_nodes()} nodes and {graph.number_of_edges()} edges to {destination}",
        fg=typer.colors.GREEN,
    )


@app.command()
def analyze_loops(
    exclude_private: bool = typer.Option(False, "--exclude-private/--include-private", help="Exclude private profiles from analysis."),
    output: Path = typer.Option(Path("data/loops.txt"), help="File that receives the full list."),
    show: int = typer.Option(50, min=0, help="How many triangles to print."),
) -> None:
    """Find triangles: three people who are all linked to each other."""
    configure_logging()
    try:
        triangles = find_triangles(include_private=not exclude_private)
    except StoreError as exc:
        raise _fail(str(exc))
    if not triangles:
        typer.secho("No triangles in the stored network.", fg=typer.colors.BLUE)
        return

    destination = _resolve(output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(" -> ".join(trio) for trio in triangles) + "\n", encoding="utf-8")
    typer.secho(f"Found {len(triangles)} triangles. Full list saved to {destination}", fg=typer.colors.GREEN)
    for trio in triangles[:show]:
        typer.echo(" -> ".join(trio))
    if len(triangles) > show:
        typer.echo(f"... and {len(triangles) - show} more in the file")


def _name(graph, node: str) -> str:
    return str(graph.nodes[node].get("label", node))


def _pick(graph, query: str) -> str:
    try:
        return find_person(graph, query)
    except PersonNotFound as exc:
        if exc.candidates:
            console.print(f"More than one person matches [bold]{query}[/bold]. Use the id of the one you mean:", markup=True)
            for node in exc.candidates:
                console.print(f"  {_name(graph, node)}  ({node})", markup=False, highlight=False)
        else:
            console.print(f"Nobody in the saved network matches '{query}'.", markup=False)
        raise typer.Exit(code=1)


_ARROWS = {"mutual": "<->", "follows": "->", "followed by": "<-"}


@app.command()
def route(
    start: str = typer.Argument(..., help="Name, id or profile link of the person to start from."),
    end: str = typer.Argument(..., help="Name, id or profile link of the person to reach."),
    along_follows: bool = typer.Option(False, "--along-follows", help="Every step must be 'follows' in the direction of travel."),
    extra: int = typer.Option(1, "--extra", min=0, max=3, help="Also list routes up to this many steps longer than the shortest."),
    limit: int = typer.Option(10, "--limit", min=1, max=200, help="How many routes to list."),
    through_bots: bool = typer.Option(False, "--through-bots", help="Also allow routes that pass through bot-like profiles."),
) -> None:
    """Find how one person is connected to another: the shortest route and other ways."""
    configure_logging(logging.WARNING)
    graph = build_display_graph()
    a, b = _pick(graph, start), _pick(graph, end)
    routes = find_routes(graph, a, b, along_follows=along_follows, extra_steps=extra, limit=limit, through_bots=through_bots)
    if not routes:
        console.print(f"No route from {_name(graph, a)} to {_name(graph, b)} in the saved network.", markup=False)
        raise typer.Exit(code=1)
    shortest = len(routes[0]) - 1
    note = " They are directly linked; the rest are ways around through other people." if shortest == 1 else ""
    console.print(f"Shortest route: {shortest} step(s).{note}  -> follows, <- is followed by, <-> both", markup=False)
    for index, path in enumerate(routes, 1):
        parts = [_name(graph, path[0])]
        for x, y in zip(path, path[1:]):
            parts.append(_ARROWS[step_kind(graph, x, y)])
            parts.append(_name(graph, y))
        console.print(f"{index:>3}. ({len(path) - 1}) " + " ".join(parts), markup=False, highlight=False)
    if len(routes) >= limit:
        console.print(f"Stopped at {limit} routes; --limit lists more.", markup=False)


@app.command()
def groups(
    min_size: int = typer.Option(3, "--min-size", min=2, help="Leave out groups smaller than this."),
    max_size: int = typer.Option(40, "--max-size", min=5, help="Split groups larger than this, where they can be split."),
    show: int = typer.Option(8, "--show", min=1, help="How many members to name for each group."),
) -> None:
    """List friend groups: people linked to each other more than to everyone else."""
    configure_logging(logging.WARNING)
    graph = build_display_graph()
    found = friend_groups(graph, min_size=min_size, max_size=max_size)
    if not found:
        console.print("No groups yet. Crawl more profiles first.")
        return
    for index, group in enumerate(found, 1):
        members = group["members"]
        names = ", ".join(_name(graph, n) for n in members[:show])
        more = f" and {len(members) - show} more" if len(members) > show else ""
        console.print(
            f"{index:>3}. Around {_name(graph, members[0])}: {group['size']} people, "
            f"{group['links_inside']} links inside ({group['mutual_inside']} mutual)",
            markup=False, highlight=False,
        )
        console.print(f"     {names}{more}", markup=False, highlight=False)


@app.command()
def closest(
    person: str = typer.Argument(..., help="Name, id or profile link."),
    limit: int = typer.Option(15, "--limit", min=1, max=200),
) -> None:
    """List the people who share the most connections with someone."""
    configure_logging(logging.WARNING)
    graph = build_display_graph()
    node = _pick(graph, person)
    ranked = closest_people(graph, node, limit=limit)
    if not ranked:
        console.print(f"{_name(graph, node)} shares no connections with anyone in the saved network.", markup=False)
        return
    console.print(f"Closest to {_name(graph, node)}:", markup=False)
    for other, score, shared, linked in ranked:
        note = "already linked" if linked else "not linked yet"
        console.print(f"  {_name(graph, other)}: {shared} shared connection(s), {note}", markup=False, highlight=False)


@app.command()
def bots() -> None:
    """List the profiles treated as bots, and why."""
    configure_logging(logging.WARNING)
    graph = build_display_graph()
    marks = SqliteGraphStore().load_bot_marks()
    flagged = sorted((n for n, d in graph.nodes(data=True) if d.get("bot")), key=lambda n: -graph.degree(n))
    for node in flagged:
        console.print(f"  {_name(graph, node)}  ({node}): {graph.nodes[node]['bot_reason']}", markup=False, highlight=False)
    cleared = [n for n, flag in marks.items() if not flag and n in graph]
    for node in cleared:
        console.print(f"  {_name(graph, node)}  ({node}): marked as a real person by you", markup=False, highlight=False)
    console.print(f"{len(flagged)} profile(s) treated as bots. Change one with mark-bot or unmark-bot.", markup=False)


def _set_mark(person: str, verdict: Optional[bool], done: str) -> None:
    configure_logging(logging.WARNING)
    graph = build_display_graph()
    node = _pick(graph, person)
    SqliteGraphStore().set_bot_mark(node, verdict)
    console.print(f"{_name(graph, node)} ({node}) {done} Run 'spotify-graph visualize' to rebuild the page.", markup=False, highlight=False)


@app.command("mark-bot")
def mark_bot(person: str = typer.Argument(..., help="Name, id or profile link.")) -> None:
    """Treat a profile as a bot: hidden by default, kept out of groups and routes."""
    _set_mark(person, True, "is now treated as a bot.")


@app.command("unmark-bot")
def unmark_bot(
    person: str = typer.Argument(..., help="Name, id or profile link."),
    auto: bool = typer.Option(False, "--auto", help="Forget your verdict and go back to the automatic guess."),
) -> None:
    """Treat a profile as a real person, whatever the automatic guess says."""
    _set_mark(person, None if auto else False, "is back on the automatic guess." if auto else "is now treated as a real person.")


def main() -> None:
    app(prog_name="spotify-graph")


if __name__ == "__main__":
    main()
