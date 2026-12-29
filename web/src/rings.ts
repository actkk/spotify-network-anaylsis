/** A different shape for the picture: one person in the middle, everybody else on rings by how many steps away they are. */
export type Rings = { xy: Float32Array; counts: number[]; unreachable: number; edges: number[] };

const GOLDEN = 0.6180339887498949;

export function ringLayout(reach: Uint8Array, community: Uint16Array, centre: number): Rings {
  const n = reach.length;
  const far = 9; // people further than this share the last ring
  const buckets: number[][] = [];
  const unreachable: number[] = [];
  for (let i = 0; i < n; i++) {
    if (i === centre) continue;
    const d = reach[i];
    if (d === 255 || d === 0) unreachable.push(i);
    else (buckets[Math.min(d, far)] ??= []).push(i);
  }
  const xy = new Float32Array(n * 2);
  const counts: number[] = [];
  const edges: number[] = [];
  const spacing = 2.3;
  let inner = 26;
  const place = (people: number[]) => {
    // Neighbours in the same group sit side by side, so groups show as coloured wedges.
    people.sort((a, b) => community[a] - community[b] || a - b);
    const outer = Math.sqrt(inner * inner + (people.length * spacing * spacing) / Math.PI);
    const span = outer * outer - inner * inner;
    for (let k = 0; k < people.length; k++) {
      const angle = (2 * Math.PI * k) / people.length - Math.PI / 2;
      const r = Math.sqrt(inner * inner + ((k * GOLDEN) % 1) * span);
      xy[2 * people[k]] = Math.cos(angle) * r;
      xy[2 * people[k] + 1] = Math.sin(angle) * r;
    }
    edges.push(outer);
    inner = outer + Math.max(22, outer * 0.07);
  };
  for (let d = 1; d <= far; d++) {
    const people = buckets[d];
    if (!people?.length) {
      if (buckets.slice(d + 1).some((b) => b?.length)) counts.push(0);
      continue;
    }
    counts.push(people.length);
    place(people);
  }
  if (unreachable.length) {
    inner += 30;
    place(unreachable);
  }
  return { xy, counts, unreachable: unreachable.length, edges };
}
