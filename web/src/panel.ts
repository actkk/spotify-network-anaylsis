import { Brief, Circle, Group, Person, Routes } from "./api";
import { avatar, h, replace } from "./dom";
import { searchBox } from "./search";

const count = (n: number | null) => (n === null || n === undefined ? "–" : n.toLocaleString());

export function personRow(person: Brief, onPick: (p: Brief) => void, note?: string): HTMLElement {
  return h(
    "button",
    { class: "row", onClick: (e: Event) => { e.stopPropagation(); onPick(person); } },
    avatar(person, 32),
    h("span", { class: "row-name" }, person.name),
    person.bot && h("span", { class: "tag" }, "bot"),
    h("span", { class: "row-links" }, note ?? person.links.toLocaleString()),
  );
}

/** One group of the whole network. */
export function groupPanel(group: Group, basis: string, handlers: { onPick: (p: Brief) => void; onGroup: (c: number) => void; onClose: () => void }): HTMLElement {
  return h(
    "aside",
    { class: "panel" },
    h("button", { class: "close", "aria-label": "Close", onClick: handlers.onClose }, "×"),
    h("header", { class: "who" }, h("div", null, h("h2", null, group.label ? `${group.label}: ${group.size.toLocaleString()} people` : `Group of ${group.size.toLocaleString()} people`), h("p", { class: "hint" }, basis))),
    group.linked.length > 0 &&
      h(
        "section",
        null,
        h("h3", null, "Most tied to these groups ", h("small", null, "share of this group's outside ties")),
        h(
          "div",
          { class: "list" },
          group.linked.map((g) =>
            h(
              "button",
              { class: "circle-head group-row", onClick: () => handlers.onGroup(g.c) },
              h("span", { class: "faces" }, g.people.map((p) => avatar(p, 24))),
              h("span", { class: "circle-size" }, g.label ? `${g.label} · ${g.size.toLocaleString()}` : `${g.size.toLocaleString()} people`, h("small", null, g.people.map((p) => p.name).join(", "))),
              h("span", { class: "meter", title: `${g.share}% of the outside ties` }, h("i", { style: { width: `${Math.max(4, g.share)}%` } }), h("em", null, `${g.share}%`)),
            ),
          ),
        ),
      ),
    h(
      "section",
      null,
      h("h3", null, "Best connected members"),
      h(
        "div",
        { class: "list" },
        group.people.map((p) => personRow(p, handlers.onPick)),
        group.size > group.people.length && h("div", { class: "more" }, `and ${(group.size - group.people.length).toLocaleString()} more`),
      ),
    ),
  );
}

type PersonHandlers = {
  onPick: (p: Brief) => void;
  onClose: () => void;
  onRoute: () => void;
  onCircle: (c: Circle | null) => void;
  onRings: () => void;
};

/** Everything known about one person. */
export function personPanel(person: Person, handlers: PersonHandlers): HTMLElement {
  const tabs = [
    { label: "Mutual", list: person.mutual, hint: "They follow each other." },
    { label: "Followers", list: person.followersOnly, hint: "They follow this person." },
    { label: "Following", list: person.followingOnly, hint: "This person follows them." },
  ];
  let tab = Math.max(0, tabs.findIndex((t) => t.list.total > 0));
  let open: Circle | null = null;
  const circles = h("div", { class: "circles" });
  const lists = h("section");
  const command = `spotify-graph ${person.bot ? "unmark-bot" : "mark-bot"} ${person.id}`;

  const drawCircles = () =>
    replace(
      circles,
      person.circles.map((circle) =>
        h(
          "div",
          { class: "circle" + (open === circle ? " open" : "") },
          h(
            "button",
            {
              class: "circle-head",
              onClick: () => {
                open = open === circle ? null : circle;
                handlers.onCircle(open);
                drawCircles();
              },
            },
            h("span", { class: "faces" }, circle.people.slice(0, 5).map((p) => avatar(p, 24))),
            h("span", { class: "circle-size" }, `${circle.size} people`),
            h("span", { class: "circle-density" }, `${Math.round(circle.density * 100)}% linked`),
          ),
          open === circle &&
            h(
              "div",
              { class: "list" },
              circle.people.map((p) => personRow(p, handlers.onPick)),
              circle.size > circle.people.length && h("div", { class: "more" }, `and ${circle.size - circle.people.length} more`),
            ),
        ),
      ),
    );
  const drawLists = () => {
    const current = tabs[tab];
    replace(
      lists,
      h(
        "div",
        { class: "tabs" },
        tabs.map((t, index) =>
          h("button", { class: index === tab ? "on" : "", onClick: () => { tab = index; drawLists(); } }, t.label, " ", h("small", null, t.list.total.toLocaleString())),
        ),
      ),
      h("p", { class: "hint" }, current.hint),
      h(
        "div",
        { class: "list" },
        current.list.people.map((p) => personRow(p, handlers.onPick)),
        current.list.total === 0 && h("div", { class: "more" }, "Nobody here."),
        current.list.total > current.list.people.length &&
          h("div", { class: "more" }, `Showing the ${current.list.people.length} best connected of ${current.list.total.toLocaleString()}.`),
      ),
    );
  };
  drawCircles();
  drawLists();

  const copy = h("em", null, "copy");
  return h(
    "aside",
    { class: "panel" },
    h("button", { class: "close", "aria-label": "Close", onClick: handlers.onClose }, "×"),
    h(
      "header",
      { class: "who" },
      avatar(person, 76),
      h(
        "div",
        null,
        h("h2", null, person.name),
        h(
          "div",
          { class: "badges" },
          person.bot && h("span", { class: "tag warn" }, "looks like a bot"),
          person.private && h("span", { class: "tag" }, "closed profile"),
          h("span", { class: "tag soft" }, person.setAside ? "not placed in a group" : `group of ${person.communitySize.toLocaleString()}`),
        ),
      ),
    ),
    h(
      "div",
      { class: "numbers" },
      h("div", null, h("b", null, count(person.followers)), h("span", null, "followers on Spotify")),
      h("div", null, h("b", null, count(person.following)), h("span", null, "following on Spotify")),
      h("div", null, h("b", null, person.links.toLocaleString()), h("span", null, "links found here")),
    ),
    h(
      "div",
      { class: "actions" },
      h("button", { class: "primary", onClick: handlers.onRoute }, "Find a route to someone"),
      h("a", { class: "button", href: person.url, target: "_blank", rel: "noopener noreferrer" }, "Open on Spotify"),
    ),
    h("button", { class: "ghost wide", onClick: handlers.onRings, title: "Redraw the whole network as rings around this person" }, "◎  Arrange everybody by steps from here"),
    person.gaps.length > 0 && h("div", { class: "notice" }, h("b", null, "Not everything is shown"), person.gaps.map((gap) => h("p", null, gap))),
    person.bot &&
      h(
        "div",
        { class: "notice" },
        h("b", null, "Why this looks like a bot"),
        h("p", null, person.botReason || "It matches the pattern of an account that follows strangers in bulk."),
      ),
    person.circles.length > 0 &&
      h("section", null, h("h3", null, "Friend circles ", h("small", null, `people around ${person.name} who know each other`)), circles),
    lists,
    person.closest.length > 0 &&
      h(
        "section",
        null,
        h("h3", null, "Closest, not linked yet ", h("small", null, "people who share the most connections with this person; rarer shared connections count more")),
        h("div", { class: "list" }, person.closest.map((p) => personRow(p, handlers.onPick, `${p.shared} shared`))),
      ),
    h(
      "section",
      { class: "fine" },
      h("span", null, `${person.bot ? "Not a bot?" : "Is this a bot?"} Run this in a terminal:`),
      h(
        "button",
        {
          class: "code",
          onClick: () =>
            navigator.clipboard?.writeText(command).then(() => {
              copy.textContent = "copied";
              setTimeout(() => (copy.textContent = "copy"), 1500);
            }),
        },
        command,
        " ",
        copy,
      ),
    ),
  );
}

const ARROW = { mutual: "↔", follows: "→", followed: "←" } as const;
const WORDS = { mutual: "follow each other", follows: "follows", followed: "is followed by" } as const;

type RouteHandlers = {
  onTarget: (p: Brief) => void;
  onExtra: (n: number) => void;
  onActive: (n: number) => void;
  onPick: (p: Brief) => void;
  onClose: () => void;
  onStale: () => void;
};
export type RouteState = { from: Person; to: Brief | null; routes: Routes | null; busy: boolean; extra: number; active: number };

/** Routes between two people. `update` redraws the results without touching the search box. */
export function routePanel(handlers: RouteHandlers): { el: HTMLElement; update: (state: RouteState) => void; focus: () => void } {
  const ends = h("div", { class: "ends" });
  const body = h("div");
  const search = searchBox({ placeholder: "Who do you want to reach?", onPick: handlers.onTarget, onStale: handlers.onStale });
  const el = h(
    "aside",
    { class: "panel" },
    h("button", { class: "close", "aria-label": "Back", onClick: handlers.onClose }, "←"),
    h("header", { class: "route-head" }, h("h2", null, "Routes"), ends, search.el),
    body,
  );
  const update = (state: RouteState) => {
    const { from, to, routes } = state;
    search.input.placeholder = to ? "Choose someone else…" : "Who do you want to reach?";
    replace(
      ends,
      h("span", { class: "end" }, avatar(from, 36), " ", from.name),
      h("span", { class: "to" }, "to"),
      to ? h("span", { class: "end" }, avatar(to, 36), " ", to.name) : h("span", { class: "end pending" }, "choose someone"),
    );
    if (state.busy) return replace(body, h("div", { class: "more" }, "Searching…"));
    if (!routes || !to) return replace(body);
    const box = h("input", { type: "checkbox", checked: state.extra > 0 });
    box.addEventListener("change", () => handlers.onExtra(box.checked ? 1 : 0));
    const many = routes.routes.length;
    replace(
      body,
      h(
        "div",
        { class: "notice plain" },
        routes.steps === null
          ? h("p", null, "No route was found between them in the network read so far.")
          : routes.direct
            ? h("p", null, h("b", null, "They are linked directly."), ` Besides that, the shortest way round is ${routes.steps} steps. Those ways are listed below.`)
            : h(
                "p",
                null,
                h("b", null, `Shortest route: ${routes.steps} ${routes.steps === 1 ? "step" : "steps"}.`),
                many >= 30 ? " The first 30 routes are listed." : ` ${many} ${many === 1 ? "route" : "routes"} listed.`,
              ),
        h("label", { class: "check" }, box, " Also show routes one step longer"),
        h("p", { class: "hint" }, "Routes never pass through bots."),
      ),
      h(
        "div",
        { class: "routes" },
        routes.routes.map((route, index) =>
          h(
            "div",
            { class: "route" + (index === state.active ? " on" : ""), onClick: () => handlers.onActive(index) },
            h("div", { class: "route-title" }, `Route ${index + 1} `, h("small", null, `${route.people.length - 1} steps`)),
            route.people.map((p, step) =>
              h(
                "div",
                { class: "hop" },
                step > 0 && h("span", { class: "kind " + route.kinds[step - 1] }, `${ARROW[route.kinds[step - 1]]} ${WORDS[route.kinds[step - 1]]}`),
                h("button", { class: "row", onClick: (e: Event) => { e.stopPropagation(); handlers.onPick(p); } }, avatar(p, 28), h("span", { class: "row-name" }, p.name)),
              ),
            ),
          ),
        ),
      ),
    );
  };
  return { el, update, focus: () => search.input.focus() };
}
