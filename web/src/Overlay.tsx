import { useEffect, useRef } from "react";
import { Renderer } from "./renderer";
import { Avatar } from "./Avatar";

// level 2: the chosen person or someone on a route (always shown, large)
// level 1: a neighbour of the chosen person; level 0: someone who happens to be on screen
export type Mark = { i: number; name: string; avatar: string | null; level: 0 | 1 | 2 };

type Props = { renderer: Renderer | null; marks: Mark[]; onPick: (i: number) => void };

export function Overlay({ renderer, marks, onPick }: Props) {
  const nodes = useRef(new Map<number, HTMLDivElement>());

  useEffect(() => {
    if (!renderer) return;
    const place = () => {
      const [w, h] = renderer.size;
      let named = 0;
      const taken: number[][] = []; // boxes of names already placed, so names do not pile up
      for (const mark of marks) {
        const el = nodes.current.get(mark.i);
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
        const size0 = Math.min(72, Math.max(natural, mark.level === 2 ? 40 : mark.level === 1 ? 22 : 18));
        if (mark.level < 2) {
          const half = Math.min(90, mark.name.length * 3.6 + 8);
          const top = picture ? y - size0 / 2 : y;
          const box = [x - Math.max(half, picture ? size0 / 2 : 0), top, x + Math.max(half, picture ? size0 / 2 : 0), y + size0 / 2 + 20];
          if (taken.some((b) => box[0] < b[2] && box[2] > b[0] && box[1] < b[3] && box[3] > b[1])) {
            el.style.display = "none";
            continue;
          }
          taken.push(box);
        } else {
          taken.push([x - 50, y - 24, x + 50, y + 44]);
        }
        named++;
        const size = Math.round(Math.min(72, Math.max(natural, mark.level === 2 ? 40 : mark.level === 1 ? 22 : 18)));
        el.style.display = "";
        el.style.transform = `translate(${Math.round(x)}px, ${Math.round(y)}px)`;
        el.style.setProperty("--size", `${size}px`);
        el.classList.toggle("no-picture", !picture);
      }
    };
    place();
    renderer.onCamera.push(place);
    return () => {
      renderer.onCamera = renderer.onCamera.filter((f) => f !== place);
    };
  }, [renderer, marks]);

  return (
    <div className="overlay">
      {marks.map((mark) => (
        <div
          key={mark.i}
          className={`mark level-${mark.level}`}
          ref={(el) => {
            if (el) nodes.current.set(mark.i, el);
            else nodes.current.delete(mark.i);
          }}
          onClick={() => onPick(mark.i)}
        >
          <span className="mark-picture">
            <Avatar person={mark} size={64} />
          </span>
          <span className="mark-name">{mark.name}</span>
        </div>
      ))}
    </div>
  );
}
