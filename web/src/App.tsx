import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, Brief, Circle, Meta, Person, Routes, setVersion, Stale, View } from "./api";
import { buildColors, isBot } from "./colors";
import { Mark, Overlay } from "./Overlay";
import { PersonPanel, RoutePanel } from "./Panel";
import { Renderer } from "./renderer";
import { Search } from "./Search";

type Nodes = { community: Uint16Array; flags: Uint8Array };
const PANEL = 400;

export function App() {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [renderer, setRenderer] = useState<Renderer | null>(null);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [latest, setLatest] = useState<Meta | null>(null);
  const [nodes, setNodes] = useState<Nodes | null>(null);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("Reading the network…");
  const [showBots, setShowBots] = useState(false);
  const [person, setPerson] = useState<Person | null>(null);
  const [circle, setCircle] = useState<Circle | null>(null);
  const [routing, setRouting] = useState(false);
  const [target, setTarget] = useState<Brief | null>(null);
  const [routes, setRoutes] = useState<Routes | null>(null);
  const [routeBusy, setRouteBusy] = useState(false);
  const [extra, setExtra] = useState(0);
  const [activeRoute, setActiveRoute] = useState(0);
  const [view, setView] = useState<View | null>(null);
  const [hover, setHover] = useState<{ x: number; y: number; name: string } | null>(null);
  const keep = useRef<{ person: string | null }>({ person: null });
  const nodesRef = useRef<Nodes | null>(null);
  const showBotsRef = useRef(false);
  nodesRef.current = nodes;
  showBotsRef.current = showBots;

  // ---- loading a snapshot of the network ---------------------------------
  const load = useCallback(async (painter: Renderer, first: boolean) => {
    try {
      setStatus(first ? "Reading the network…" : "Loading the new data…");
      const info = await api.meta();
      setVersion(info.version);
      const buffer = await api.nodes();
      const n = info.people;
      const xy = new Float32Array(buffer, 0, n * 2);
      const radius = new Float32Array(buffer, n * 8, n);
      const community = new Uint16Array(buffer.slice(n * 12, n * 14));
      const flags = new Uint8Array(buffer, n * 14, n);
      painter.setNodes(xy, radius, buildColors(community, flags, showBotsRef.current));
      setNodes({ community, flags });
      setMeta(info);
      setLatest(info);
      setView(null);
      setCircle(null);
      setRoutes(null);
      setTarget(null);
      setRouting(false);
      const previous = keep.current.person;
      setPerson(null);
      if (first) painter.fitAll();
      if (previous) {
        const found = await api.find(previous).catch(() => null);
        if (found) setPerson(await api.person(found.i));
      }
      setStatus("");
    } catch (e) {
      if (e instanceof Stale) return load(painter, false);
      setError("The app could not read the network. Is `spotify-graph serve` still running?");
    }
  }, []);

  const stale = useCallback(() => {
    if (renderer) load(renderer, false);
  }, [renderer, load]);

  useEffect(() => {
    if (!canvas.current) return;
    try {
      const painter = new Renderer(canvas.current);
      setRenderer(painter);
      (window as unknown as { graph?: Renderer }).graph = painter; // handy in the console
      load(painter, true);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, [load]);

  // Notice when the server has read newer data from the database.
  useEffect(() => {
    const timer = setInterval(() => api.meta().then(setLatest).catch(() => undefined), 20000);
    return () => clearInterval(timer);
  }, []);
  useEffect(() => {
    if (meta && latest && latest.version !== meta.version && renderer) load(renderer, false);
  }, [latest, meta, renderer, load]);

  useEffect(() => {
    if (renderer && nodes) renderer.setColors(buildColors(nodes.community, nodes.flags, showBots));
  }, [showBots]);

  // ---- choosing people ----------------------------------------------------
  const choose = useCallback(
    async (index: number, move = true) => {
      try {
        const chosen = await api.person(index);
        keep.current.person = chosen.id;
        setPerson(chosen);
        setCircle(null);
        setRouting(false);
        setRoutes(null);
        setTarget(null);
        if (move && renderer) renderer.fitPeople([chosen.i, ...chosen.neighbours.slice(0, 4000)], 130, PANEL);
      } catch (e) {
        if (e instanceof Stale) stale();
      }
    },
    [renderer, stale],
  );

  const clear = useCallback(() => {
    keep.current.person = null;
    setPerson(null);
    setCircle(null);
    setRouting(false);
    setRoutes(null);
    setTarget(null);
  }, []);

  useEffect(() => {
    if (!routing || !person || !target) return;
    let cancelled = false;
    setRouteBusy(true);
    api
      .route(person.i, target.i, extra)
      .then((found) => {
        if (cancelled) return;
        setRoutes(found);
        setActiveRoute(0);
      })
      .catch((e) => e instanceof Stale && stale())
      .finally(() => !cancelled && setRouteBusy(false));
    return () => {
      cancelled = true;
    };
  }, [routing, person, target, extra]);

  const route = routing && routes ? routes.routes[activeRoute] ?? null : null;

  // ---- what the picture emphasises ---------------------------------------
  useEffect(() => {
    if (!renderer || !nodes) return;
    if (route) {
      const people = route.people.map((p) => p.i);
      const pairs: number[] = [];
      for (let s = 0; s + 1 < people.length; s++) pairs.push(people[s], people[s + 1]);
      renderer.setHighlight(people);
      renderer.setLines("focus", null);
      renderer.setLines("route", pairs, [0.36, 0.93, 0.6, 0.95], 3);
      renderer.fitPeople(people, 170, PANEL);
    } else if (routing && person) {
      renderer.setHighlight(target ? [person.i, target.i] : [person.i]);
      renderer.setLines("focus", null);
      renderer.setLines("route", null);
    } else if (person && circle) {
      const pairs: number[] = [];
      for (const member of circle.index) pairs.push(person.i, member);
      renderer.setHighlight([person.i, ...circle.index]);
      renderer.setLines("route", null);
      renderer.setLines("focus", pairs, [1, 0.82, 0.4, 0.5], 1);
      renderer.fitPeople([person.i, ...circle.index], 150, PANEL);
    } else if (person) {
      const shown = person.neighbours.filter((i) => showBots || !isBot(nodes.flags, i));
      const mutual = new Set(person.mutualIndex);
      const pairs: number[] = [], strong: number[] = [];
      for (const other of shown) (mutual.has(other) ? strong : pairs).push(person.i, other);
      renderer.setHighlight([person.i, ...shown]);
      renderer.setLines("focus", pairs, [0.62, 0.72, 0.95, shown.length > 3000 ? 0.12 : 0.3], 1);
      renderer.setLines("route", strong, [0.36, 0.93, 0.6, 0.55], 1.2);
    } else {
      renderer.setHighlight(null);
      renderer.setLines("focus", null);
      renderer.setLines("route", null);
    }
  }, [renderer, nodes, person, circle, route, routing, target, showBots]);

  // ---- links and names for whatever is on screen --------------------------
  useEffect(() => {
    if (!renderer || !meta) return;
    let abort = new AbortController();
    const refresh = () => {
      abort.abort();
      abort = new AbortController();
      const [x0, y0, x1, y1] = renderer.viewBox();
      api
        .view(x0, y0, x1, y1, abort.signal)
        .then(setView)
        .catch((e) => e instanceof Stale && stale());
    };
    refresh();
    renderer.onSettle.push(refresh);
    return () => {
      abort.abort();
      renderer.onSettle = renderer.onSettle.filter((f) => f !== refresh);
    };
  }, [renderer, meta]);

  useEffect(() => {
    if (!renderer || !nodes) return;
    if (!view || !view.edges.length) {
      renderer.setLines("view", null);
      return;
    }
    const flags = nodes.flags;
    let edges = view.edges;
    if (!showBots) {
      edges = [];
      for (let k = 0; k + 1 < view.edges.length; k += 2) {
        if (!isBot(flags, view.edges[k]) && !isBot(flags, view.edges[k + 1])) edges.push(view.edges[k], view.edges[k + 1]);
      }
    }
    const few = edges.length < 4000;
    renderer.setLines("view", edges, [0.72, 0.78, 0.92, few ? 0.26 : 0.12], 1);
  }, [renderer, nodes, view, showBots]);

  const marks = useMemo<Mark[]>(() => {
    const list: Mark[] = [];
    const seen = new Set<number>();
    const add = (p: { i: number; name: string; avatar: string | null }, level: 0 | 1 | 2) => {
      if (seen.has(p.i)) return;
      if (nodes && !showBots && level < 2 && isBot(nodes.flags, p.i)) return;
      seen.add(p.i);
      list.push({ i: p.i, name: p.name, avatar: p.avatar, level });
    };
    if (route) route.people.forEach((p) => add(p, 2));
    else if (person) {
      add(person, 2);
      if (routing) {
        if (target) add(target, 2);
      } else if (circle) circle.people.forEach((p) => add(p, 1));
      else [...person.mutual.people, ...person.followersOnly.people.slice(0, 60), ...person.followingOnly.people.slice(0, 60)].forEach((p) => add(p, 1));
    }
    if (!person && view) view.people.forEach((p) => add(p, 0));
    return list;
  }, [person, circle, route, routing, target, view, nodes, showBots]);

  // ---- mouse ---------------------------------------------------------------
  useEffect(() => {
    const el = canvas.current;
    if (!el || !renderer) return;
    let drag: { x: number; y: number; moved: number } | null = null;
    let hoverTimer = 0;
    let hoverAbort = new AbortController();
    const visible = (i: number) => showBotsRef.current || !nodesRef.current || !isBot(nodesRef.current.flags, i);
    const at = (e: MouseEvent) => {
      const box = el.getBoundingClientRect();
      return [e.clientX - box.left, e.clientY - box.top] as const;
    };
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const [x, y] = at(e);
      const step = e.deltaMode === 1 ? e.deltaY * 30 : e.deltaY;
      renderer.zoomAt(x, y, Math.exp(-step * (e.ctrlKey ? 0.012 : 0.0024)));
    };
    const down = (e: MouseEvent) => {
      drag = { x: e.clientX, y: e.clientY, moved: 0 };
      setHover(null);
    };
    const move = (e: MouseEvent) => {
      if (drag) {
        const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
        drag.moved += Math.abs(dx) + Math.abs(dy);
        drag.x = e.clientX;
        drag.y = e.clientY;
        renderer.panBy(dx, dy);
        return;
      }
      if (e.target !== el) return;
      const [x, y] = at(e);
      clearTimeout(hoverTimer);
      hoverTimer = window.setTimeout(() => {
        const index = renderer.pick(x, y, visible);
        el.style.cursor = index >= 0 ? "pointer" : "grab";
        hoverAbort.abort();
        if (index < 0) return setHover(null);
        hoverAbort = new AbortController();
        api
          .brief(index, hoverAbort.signal)
          .then((p) => setHover({ x, y, name: p.name }))
          .catch(() => undefined);
      }, 60);
    };
    const up = (e: MouseEvent) => {
      const was = drag;
      drag = null;
      if (!was || was.moved > 5 || e.target !== el) return;
      const [x, y] = at(e);
      const index = renderer.pick(x, y, visible);
      if (index >= 0) choose(index, false);
    };
    const leave = () => setHover(null);
    const dbl = (e: MouseEvent) => {
      const [x, y] = at(e);
      renderer.zoomAt(x, y, 2.2);
    };
    el.addEventListener("wheel", wheel, { passive: false });
    el.addEventListener("mousedown", down);
    el.addEventListener("mouseleave", leave);
    el.addEventListener("dblclick", dbl);
    window.addEventListener("mousemove", move);
    window.addEventListener("mouseup", up);
    return () => {
      el.removeEventListener("wheel", wheel);
      el.removeEventListener("mousedown", down);
      el.removeEventListener("mouseleave", leave);
      el.removeEventListener("dblclick", dbl);
      window.removeEventListener("mousemove", move);
      window.removeEventListener("mouseup", up);
    };
  }, [renderer, choose]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !(e.target instanceof HTMLInputElement)) routing ? setRouting(false) : clear();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [routing, clear]);

  const waiting = latest && meta ? latest.inDatabase.people - meta.people : 0;
  const time = meta ? new Date(meta.loadedAt * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";

  return (
    <div className="app">
      <canvas ref={canvas} className="stage" />
      <Overlay renderer={renderer} marks={marks} onPick={(i) => choose(i, false)} />
      {hover && !error && <div className="tip" style={{ left: hover.x + 14, top: hover.y + 14 }}>{hover.name}</div>}

      <div className="top">
        <div className="brand"><span className="dot" /> Follow network</div>
        <Search placeholder="Search for a person, or paste a profile link" onPick={(p) => choose(p.i)} onStale={stale} />
      </div>

      {person && !routing && (
        <PersonPanel
          key={person.i}
          person={person}
          onPick={(p) => choose(p.i)}
          onClose={clear}
          onRoute={() => {
            setRouting(true);
            setCircle(null);
          }}
          circle={circle}
          onCircle={setCircle}
        />
      )}
      {person && routing && (
        <RoutePanel
          from={person}
          to={target}
          routes={routes}
          busy={routeBusy}
          extra={extra}
          active={activeRoute}
          onTarget={(p) => {
            setRoutes(null);
            setTarget(p);
          }}
          onExtra={setExtra}
          onActive={setActiveRoute}
          onPick={(p) => choose(p.i)}
          onClose={() => {
            setRouting(false);
            setRoutes(null);
            setTarget(null);
          }}
          onStale={stale}
        />
      )}

      <div className="bottom">
        {meta && (
          <>
            <span><b>{meta.people.toLocaleString()}</b> people</span>
            <span><b>{meta.links.toLocaleString()}</b> follow links</span>
            <span><b>{meta.communities.toLocaleString()}</b> communities</span>
            <span className="muted">as of {time}</span>
            {latest?.loading ? (
              <span className="fresh">loading new data…</span>
            ) : waiting > 0 ? (
              <button className="fresh" onClick={() => api.reload().then(() => setLatest({ ...latest!, loading: true }))}>
                {waiting.toLocaleString()} more people in the database · update now
              </button>
            ) : null}
          </>
        )}
        <span className="spacer" />
        <label className="check"><input type="checkbox" checked={showBots} onChange={(e) => setShowBots(e.target.checked)} /> Show bots{meta ? ` (${meta.bots.toLocaleString()})` : ""}</label>
        <button className="ghost" onClick={() => renderer?.fitAll(true)}>Show everything</button>
      </div>

      {!person && meta && !status && (
        <div className="legend">
          Each dot is a person, coloured by community. Solid dots are people whose own lists were read. Scroll to zoom, drag to move, click a dot.
        </div>
      )}
      {status && !error && <div className="status"><span className="spinner" /> {status}</div>}
      {error && <div className="status error">{error}</div>}
    </div>
  );
}
