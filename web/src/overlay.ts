import { avatar, h } from "./dom";
import { Renderer } from "./renderer";

// level 2: the chosen person or someone on a route (always shown, large)
// level 1: a neighbour of the chosen person; level 0: someone who happens to be on screen
export type Mark = { i: number; name: string; avatar: string | null; level: 0 | 1 | 2 };

/** Names and pictures laid over the picture, kept in place as the camera moves. */
export class Overlay {
  private marks: Mark[] = [];
  private nodes = new Map<number, HTMLElement>();

  constructor(private root: HTMLElement, private renderer: Renderer, private onPick: (i: number) => void) {
    renderer.onCamera.push(() => this.place());
  }

  set(marks: Mark[]) {
    const wanted = new Map(marks.map((m) => [m.i, m]));
    for (const [i, el] of this.nodes) {
      const next = wanted.get(i);
      if (!next || el.dataset.level !== String(next.level)) {
        el.remove();
        this.nodes.delete(i);
      }
    }
    for (const mark of marks) {
      if (this.nodes.has(mark.i)) continue;
      const el = h(
        "div",
        { class: `mark level-${mark.level}`, "data-level": mark.level },
        h("span", { class: "mark-picture", onClick: () => this.onPick(mark.i) }, avatar(mark, 64)),
        h("span", { class: "mark-name" }, mark.name),
      );
      this.nodes.set(mark.i, el);
      this.root.appendChild(el);
    }
    this.marks = marks;
    this.place();
  }

  private place() {
    const renderer = this.renderer;
    const [w, h] = renderer.size;
    let named = 0;
    const taken: number[][] = []; // boxes of names already placed, so names do not pile up
    for (const mark of this.marks) {
      const el = this.nodes.get(mark.i);
      if (!el) continue;
      const [x, y] = renderer.toScreen(mark.i);
      const natural = renderer.screenRadius(mark.i) * 2;
      const visible = x > -60 && y > -60 && x < w + 60 && y < h + 60;
      const picture = mark.level === 2 || natural >= (mark.level === 1 ? 11 : 15);
      const label = picture || (mark.level === 0 && named < 28) || (mark.level === 1 && named < 40);
      if (!visible || !label) {
        el.style.display = "none";
        continue;
      }
      const size = Math.round(Math.min(72, Math.max(natural, mark.level === 2 ? 40 : mark.level === 1 ? 22 : 18)));
      if (mark.level < 2) {
        const half = Math.max(Math.min(90, mark.name.length * 3.6 + 8), picture ? size / 2 : 0);
        const box = [x - half, picture ? y - size / 2 : y, x + half, y + size / 2 + 20];
        if (taken.some((b) => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) {
          el.style.display = "none";
          continue;
        }
        taken.push(box);
      } else {
        taken.push([x - 50, y - 24, x + 50, y + 44]);
      }
      named++;
      el.style.display = "";
      el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
      el.style.setProperty("--size", `${size}px`);
      el.classList.toggle("no-picture", !picture);
    }
  }
}
