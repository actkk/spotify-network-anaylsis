import { api, Brief, Circle, Meta, Person, Routes, setVersion, Stale, View } from "./api";
import { buildColors, isBot } from "./colors";
import { h, replace } from "./dom";
import { Mark, Overlay } from "./overlay";
import { personPanel, routePanel } from "./panel";
import { Renderer } from "./renderer";
import { searchBox } from "./search";
import "./styles.css";

const PANEL = 400;

// ---- the page ---------------------------------------------------------------
const canvas = h("canvas", { class: "stage" });
const overlayRoot = h("div", { class: "overlay" });
const tip = h("div", { class: "tip", hidden: true });
const side = h("div", { class: "side" });
const stats = h("div", { class: "bottom-stats" });
const botsBox = h("input", { type: "checkbox" });
const botsLabel = h("span", null, " Show bots");
const legend = h(
  "div",
  { class: "legend", hidden: true },
  "Each dot is a person, coloured by community. Solid dots are people whose own lists were read. Scroll to zoom, drag to move, click a dot.",
);
const status = h("div", { class: "status" }, h("span", { class: "spinner" }), h("span", null, "Reading the network…"));
const app = h("div", { class: "app" }, canvas, overlayRoot, tip);
document.getElementById("root")!.appendChild(app);

function fail(message: string) {
  replace(status, message);
  status.className = "status error";
  status.hidden = false;
}

let renderer: Renderer;
try {
  renderer = new Renderer(canvas);
} catch (e) {
  app.appendChild(status);
  fail(e instanceof Error ? e.message : String(e));
  throw e;
}
(window as unknown as { graph?: Renderer }).graph = renderer; // handy in the console

// ---- state --------------------------------------------------------------------
let meta: Meta | null = null;
let latest: Meta | null = null;
let community = new Uint16Array(0);
let flags = new Uint8Array(0);
let showBots = false;
let person: Person | null = null;
let circle: Circle | null = null;
let routing = false;
let target: Brief | null = null;
let routes: Routes | null = null;
let routeBusy = false;
let extra = 0;
let activeRoute = 0;
let view: View | null = null;
let keepId: string | null = null;
let loading = false;
let routePane: ReturnType<typeof routePanel> | null = null;
let routeTicket = 0;

const overlay = new Overlay(overlayRoot, renderer, (i) => choose(i, false));
const hidden = (i: number) => !showBots && isBot(flags, i);

// ---- loading a snapshot of the network ---------------------------------------
async function load(first: boolean): Promise<void> {
  if (loading) return;
  loading = true;
  status.hidden = false;
  status.className = "status";
  replace(status, h("span", { class: "spinner" }), h("span", null, first ? "Reading the network…" : "Loading the new data…"));
  try {
    const info = await api.meta();
    setVersion(info.version);
    const buffer = await api.nodes();
    const n = info.people;
    community = new Uint16Array(buffer.slice(n * 12, n * 14));
    flags = new Uint8Array(buffer, n * 14, n);
    renderer.setNodes(new Float32Array(buffer, 0, n * 2), new Float32Array(buffer, n * 8, n), buildColors(community, flags, showBots));
    meta = latest = info;
    view = null;
    person = null;
    resetSelection();
    if (first) renderer.fitAll();
    if (keepId) {
      const found = await api.find(keepId).catch(() => null);
      if (found) person = await api.person(found.i);
    }
    status.hidden = true;
    loading = false;
    drawSide();
    drawBottom();
    emphasise(false);
    refreshView();
  } catch (e) {
    loading = false;
    if (e instanceof Stale) return load(false);
    fail("The app could not read the network. Is `spotify-graph serve` still running?");
  }
}

const stale = () => void load(false);

function resetSelection() {
  circle = null;
  routing = false;
  target = null;
  routes = null;
  routeBusy = false;
  routePane = null;
}

// ---- choosing people ------------------------------------------------------------
async function choose(index: number, move = true) {
  try {
    const chosen = await api.person(index);
    keepId = chosen.id;
    person = chosen;
    resetSelection();
    drawSide();
    emphasise(false);
    if (move) renderer.fitPeople([chosen.i, ...chosen.neighbours.slice(0, 4000)], 130, PANEL);
  } catch (e) {
    if (e instanceof Stale) stale();
  }
}

function clear() {
  keepId = null;
  person = null;
  resetSelection();
  drawSide();
  emphasise(false);
}

async function findRoutes() {
  if (!person || !target) return;
  const ticket = ++routeTicket;
  routeBusy = true;
  drawRoute();
  try {
    const found = await api.route(person.i, target.i, extra);
    if (ticket !== routeTicket) return;
    routes = found;
    activeRoute = 0;
  } catch (e) {
    if (e instanceof Stale) return stale();
  }
  if (ticket !== routeTicket) return;
  routeBusy = false;
  drawRoute();
  emphasise(true);
}

// ---- the side panel ---------------------------------------------------------------
function drawSide() {
  legend.hidden = !!person || !meta;
  if (!person) return replace(side);
  if (!routing) {
    routePane = null;
    return replace(
      side,
      personPanel(person, {
        onPick: (p) => choose(p.i),
        onClose: clear,
        onRoute: () => {
          routing = true;
          circle = null;
          drawSide();
          emphasise(false);
        },
        onCircle: (c) => {
          circle = c;
          emphasise(true);
        },
      }),
    );
  }
  routePane = routePanel({
    onTarget: (p) => {
      target = p;
      routes = null;
      emphasise(false);
      findRoutes();
    },
    onExtra: (n) => {
      extra = n;
      findRoutes();
    },
    onActive: (n) => {
      activeRoute = n;
      drawRoute();
      emphasise(true);
    },
    onPick: (p) => choose(p.i),
    onClose: () => {
      routeTicket++;
      resetSelection();
      drawSide();
      emphasise(false);
    },
    onStale: stale,
  });
  replace(side, routePane.el);
  drawRoute();
  routePane.focus();
}

function drawRoute() {
  if (routePane && person) routePane.update({ from: person, to: target, routes, busy: routeBusy, extra, active: activeRoute });
}

// ---- what the picture emphasises ----------------------------------------------------
function emphasise(move: boolean) {
  const route = routing && routes ? routes.routes[activeRoute] ?? null : null;
  const marks: Mark[] = [];
  const seen = new Set<number>();
  const add = (p: { i: number; name: string; avatar: string | null }, level: 0 | 1 | 2) => {
    if (seen.has(p.i) || (level < 2 && hidden(p.i))) return;
    seen.add(p.i);
    marks.push({ i: p.i, name: p.name, avatar: p.avatar, level });
  };

  if (route) {
    const people = route.people.map((p) => p.i);
    const pairs: number[] = [];
    for (let s = 0; s + 1 < people.length; s++) pairs.push(people[s], people[s + 1]);
    renderer.setHighlight(people);
    renderer.setLines("focus", null);
    renderer.setLines("route", pairs, [0.36, 0.93, 0.6, 0.95], 3);
    if (move) renderer.fitPeople(people, 170, PANEL);
    route.people.forEach((p) => add(p, 2));
  } else if (routing && person) {
    renderer.setHighlight(target ? [person.i, target.i] : [person.i]);
    renderer.setLines("focus", null);
    renderer.setLines("route", null);
    add(person, 2);
    if (target) add(target, 2);
  } else if (person && circle) {
    const pairs: number[] = [];
    for (const member of circle.index) pairs.push(person.i, member);
    renderer.setHighlight([person.i, ...circle.index]);
    renderer.setLines("route", null);
    renderer.setLines("focus", pairs, [1, 0.82, 0.4, 0.5], 1);
    if (move) renderer.fitPeople([person.i, ...circle.index], 150, PANEL);
    add(person, 2);
    circle.people.forEach((p) => add(p, 1));
  } else if (person) {
    const shown = person.neighbours.filter((i) => !hidden(i));
    const mutual = new Set(person.mutualIndex);
    const oneWay: number[] = [], both: number[] = [];
    for (const other of shown) (mutual.has(other) ? both : oneWay).push(person.i, other);
    renderer.setHighlight([person.i, ...shown]);
    renderer.setLines("focus", oneWay, [0.62, 0.72, 0.95, shown.length > 3000 ? 0.12 : 0.3], 1);
    renderer.setLines("route", both, [0.36, 0.93, 0.6, 0.55], 1.2);
    add(person, 2);
    [...person.mutual.people, ...person.followersOnly.people.slice(0, 60), ...person.followingOnly.people.slice(0, 60)].forEach((p) => add(p, 1));
  } else {
    renderer.setHighlight(null);
    renderer.setLines("focus", null);
    renderer.setLines("route", null);
    view?.people.forEach((p) => add(p, 0));
  }
  overlay.set(marks);
  drawViewLinks();
}

// ---- links and names for whatever is on screen ------------------------------------------
let viewAbort = new AbortController();
function refreshView() {
  if (!meta || loading) return;
  viewAbort.abort();
  viewAbort = new AbortController();
  const [x0, y0, x1, y1] = renderer.viewBox();
  api
    .view(x0, y0, x1, y1, viewAbort.signal)
    .then((found) => {
      view = found;
      if (person) drawViewLinks();
      else emphasise(false);
    })
    .catch((e) => e instanceof Stale && stale());
}
renderer.onSettle.push(refreshView);

function drawViewLinks() {
  if (!view || !view.edges.length) return renderer.setLines("view", null);
  const edges: number[] = [];
  for (let k = 0; k + 1 < view.edges.length; k += 2) {
    if (!hidden(view.edges[k]) && !hidden(view.edges[k + 1])) edges.push(view.edges[k], view.edges[k + 1]);
  }
  renderer.setLines("view", edges, [0.72, 0.78, 0.92, edges.length < 4000 ? 0.26 : 0.12], 1);
}

// ---- the bottom bar ----------------------------------------------------------------------
function drawBottom() {
  if (!meta) return;
  const waiting = latest ? latest.inDatabase.people - meta.people : 0;
  const time = new Date(meta.loadedAt * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const figure = (n: number, label: string) => h("span", null, h("b", null, n.toLocaleString()), ` ${label}`);
  replace(
    stats,
    figure(meta.people, "people"),
    figure(meta.links, "follow links"),
    figure(meta.communities, "communities"),
    h("span", { class: "muted" }, `as of ${time}`),
    latest?.loading
      ? h("span", { class: "fresh" }, "loading new data…")
      : waiting > 0 &&
          h(
            "button",
            {
              class: "fresh",
              onClick: () =>
                api.reload().then(() => {
                  if (latest) latest = { ...latest, loading: true };
                  drawBottom();
                }),
            },
            `${waiting.toLocaleString()} more people in the database · update now`,
          ),
  );
  botsLabel.textContent = ` Show bots (${meta.bots.toLocaleString()})`;
}

botsBox.addEventListener("change", () => {
  showBots = botsBox.checked;
  renderer.setColors(buildColors(community, flags, showBots));
  emphasise(false);
});

// Notice when the server has read newer data from the database.
setInterval(() => {
  api
    .meta()
    .then((info) => {
      latest = info;
      if (meta && info.version !== meta.version) void load(false);
      else drawBottom();
    })
    .catch(() => undefined);
}, 20000);

// ---- mouse and keyboard ----------------------------------------------------------------------
let drag: { x: number; y: number; moved: number } | null = null;
let hoverTimer = 0;
let hoverAbort = new AbortController();
const at = (e: MouseEvent) => {
  const box = canvas.getBoundingClientRect();
  return [e.clientX - box.left, e.clientY - box.top] as const;
};
canvas.addEventListener(
  "wheel",
  (e) => {
    e.preventDefault();
    const [x, y] = at(e);
    const step = e.deltaMode === 1 ? e.deltaY * 30 : e.deltaY;
    renderer.zoomAt(x, y, Math.exp(-step * (e.ctrlKey ? 0.012 : 0.0024)));
  },
  { passive: false },
);
canvas.addEventListener("mousedown", (e) => {
  drag = { x: e.clientX, y: e.clientY, moved: 0 };
  tip.hidden = true;
});
canvas.addEventListener("mouseleave", () => {
  clearTimeout(hoverTimer);
  tip.hidden = true;
});
canvas.addEventListener("dblclick", (e) => {
  const [x, y] = at(e);
  renderer.zoomAt(x, y, 2.2);
});
window.addEventListener("mousemove", (e) => {
  if (drag) {
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    drag.moved += Math.abs(dx) + Math.abs(dy);
    drag.x = e.clientX;
    drag.y = e.clientY;
    renderer.panBy(dx, dy);
    return;
  }
  if (e.target !== canvas) return;
  const [x, y] = at(e);
  clearTimeout(hoverTimer);
  hoverTimer = window.setTimeout(() => {
    const index = renderer.pick(x, y, (i) => !hidden(i));
    canvas.style.cursor = index >= 0 ? "pointer" : "";
    hoverAbort.abort();
    if (index < 0) {
      tip.hidden = true;
      return;
    }
    hoverAbort = new AbortController();
    api
      .brief(index, hoverAbort.signal)
      .then((p) => {
        tip.textContent = p.name;
        tip.style.left = `${x + 14}px`;
        tip.style.top = `${y + 14}px`;
        tip.hidden = false;
      })
      .catch(() => undefined);
  }, 60);
});
window.addEventListener("mouseup", (e) => {
  const was = drag;
  drag = null;
  if (!was || was.moved > 5 || e.target !== canvas) return;
  const [x, y] = at(e);
  const index = renderer.pick(x, y, (i) => !hidden(i));
  if (index >= 0) void choose(index, false);
});
window.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.target instanceof HTMLInputElement) return;
  if (routing) {
    routeTicket++;
    resetSelection();
    drawSide();
    emphasise(false);
  } else clear();
});

// ---- assemble and start --------------------------------------------------------------------------
app.append(
  h(
    "div",
    { class: "top" },
    h("div", { class: "brand" }, h("span", { class: "dot" }), " Follow network"),
    searchBox({ placeholder: "Search for a person, or paste a profile link", onPick: (p) => void choose(p.i), onStale: stale }).el,
  ),
  side,
  h(
    "div",
    { class: "bottom" },
    stats,
    h("span", { class: "spacer" }),
    h("label", { class: "check" }, botsBox, botsLabel),
    h("button", { class: "ghost", onClick: () => renderer.fitAll(true) }, "Show everything"),
  ),
  legend,
  status,
);
void load(true);
