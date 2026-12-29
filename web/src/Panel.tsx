import { useState } from "react";
import { Brief, Circle, Person, Route, Routes } from "./api";
import { Avatar } from "./Avatar";
import { Search } from "./Search";

const count = (n: number | null) => (n === null || n === undefined ? "–" : n.toLocaleString());

function PersonRow({ person, onPick }: { person: Brief; onPick: (p: Brief) => void }) {
  return (
    <button className="row" onClick={() => onPick(person)}>
      <Avatar person={person} size={32} />
      <span className="row-name">{person.name}</span>
      {person.bot && <span className="tag">bot</span>}
      <span className="row-links">{person.links.toLocaleString()}</span>
    </button>
  );
}

type PanelProps = {
  person: Person;
  onPick: (p: Brief) => void;
  onClose: () => void;
  onRoute: () => void;
  circle: Circle | null;
  onCircle: (c: Circle | null) => void;
};

export function PersonPanel({ person, onPick, onClose, onRoute, circle, onCircle }: PanelProps) {
  const tabs = [
    { key: "mutual", label: "Mutual", list: person.mutual, hint: "They follow each other." },
    { key: "followersOnly", label: "Followers", list: person.followersOnly, hint: "They follow this person." },
    { key: "followingOnly", label: "Following", list: person.followingOnly, hint: "This person follows them." },
  ] as const;
  const first = tabs.find((t) => t.list.total > 0)?.key ?? "mutual";
  const [tab, setTab] = useState<string>(first);
  const current = tabs.find((t) => t.key === tab) ?? tabs[0];
  const [copied, setCopied] = useState(false);
  const command = `spotify-graph ${person.bot ? "unmark-bot" : "mark-bot"} ${person.id}`;

  return (
    <aside className="panel">
      <button className="close" onClick={onClose} aria-label="Close">×</button>
      <header className="who">
        <Avatar person={person} size={76} />
        <div>
          <h2>{person.name}</h2>
          <div className="badges">
            {person.bot && <span className="tag warn">looks like a bot</span>}
            {person.private && <span className="tag">closed profile</span>}
            <span className="tag soft">community of {person.communitySize.toLocaleString()}</span>
          </div>
        </div>
      </header>

      <div className="numbers">
        <div><b>{count(person.followers)}</b><span>followers on Spotify</span></div>
        <div><b>{count(person.following)}</b><span>following on Spotify</span></div>
        <div><b>{person.links.toLocaleString()}</b><span>links found here</span></div>
      </div>

      <div className="actions">
        <button className="primary" onClick={onRoute}>Find a route to someone</button>
        <a className="button" href={person.url} target="_blank" rel="noopener noreferrer">Open on Spotify</a>
      </div>

      {person.gaps.length > 0 && (
        <div className="notice">
          <b>Not everything is shown</b>
          {person.gaps.map((gap) => <p key={gap}>{gap}</p>)}
        </div>
      )}
      {person.bot && (
        <div className="notice">
          <b>Why this looks like a bot</b>
          <p>{person.botReason || "It matches the pattern of an account that follows strangers in bulk."}</p>
        </div>
      )}

      {person.circles.length > 0 && (
        <section>
          <h3>Friend circles <small>people around {person.name} who know each other</small></h3>
          <div className="circles">
            {person.circles.map((c, index) => {
              const open = circle === c;
              return (
                <div key={index} className={"circle" + (open ? " open" : "")}>
                  <button className="circle-head" onClick={() => onCircle(open ? null : c)}>
                    <span className="faces">
                      {c.people.slice(0, 5).map((p) => <Avatar key={p.i} person={p} size={24} />)}
                    </span>
                    <span className="circle-size">{c.size} people</span>
                    <span className="circle-density">{Math.round(c.density * 100)}% linked</span>
                  </button>
                  {open && (
                    <div className="list">
                      {c.people.map((p) => <PersonRow key={p.i} person={p} onPick={onPick} />)}
                      {c.size > c.people.length && <div className="more">and {c.size - c.people.length} more</div>}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      <section>
        <div className="tabs">
          {tabs.map((t) => (
            <button key={t.key} className={t.key === current.key ? "on" : ""} onClick={() => setTab(t.key)}>
              {t.label} <small>{t.list.total.toLocaleString()}</small>
            </button>
          ))}
        </div>
        <p className="hint">{current.hint}</p>
        <div className="list">
          {current.list.people.map((p) => <PersonRow key={p.i} person={p} onPick={onPick} />)}
          {current.list.total === 0 && <div className="more">Nobody here.</div>}
          {current.list.total > current.list.people.length && (
            <div className="more">Showing the {current.list.people.length} best connected of {current.list.total.toLocaleString()}.</div>
          )}
        </div>
      </section>

      <section className="fine">
        <span>{person.bot ? "Not a bot?" : "Is this a bot?"} Run this in a terminal:</span>
        <button
          className="code"
          onClick={() => navigator.clipboard?.writeText(command).then(() => {
            setCopied(true);
            setTimeout(() => setCopied(false), 1500);
          })}
        >
          {command} <em>{copied ? "copied" : "copy"}</em>
        </button>
      </section>
    </aside>
  );
}

const ARROW = { mutual: "↔", follows: "→", followed: "←" } as const;
const WORDS = { mutual: "follow each other", follows: "follows", followed: "is followed by" } as const;

type RouteProps = {
  from: Person;
  to: Brief | null;
  routes: Routes | null;
  busy: boolean;
  extra: number;
  active: number;
  onTarget: (p: Brief) => void;
  onExtra: (n: number) => void;
  onActive: (n: number) => void;
  onPick: (p: Brief) => void;
  onClose: () => void;
  onStale: () => void;
};

export function RoutePanel({ from, to, routes, busy, extra, active, onTarget, onExtra, onActive, onPick, onClose, onStale }: RouteProps) {
  return (
    <aside className="panel">
      <button className="close" onClick={onClose} aria-label="Back">←</button>
      <header className="route-head">
        <h2>Routes</h2>
        <div className="ends">
          <span className="end"><Avatar person={from} size={36} /> {from.name}</span>
          <span className="to">to</span>
          {to ? <span className="end"><Avatar person={to} size={36} /> {to.name}</span> : <span className="end pending">choose someone</span>}
        </div>
        <Search placeholder={to ? "Choose someone else…" : "Who do you want to reach?"} onPick={onTarget} autoFocus onStale={onStale} />
      </header>

      {busy && <div className="more">Searching…</div>}
      {routes && !busy && to && (
        <>
          <div className="notice plain">
            {routes.steps === null ? (
              <p>No route was found between them in the network read so far.</p>
            ) : routes.direct ? (
              <p><b>They are linked directly.</b> Besides that, the shortest way round is {routes.steps} steps. Those ways are listed below.</p>
            ) : (
              <p><b>Shortest route: {routes.steps} {routes.steps === 1 ? "step" : "steps"}.</b> {routes.routes.length >= 30 ? "The first 30 routes are listed." : `${routes.routes.length} ${routes.routes.length === 1 ? "route" : "routes"} listed.`}</p>
            )}
            <label className="check">
              <input type="checkbox" checked={extra > 0} onChange={(e) => onExtra(e.target.checked ? 1 : 0)} /> Also show routes one step longer
            </label>
            <p className="hint">Routes never pass through bots.</p>
          </div>
          <div className="routes">
            {routes.routes.map((route: Route, index) => (
              <div key={index} className={"route" + (index === active ? " on" : "")} onClick={() => onActive(index)}>
                <div className="route-title">Route {index + 1} <small>{route.people.length - 1} steps</small></div>
                {route.people.map((p, step) => (
                  <div key={p.i} className="hop">
                    {step > 0 && <span className={"kind " + route.kinds[step - 1]} title={WORDS[route.kinds[step - 1]]}>{ARROW[route.kinds[step - 1]]} {WORDS[route.kinds[step - 1]]}</span>}
                    <button className="row" onClick={(e) => { e.stopPropagation(); onPick(p); }}>
                      <Avatar person={p} size={28} />
                      <span className="row-name">{p.name}</span>
                    </button>
                  </div>
                ))}
              </div>
            ))}
          </div>
        </>
      )}
    </aside>
  );
}
