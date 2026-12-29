export type Brief = { i: number; id: string; name: string; avatar: string | null; links: number; bot: boolean };
export type Listing = { total: number; people: Brief[] };
export type Circle = { size: number; density: number; people: Brief[]; index: number[] };
export type Person = Brief & {
  url: string;
  followers: number | null;
  following: number | null;
  private: boolean;
  botReason: string;
  community: number;
  communitySize: number;
  mutual: Listing;
  followersOnly: Listing;
  followingOnly: Listing;
  gaps: string[];
  neighbours: number[];
  mutualIndex: number[];
  circles: Circle[];
  closest: (Brief & { shared: number })[];
  setAside: boolean;
  inGroupings: { key: string; c: number; label: string | null; size: number; setAside: boolean }[];
};
export type Route = { people: Brief[]; kinds: ("mutual" | "follows" | "followed")[] };
export type Routes = { steps: number | null; direct: boolean; routes: Route[] };
export type GroupingInfo = { key: string; title: string; basis: string; communities: number; lump: number | null; groups: number; largest: number; placed: number; half: number; setAside: number; quality: number };
export type Meta = {
  version: number;
  people: number;
  links: number;
  bots: number;
  read: number;
  pairs: number;
  mutualPairs: number;
  loadedAt: number;
  groupings: GroupingInfo[];
  inDatabase: { people: number; links: number };
  loading: boolean;
};
export type Counted = Brief & { count: number };
export type GroupSummary = { c: number; label?: string | null; size: number; read: number; inside: number; people: Brief[] };
export type Bar = { label: string; count: number };
export type Overview = {
  linkedPeople: number;
  averageLinks: number;
  degrees: Bar[];
  steps: Bar[];
  averageSteps: number;
  stepSamples: number;
  clustering: number;
  clusteringSamples: number;
};
export type Insights = {
  overview: Overview;
  groupSizes: Bar[];
  groups: GroupSummary[];
  groupCount: number;
  setAside: number;
  modularity: number;
  mostFollowed: Counted[];
  mostMutual: Counted[];
  bridges: Counted[];
};
export type LinkedGroup = { c: number; label?: string | null; size: number; share: number; people: Brief[] };
export type Group = { c: number; label?: string | null; size: number; people: Brief[]; index: number[]; linked: LinkedGroup[] };
export type View = { people: { i: number; name: string; avatar: string | null }[]; edges: number[]; count: number | null };

export class Stale extends Error {}

let version = 0;
let grouping = "links";
let shape = "bubbles";
export const setShape = (key: string) => {
  shape = key;
};
export const setVersion = (v: number) => {
  version = v;
};
export const setGrouping = (key: string) => {
  grouping = key;
};

async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal });
  if (response.status === 409) throw new Stale();
  if (!response.ok) throw new Error(`${response.status}`);
  return response.json();
}
const q = (params: Record<string, string | number>) =>
  new URLSearchParams({ v: String(version), g: grouping, s: shape, ...Object.fromEntries(Object.entries(params).map(([k, v]) => [k, String(v)])) });

export const api = {
  meta: () => get<Meta>("/api/meta"),
  async nodes(): Promise<ArrayBuffer> {
    const response = await fetch(`/api/nodes.bin?${q({})}`);
    if (response.status === 409) throw new Stale();
    if (!response.ok) throw new Error(`${response.status}`);
    return response.arrayBuffer();
  },
  search: (text: string, signal?: AbortSignal) => get<{ people: Brief[] }>(`/api/search?${q({ q: text })}`, signal),
  person: (i: number) => get<Person>(`/api/person/${i}?${q({})}`),
  brief: (i: number, signal?: AbortSignal) => get<Brief>(`/api/brief/${i}?${q({})}`, signal),
  find: (id: string) => get<Brief>(`/api/find?${q({ id })}`),
  route: (a: number, b: number, extra: number) => get<Routes>(`/api/route?${q({ a, b, extra })}`),
  view: (x0: number, y0: number, x1: number, y1: number, signal?: AbortSignal) =>
    get<View>(`/api/view?${q({ x0, y0, x1, y1 })}`, signal),
  reach: async (i: number) => {
    const response = await fetch(`/api/reach/${i}?${q({})}`);
    if (response.status === 409) throw new Stale();
    if (!response.ok) throw new Error(String(response.status));
    return new Uint8Array(await response.arrayBuffer());
  },
  insights: () => get<Insights>(`/api/insights?${q({})}`),
  group: (c: number) => get<Group>(`/api/group?${q({ c })}`),
  reload: () => fetch("/api/reload", { method: "POST" }),
};
