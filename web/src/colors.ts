// One colour per community, spread round the colour wheel so neighbours differ.
const FLAG_READ = 1, FLAG_BOT = 2;

function hsl(h: number, s: number, l: number): [number, number, number] {
  const a = s * Math.min(l, 1 - l);
  const f = (n: number) => {
    const k = (n + h * 12) % 12;
    return Math.round(255 * (l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1))));
  };
  return [f(0), f(8), f(4)];
}

export function communityColor(community: number): [number, number, number] {
  const hue = (community * 0.61803398875 + 0.07) % 1;
  return hsl(hue, 0.62 + 0.2 * ((community * 7) % 3) / 2, 0.6 + 0.08 * ((community * 5) % 3) / 2);
}

export function buildColors(community: Uint16Array, flags: Uint8Array, showBots: boolean, lump: number | null = null): Uint8Array {
  const n = community.length;
  const out = new Uint8Array(n * 4);
  const cache = new Map<number, [number, number, number]>();
  for (let i = 0; i < n; i++) {
    const flag = flags[i];
    if (flag & FLAG_BOT) {
      out.set([120, 126, 140, showBots ? 150 : 0], 4 * i);
      continue;
    }
    if (community[i] === lump) {
      // Nobody this grouping can place: kept in the picture, but quiet.
      out.set([86, 92, 108, 70], 4 * i);
      continue;
    }
    let colour = cache.get(community[i]);
    if (!colour) cache.set(community[i], (colour = communityColor(community[i])));
    out[4 * i] = colour[0];
    out[4 * i + 1] = colour[1];
    out[4 * i + 2] = colour[2];
    // People whose own lists were read are solid; the rest are known only through others.
    out[4 * i + 3] = flag & FLAG_READ ? 255 : 150;
  }
  return out;
}

export const isBot = (flags: Uint8Array, i: number) => (flags[i] & FLAG_BOT) !== 0;
