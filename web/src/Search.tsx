import { useEffect, useRef, useState } from "react";
import { api, Brief, Stale } from "./api";
import { Avatar } from "./Avatar";

type Props = { placeholder: string; onPick: (person: Brief) => void; autoFocus?: boolean; onStale: () => void };

export function Search({ placeholder, onPick, autoFocus, onStale }: Props) {
  const [text, setText] = useState("");
  const [results, setResults] = useState<Brief[] | null>(null);
  const [active, setActive] = useState(0);
  const [open, setOpen] = useState(false);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!text.trim()) {
      setResults(null);
      return;
    }
    const abort = new AbortController();
    const timer = setTimeout(() => {
      api
        .search(text, abort.signal)
        .then((r) => {
          setResults(r.people);
          setActive(0);
        })
        .catch((e) => e instanceof Stale && onStale());
    }, 140);
    return () => {
      clearTimeout(timer);
      abort.abort();
    };
  }, [text]);

  useEffect(() => {
    const close = (e: MouseEvent) => box.current && !box.current.contains(e.target as Node) && setOpen(false);
    window.addEventListener("mousedown", close);
    return () => window.removeEventListener("mousedown", close);
  }, []);

  const pick = (person: Brief) => {
    onPick(person);
    setText("");
    setResults(null);
    setOpen(false);
  };

  return (
    <div className="search" ref={box}>
      <svg viewBox="0 0 24 24" className="search-icon" aria-hidden="true">
        <circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" strokeWidth="2" />
        <path d="M16.5 16.5 21 21" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
      </svg>
      <input
        value={text}
        autoFocus={autoFocus}
        placeholder={placeholder}
        spellCheck={false}
        onFocus={() => setOpen(true)}
        onChange={(e) => {
          setText(e.target.value);
          setOpen(true);
        }}
        onKeyDown={(e) => {
          if (!results?.length) return;
          if (e.key === "ArrowDown") setActive((a) => Math.min(a + 1, results.length - 1));
          else if (e.key === "ArrowUp") setActive((a) => Math.max(a - 1, 0));
          else if (e.key === "Enter") pick(results[active]);
          else if (e.key === "Escape") setOpen(false);
          else return;
          e.preventDefault();
        }}
      />
      {open && results && (
        <div className="results">
          {results.length === 0 && <div className="empty">Nobody by that name.</div>}
          {results.map((person, index) => (
            <button
              key={person.i}
              className={"result" + (index === active ? " active" : "")}
              onMouseEnter={() => setActive(index)}
              onClick={() => pick(person)}
            >
              <Avatar person={person} size={30} />
              <span className="result-name">{person.name}</span>
              {person.bot && <span className="tag">bot</span>}
              <span className="result-links">{person.links.toLocaleString()} links</span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
