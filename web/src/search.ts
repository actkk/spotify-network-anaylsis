import { api, Brief, Stale } from "./api";
import { avatar, h, replace } from "./dom";

type Options = { placeholder: string; onPick: (person: Brief) => void; onStale: () => void };

/** A search box with a list of matching people underneath. */
export function searchBox({ placeholder, onPick, onStale }: Options): { el: HTMLElement; input: HTMLInputElement } {
  let results: Brief[] = [];
  let active = 0;
  let timer = 0;
  let abort = new AbortController();
  const list = h("div", { class: "results", hidden: true });
  const input = h("input", { placeholder, spellcheck: false, autocomplete: "off" });
  const icon = h("span", { class: "search-icon" });
  const el = h("div", { class: "search" }, icon, input, list);

  const pick = (person: Brief) => {
    input.value = "";
    results = [];
    list.hidden = true;
    onPick(person);
  };
  const draw = () => {
    list.hidden = false;
    replace(
      list,
      results.length === 0 && h("div", { class: "empty" }, "Nobody by that name."),
      results.map((person, index) =>
        h(
          "button",
          { class: "result" + (index === active ? " active" : ""), onClick: () => pick(person), onMouseenter: () => { active = index; mark(); } },
          avatar(person, 30),
          h("span", { class: "result-name" }, person.name),
          person.bot && h("span", { class: "tag" }, "bot"),
          h("span", { class: "result-links" }, `${person.links.toLocaleString()} links`),
        ),
      ),
    );
  };
  const mark = () => [...list.children].forEach((row, index) => row.classList.toggle("active", index === active));

  input.addEventListener("input", () => {
    clearTimeout(timer);
    abort.abort();
    const text = input.value;
    if (!text.trim()) {
      list.hidden = true;
      return;
    }
    abort = new AbortController();
    const signal = abort.signal;
    timer = window.setTimeout(() => {
      api
        .search(text, signal)
        .then((found) => {
          results = found.people;
          active = 0;
          draw();
        })
        .catch((e) => e instanceof Stale && onStale());
    }, 140);
  });
  input.addEventListener("focus", () => {
    if (input.value.trim() && results.length) list.hidden = false;
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      list.hidden = true;
      return;
    }
    if (list.hidden || !results.length) return;
    if (e.key === "ArrowDown") active = Math.min(active + 1, results.length - 1);
    else if (e.key === "ArrowUp") active = Math.max(active - 1, 0);
    else if (e.key === "Enter") return pick(results[active]);
    else return;
    e.preventDefault();
    mark();
    list.children[active]?.scrollIntoView({ block: "nearest" });
  });
  window.addEventListener("mousedown", (e) => {
    if (!el.contains(e.target as Node)) list.hidden = true;
  });
  return { el, input };
}
