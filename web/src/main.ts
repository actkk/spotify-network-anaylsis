import { api, Brief, Circle, Group, Insights, Meta, Person, Routes, setGrouping, setVersion, Stale, View } from "./api";
import { buildColors, isBot } from "./colors";
import { avatar, h, replace } from "./dom";
import { Mark, Overlay } from "./overlay";
import { groupPanel, personPanel, personRow, routePanel } from "./panel";
import { Renderer } from "./renderer";
import { searchBox } from "./search";
import "./styles.css";

const PANEL = 400;

// ---- the page ---------------------------------------------------------------
const canvas = h("canvas", { class: "stage" });
const overlayRoot = h("div", { class: "overlay" });
const tip = h("div", { class: "tip", hidden: true });
const side = h("div", { class: "side" });
const insightsRoot = h("div", { class: "insights-root" });
const groupSelect = h("select", { class: "select", title: "What the groups and the picture are based on" });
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
let groupKey = "links";
let group: Group | null = null;
let insights: Insights | null = null;
let insightsOpen = false;
let insightsTab = 0;
const grouping = () => meta?.groupings.find((g) => g.key === groupKey) ?? null;

const overlay = new Overlay(overlayRoot, renderer, (i) => choose(i, false));
const hidden = (i: number) => !showBots && isBot(flags, i);

// ---- loading a snapshot of the network ---------------------------------------
async function load(first: boolean, fit = first): Promise<void> {
  if (loading) return;
  loading = true;
  status.hidden = false;
  status.className = "status";
  replace(status, h("span", { class: "spinner" }), h("span", null, first ? "Reading the network…" : "Loading the new data…"));
  try {
    const info = await api.meta();
    setVersion(info.version);
    if (!info.groupings.some((g) => g.key === groupKey)) groupKey = info.groupings[0].key;
    setGrouping(groupKey);
    const lump = info.groupings.find((g) => g.key === groupKey)?.lump ?? null;
    const buffer = await api.nodes();
    const n = info.people;
    community = new Uint16Array(buffer.slice(n * 12, n * 14));
    flags = new Uint8Array(buffer, n * 14, n);
    renderer.setNodes(new Float32Array(buffer, 0, n * 2), new Float32Array(buffer, n * 8, n), buildColors(community, flags, showBots, lump));
    meta = latest = info;
    group = null;
    insights = null;
    view = null;
    person = null;
    resetSelection();
    if (fit) renderer.fitAll();
    if (keepId) {
      const found = await api.find(keepId).catch(() => null);
      if (found) person = await api.person(found.i);
    }
    status.hidden = true;
    loading = false;
    drawSide();
    drawBottom();
    drawGroupings();
    emphasise(false);
    refreshView();
    if (insightsOpen) void openInsights();
    if (fit && !first && person) renderer.fitPeople([person.i, ...person.neighbours.slice(0, 4000)], 130, PANEL);
  } catch (e) {
    loading = false;
    if (e instanceof Stale) return load(false, fit);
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
    group = null;
    resetSelection();
    drawSide();
    emphasise(false);
    if (move) renderer.fitPeople([chosen.i, ...chosen.neighbours.slice(0, 4000)], 130, PANEL);
  } catch (e) {
    if (e instanceof Stale) stale();
  }
}

async function chooseGroup(c: number) {
  try {
    const found = await api.group(c);
    keepId = null;
    person = null;
    resetSelection();
    group = found;
    drawSide();
    emphasise(true);
  } catch (e) {
    if (e instanceof Stale) stale();
  }
}

function clear() {
  keepId = null;
  person = null;
  group = null;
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
  legend.hidden = !!person || !!group || !meta || insightsOpen;
  if (!person && group) {
    return replace(side, groupPanel(group, grouping()?.basis ?? "", { onPick: (p) => void choose(p.i), onClose: clear }));
  }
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
  } else if (group) {
    renderer.setHighlight(group.index);
    renderer.setLines("focus", null);
    renderer.setLines("route", null);
    if (move) renderer.fitPeople(group.index, 110, PANEL);
    group.people.slice(0, 60).forEach((p) => add(p, 1));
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
      if (person || group) drawViewLinks();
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
    figure(grouping()?.communities ?? 0, "groups"),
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
  renderer.setColors(buildColors(community, flags, showBots, grouping()?.lump ?? null));
  emphasise(false);
});

// ---- ways of grouping, and analyses of the whole network ----------------------------------
function drawGroupings() {
  if (!meta) return;
  replace(groupSelect, meta.groupings.map((g) => h("option", { value: g.key, selected: g.key === groupKey }, `Group by: ${g.title.toLowerCase()}`)));
}
groupSelect.addEventListener("change", () => {
  groupKey = groupSelect.value;
  void load(false, true);
});

async function openInsights() {
  insightsOpen = true;
  drawInsights();
  drawSide();
  if (insights) return;
  try {
    insights = await api.insights();
    drawInsights();
  } catch (e) {
    if (e instanceof Stale) stale();
  }
}

function drawInsights() {
  if (!insightsOpen || !meta) return replace(insightsRoot);
  const current = grouping();
  const close = h("button", { class: "close", "aria-label": "Close", onClick: () => { insightsOpen = false; drawInsights(); drawSide(); } }, "×");
  const head = [
    close,
    h("h2", null, "Analyses"),
    h("p", { class: "hint" }, `${meta.people.toLocaleString()} people, ${meta.pairs.toLocaleString()} linked pairs. ${Math.round((meta.mutualPairs / Math.max(meta.pairs, 1)) * 100)}% of the pairs follow each other, as far as the lists read so far show. The lists of ${meta.read.toLocaleString()} people were read.`),
  ];
  if (!insights || !current) return replace(insightsRoot, h("aside", { class: "panel left" }, head, h("div", { class: "more" }, "Working it out…")));
  const data = insights;
  const tabs = [
    {
      label: "Groups",
      note: `${current.basis} ${data.groupCount.toLocaleString()} groups were found${data.setAside ? `, and ${data.setAside.toLocaleString()} people were set aside` : ""}. Division quality ${data.modularity} (0 = no better than chance, 1 = perfectly separate).`,
      body: () =>
        data.groups.map((g) =>
          h(
            "button",
            { class: "circle-head group-row", onClick: () => void chooseGroup(g.c) },
            h("span", { class: "faces" }, g.people.slice(0, 5).map((p) => avatar(p, 24))),
            h("span", { class: "circle-size" }, `${g.size.toLocaleString()} people`, h("small", null, g.people.slice(0, 3).map((p) => p.name).join(", "))),
            h("span", { class: "circle-density", title: "Share of the group's ties that stay inside the group" }, `${g.inside}% inside`),
          ),
        ),
    },
    {
      label: "Most followed",
      note: "People with the most followers among the people in this network. Bots are left out.",
      body: () => data.mostFollowed.map((p) => personRow(p, (x) => void choose(x.i), `${p.count.toLocaleString()} followers here`)),
    },
    {
      label: "Most mutual",
      note: "People with the most two-way follows: they follow someone who follows them back. A sign of real acquaintance rather than fame.",
      body: () => data.mostMutual.map((p) => personRow(p, (x) => void choose(x.i), `${p.count.toLocaleString()} mutual`)),
    },
    {
      label: "Bridges",
      note: "People whose links reach the most different groups (in the grouping chosen below). They tie otherwise separate circles together.",
      body: () => data.bridges.map((p) => personRow(p, (x) => void choose(x.i), `${p.count} groups`)),
    },
  ];
  const tab = tabs[Math.min(insightsTab, tabs.length - 1)];
  replace(
    insightsRoot,
    h(
      "aside",
      { class: "panel left" },
      head,
      h("div", { class: "tabs" }, tabs.map((t, index) => h("button", { class: t === tab ? "on" : "", onClick: () => { insightsTab = index; drawInsights(); } }, t.label))),
      h("p", { class: "hint" }, tab.note),
      h("div", { class: "list" }, tab.body()),
    ),
  );
}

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
    h("button", { class: "brand button-like", onClick: () => (insightsOpen ? ((insightsOpen = false), drawInsights(), drawSide()) : void openInsights()) }, "Analyses"),
  ),
  insightsRoot,
  side,
  h(
    "div",
    { class: "bottom" },
    stats,
    h("span", { class: "spacer" }),
    groupSelect,
    h("label", { class: "check" }, botsBox, botsLabel),
    h("button", { class: "ghost", onClick: () => renderer.fitAll(true) }, "Show everything"),
  ),
  legend,
  status,
);
void load(true);
