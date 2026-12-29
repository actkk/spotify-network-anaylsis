//! Place every person on a plane, fast enough to redo while a crawl runs.
//!
//! Each small group becomes a disc with its best-connected person in the
//! middle; the discs of one community are packed into a bigger disc; the
//! communities are arranged so that strongly linked ones sit close.

use std::f64::consts::PI;

const GOLDEN_ANGLE: f64 = 2.399_963_229_728_653;

pub fn node_radius(degree: u32) -> f32 {
    (0.32 * (1.0 + (1.0 + degree as f64).log2()).powf(0.85)) as f32
}

/// Sunflower spiral inside each group, biggest key first.
/// Returns every item's offset from its group's centre, and every group's radius.
fn spiral(group: &[u32], groups: usize, area: &[f64], key: &[f64]) -> (Vec<f64>, Vec<f64>, Vec<f64>) {
    let n = group.len();
    let mut order: Vec<u32> = (0..n as u32).collect();
    order.sort_unstable_by(|&a, &b| {
        let (a, b) = (a as usize, b as usize);
        group[a].cmp(&group[b]).then(key[b].partial_cmp(&key[a]).unwrap_or(std::cmp::Ordering::Equal)).then(a.cmp(&b))
    });
    let (mut dx, mut dy) = (vec![0f64; n], vec![0f64; n]);
    let mut radius = vec![0f64; groups];
    let mut used = 0f64;
    let mut rank = 0usize;
    let mut last = u32::MAX;
    for &item in &order {
        let i = item as usize;
        if group[i] != last {
            last = group[i];
            used = 0.0;
            rank = 0;
        }
        let distance = if rank == 0 { 0.0 } else { ((used + area[i] * 0.5) / PI).sqrt() };
        let angle = rank as f64 * GOLDEN_ANGLE;
        dx[i] = distance * angle.cos();
        dy[i] = distance * angle.sin();
        let reach = distance + (area[i] / PI).sqrt();
        if reach > radius[last as usize] {
            radius[last as usize] = reach;
        }
        used += area[i];
        rank += 1;
    }
    (dx, dy, radius)
}

/// Force-directed start for the communities: linked ones pull together, all push apart.
fn spring(n: usize, links: &[(u32, u32, f64)]) -> Vec<[f64; 2]> {
    let mut pos: Vec<[f64; 2]> = (0..n)
        .map(|i| {
            let r = (i as f64 + 0.5).sqrt();
            let a = i as f64 * GOLDEN_ANGLE;
            [r * a.cos(), r * a.sin()]
        })
        .collect();
    if n < 3 {
        return pos;
    }
    let strongest = links.iter().map(|l| l.2.ln_1p()).fold(1e-9, f64::max);
    let k = 1.0f64;
    let rounds = 250;
    let mut push = vec![[0f64; 2]; n];
    for round in 0..rounds {
        let heat = (n as f64).sqrt() * 0.6 * (1.0 - round as f64 / rounds as f64) + 0.01;
        for p in push.iter_mut() {
            *p = [0.0, 0.0];
        }
        for i in 0..n {
            for j in (i + 1)..n {
                let (dx, dy) = (pos[i][0] - pos[j][0], pos[i][1] - pos[j][1]);
                let d2 = (dx * dx + dy * dy).max(1e-6);
                let f = k * k / d2;
                push[i][0] += dx * f;
                push[i][1] += dy * f;
                push[j][0] -= dx * f;
                push[j][1] -= dy * f;
            }
        }
        for &(a, b, w) in links {
            let (a, b) = (a as usize, b as usize);
            let (dx, dy) = (pos[a][0] - pos[b][0], pos[a][1] - pos[b][1]);
            let d = (dx * dx + dy * dy).sqrt().max(1e-6);
            let f = d / k * (w.ln_1p() / strongest);
            push[a][0] -= dx * f;
            push[a][1] -= dy * f;
            push[b][0] += dx * f;
            push[b][1] += dy * f;
        }
        for i in 0..n {
            let len = (push[i][0] * push[i][0] + push[i][1] * push[i][1]).sqrt().max(1e-9);
            let step = len.min(heat);
            pos[i][0] += push[i][0] / len * step;
            pos[i][1] += push[i][1] / len * step;
        }
    }
    pos
}

/// Push overlapping discs apart while gently pulling everything together.
fn separate(centres: &mut [[f64; 2]], radii: &[f64], gap: f64) {
    let n = centres.len();
    if n < 2 {
        return;
    }
    let rounds = 500;
    let mut shift = vec![[0f64; 2]; n];
    for round in 0..rounds {
        for s in shift.iter_mut() {
            *s = [0.0, 0.0];
        }
        let mut overlapping = false;
        for i in 0..n {
            for j in (i + 1)..n {
                let (dx, dy) = (centres[i][0] - centres[j][0], centres[i][1] - centres[j][1]);
                let reach = radii[i] + radii[j] + gap;
                let d2 = dx * dx + dy * dy;
                if d2 >= reach * reach {
                    continue;
                }
                overlapping = true;
                let d = d2.sqrt().max(1e-9);
                let (ux, uy) = if d2 < 1e-12 { (1.0, 0.0) } else { (dx / d, dy / d) };
                let overlap = reach - d;
                let (wi, wj) = (radii[i] * radii[i] + 1e-9, radii[j] * radii[j] + 1e-9);
                let (si, sj) = (wj / (wi + wj), wi / (wi + wj)); // small discs move more
                shift[i][0] += ux * overlap * si * 0.5;
                shift[i][1] += uy * overlap * si * 0.5;
                shift[j][0] -= ux * overlap * sj * 0.5;
                shift[j][1] -= uy * overlap * sj * 0.5;
            }
        }
        let settling = round as f64 > rounds as f64 * 0.6;
        if settling && !overlapping {
            break;
        }
        for i in 0..n {
            centres[i][0] += shift[i][0];
            centres[i][1] += shift[i][1];
            if !settling {
                centres[i][0] *= 0.992; // gravity, so the picture stays compact
                centres[i][1] *= 0.992;
            }
        }
    }
}

/// Positions (x, y interleaved) for everybody.
///
/// `fine` is each person's small group, `top_of_fine` the community of each
/// small group, `top_links` the weighted links between communities.
pub fn compute(degree: &[u32], radius: &[f32], fine: &[u32], top_of_fine: &[u32], tops: usize, top_links: &[(u32, u32, f64)]) -> Vec<f32> {
    let n = degree.len();
    let room: Vec<f64> = radius.iter().map(|&r| (2.3 * r as f64).powi(2)).collect();
    let key: Vec<f64> = degree.iter().map(|&d| d as f64).collect();
    let (dx, dy, fine_radius) = spiral(fine, top_of_fine.len(), &room, &key);

    let fine_area: Vec<f64> = fine_radius.iter().map(|&r| PI * (r + 0.8).powi(2) * 1.25).collect();
    let (fdx, fdy, top_radius) = spiral(top_of_fine, tops, &fine_area, &fine_area);

    if tops > 3000 {
        // Too many communities to arrange pairwise: pack them on one big spiral instead.
        let area: Vec<f64> = top_radius.iter().map(|&r| PI * (r + 1.5).powi(2) * 1.3).collect();
        let (tx, ty, _) = spiral(&vec![0u32; tops], 1, &area, &area);
        let mut xy = vec![0f32; n * 2];
        for i in 0..n {
            let f = fine[i] as usize;
            let t = top_of_fine[f] as usize;
            xy[2 * i] = (tx[t] + fdx[f] + dx[i]) as f32;
            xy[2 * i + 1] = (ty[t] + fdy[f] + dy[i]) as f32;
        }
        return xy;
    }
    let mut centres = spring(tops, top_links);
    if tops > 1 {
        let (mut cx, mut cy) = (0.0, 0.0);
        for c in &centres {
            cx += c[0];
            cy += c[1];
        }
        let spread = centres
            .iter()
            .map(|c| (c[0] - cx / tops as f64).abs().max((c[1] - cy / tops as f64).abs()))
            .fold(1e-9, f64::max);
        let target = top_radius.iter().map(|r| r * r).sum::<f64>().sqrt() * 1.6;
        for c in centres.iter_mut() {
            c[0] = (c[0] - cx / tops as f64) * target / spread;
            c[1] = (c[1] - cy / tops as f64) * target / spread;
        }
        let largest = top_radius.iter().cloned().fold(0.0, f64::max);
        separate(&mut centres, &top_radius, (largest * 0.03).max(2.0));
    } else if tops == 1 {
        centres[0] = [0.0, 0.0];
    }

    let mut xy = vec![0f32; n * 2];
    for i in 0..n {
        let f = fine[i] as usize;
        let t = top_of_fine[f] as usize;
        xy[2 * i] = (centres[t][0] + fdx[f] + dx[i]) as f32;
        xy[2 * i + 1] = (centres[t][1] + fdy[f] + dy[i]) as f32;
    }
    xy
}

/// A small, repeatable source of random numbers.
struct Dice(u64);
impl Dice {
    fn next(&mut self) -> f64 {
        self.0 = self.0.wrapping_add(0x9E3779B97F4A7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D049BB133111EB);
        ((z ^ (z >> 31)) >> 11) as f64 / (1u64 << 53) as f64
    }
    /// Roughly bell-shaped, centred on zero.
    fn bell(&mut self) -> f64 {
        (self.next() + self.next() + self.next() + self.next() - 2.0) * 1.73
    }
}

/// The shapes the picture can take. The first is the packed map made by `compute`.
pub const SHAPES: [&str; 5] = ["bubbles", "blocks", "wheel", "clouds", "galaxy"];

pub fn shape(kind: &str, community: &[u32], sizes: &[u32], lump: Option<u32>, map: &[f32], by_degree: &[u32]) -> Vec<f32> {
    match kind {
        "blocks" => blocks(community, sizes, by_degree),
        "wheel" => wheel(community, sizes, by_degree),
        "clouds" => clouds(community, sizes, lump, map, by_degree),
        _ => galaxy(community, sizes, lump, map, by_degree),
    }
}

/// Every group a square block of dots, the blocks laid out in rows from the biggest down:
/// the easiest shape for comparing sizes. Inside a block the best connected come first.
fn blocks(community: &[u32], sizes: &[u32], by_degree: &[u32]) -> Vec<f32> {
    let step = 2.3;
    let side: Vec<f64> = sizes.iter().map(|&m| (m as f64).sqrt().ceil().max(1.0)).collect();
    let gap = |c: usize| 5.0 + side[c] * step * 0.07;
    let area: f64 = (0..sizes.len()).map(|c| (side[c] * step + gap(c)).powi(2)).sum();
    let width = area.sqrt() * 1.9;
    let mut corner = vec![[0f64; 2]; sizes.len()];
    let (mut x, mut y, mut tallest) = (0f64, 0f64, 0f64);
    for c in 0..sizes.len() {
        let size = side[c] * step;
        if x > 0.0 && x + size > width {
            x = 0.0;
            y += tallest;
            tallest = 0.0;
        }
        corner[c] = [x, y];
        x += size + gap(c);
        tallest = tallest.max(size + gap(c));
    }
    let (mid_x, mid_y) = (width / 2.0, (y + tallest) / 2.0);
    let mut rank = vec![0u32; sizes.len()];
    let mut xy = vec![0f32; community.len() * 2];
    for &person in by_degree {
        let i = person as usize;
        let c = community[i] as usize;
        let k = rank[c] as f64;
        rank[c] += 1;
        // A little unevenness, or the perfect grid shimmers when seen from far away.
        let mut dice = Dice((c as u64) << 32 | k as u64);
        let (jx, jy) = ((dice.next() - 0.5) * step * 0.7, (dice.next() - 0.5) * step * 0.7);
        xy[2 * i] = (corner[c][0] + (k % side[c]) * step - mid_x + jx) as f32;
        // The biggest block goes at the top (the picture's y axis points up).
        xy[2 * i + 1] = (mid_y - corner[c][1] - (k / side[c]).floor() * step + jy) as f32;
    }
    xy
}

/// One big wheel: every group a slice as wide as its share of the people,
/// with the best connected at the hub and the rest out towards the rim.
fn wheel(community: &[u32], sizes: &[u32], by_degree: &[u32]) -> Vec<f32> {
    let n = community.len();
    let total: f64 = sizes.iter().map(|&m| m as f64).sum::<f64>().max(1.0);
    let radius = 1.55 * (n as f64).sqrt() + 10.0;
    let hole = radius * 0.06;
    let mut from = vec![0f64; sizes.len()];
    let mut span = vec![0f64; sizes.len()];
    let mut angle = -PI / 2.0;
    for c in 0..sizes.len() {
        from[c] = angle;
        span[c] = 2.0 * PI * sizes[c] as f64 / total;
        angle += span[c];
    }
    let mut rank = vec![0u32; sizes.len()];
    let mut xy = vec![0f32; n * 2];
    for &person in by_degree {
        let i = person as usize;
        let c = community[i] as usize;
        let k = rank[c] as f64;
        rank[c] += 1;
        let m = sizes[c].max(1) as f64;
        // Equal room for everybody: the radius grows with the square root of the rank.
        let mut dice = Dice((c as u64) << 32 | rank[c] as u64);
        let r = (hole * hole + ((k + dice.next()) / m).min(1.0) * (radius * radius - hole * hole)).sqrt();
        // Leave a sliver between slices, as wide as a couple of dots at this radius.
        let margin = (4.0 / r).min(span[c] * 0.25);
        let a = from[c] + margin + (span[c] - 2.0 * margin) * dice.next();
        xy[2 * i] = (r * a.cos()) as f32;
        xy[2 * i + 1] = (r * a.sin()) as f32;
    }
    xy
}

/// Groups as soft clouds with no edge, sitting where the map puts them: dense
/// in the middle around the best connected, thinning out and mixing where groups meet.
fn clouds(community: &[u32], sizes: &[u32], lump: Option<u32>, map: &[f32], by_degree: &[u32]) -> Vec<f32> {
    let n = community.len();
    let tops = sizes.len();
    let mut centre = vec![[0f64; 2]; tops];
    for i in 0..n {
        let c = community[i] as usize;
        centre[c][0] += map[2 * i] as f64;
        centre[c][1] += map[2 * i + 1] as f64;
    }
    let mut extent = 1f64;
    for c in 0..tops {
        let m = sizes[c].max(1) as f64;
        centre[c] = [centre[c][0] / m * 1.45, centre[c][1] / m * 1.45];
        if Some(c as u32) != lump {
            extent = extent.max((centre[c][0].powi(2) + centre[c][1].powi(2)).sqrt());
        }
    }
    let mut rank = vec![0u32; tops];
    let mut xy = vec![0f32; n * 2];
    for &person in by_degree {
        let i = person as usize;
        let c = community[i] as usize;
        let k = rank[c];
        rank[c] += 1;
        let mut dice = Dice((c as u64) << 32 | k as u64);
        let (x, y) = if Some(c as u32) == lump {
            (dice.bell() * extent * 0.6, dice.bell() * extent * 0.6)
        } else {
            let m = sizes[c] as f64;
            let width = (0.8 * m.sqrt() + 1.5) * (0.3 + 0.9 * (k as f64 / m).sqrt());
            (centre[c][0] + dice.bell() * width, centre[c][1] + dice.bell() * width)
        };
        xy[2 * i] = x as f32;
        xy[2 * i + 1] = y as f32;
    }
    xy
}

/// The same communities drawn as a sky: each one a spiral galaxy with its best
/// connected people in the bright middle, and the people set aside as scattered stars.
fn galaxy(community: &[u32], sizes: &[u32], lump: Option<u32>, map: &[f32], by_degree: &[u32]) -> Vec<f32> {
    let n = community.len();
    let tops = sizes.len();
    let mut centre = vec![[0f64; 2]; tops];
    for i in 0..n {
        let c = community[i] as usize;
        centre[c][0] += map[2 * i] as f64;
        centre[c][1] += map[2 * i + 1] as f64;
    }
    let size_of = |c: usize| 2.1 * (sizes[c] as f64).sqrt() + 3.0;
    let mut extent = 1f64;
    for c in 0..tops {
        let m = sizes[c].max(1) as f64;
        centre[c] = [centre[c][0] / m, centre[c][1] / m];
        if Some(c as u32) != lump {
            extent = extent.max((centre[c][0].powi(2) + centre[c][1].powi(2)).sqrt());
        }
    }
    // The map is a round disc; the sky is stretched and bent into a drifting band instead.
    let warp = |x: f64, y: f64| (x * 2.3, y * 1.25 + 0.42 * extent * (x / extent * 2.2).sin());
    for c in 0..tops {
        let (x, y) = warp(centre[c][0], centre[c][1]);
        centre[c] = [x, y];
    }
    let mut rank = vec![0u32; tops];
    let mut xy = vec![0f32; n * 2];
    let mut dust = Dice(7);
    for &person in by_degree {
        let i = person as usize;
        let c = community[i] as usize;
        let k = rank[c];
        rank[c] += 1;
        if Some(c as u32) == lump {
            // Stars between the galaxies, thinning out with no edge at all.
            let (x, y) = warp(dust.bell() * extent * 0.62, dust.bell() * extent * 0.62);
            xy[2 * i] = x as f32;
            xy[2 * i + 1] = y as f32;
            continue;
        }
        let m = sizes[c] as f64;
        let size = size_of(c);
        // What kind of galaxy this is depends only on the community, so it never changes shape.
        let mut kind = Dice(0xC0FFEE ^ ((c as u64 + 1) * 0x9E3779B1));
        let arms = if m < 60.0 { 0.0 } else if m < 1500.0 { 2.0 } else { 2.0 + (kind.next() * 3.0).floor() };
        let turn = if kind.next() < 0.5 { -1.0 } else { 1.0 } * (2.2 + kind.next() * 2.2);
        let squash = 0.5 + kind.next() * 0.5;
        let tilt = kind.next() * 2.0 * PI;
        let mut dice = Dice((c as u64) << 32 | k as u64);
        let share = k as f64 / m;
        let (mut x, mut y);
        if arms == 0.0 {
            let r = size * 0.55 * share.sqrt();
            let a = dice.next() * 2.0 * PI;
            (x, y) = (r * a.cos() + dice.bell() * 0.6, r * a.sin() + dice.bell() * 0.6);
        } else if share < 0.16 {
            // The bright middle: the best connected people.
            let r = size * 0.17 * (share / 0.16).sqrt();
            let a = dice.next() * 2.0 * PI;
            (x, y) = (r * a.cos(), r * a.sin());
        } else if dice.next() < 0.12 {
            // A thin haze around the whole galaxy.
            let r = size * dice.next().sqrt();
            let a = dice.next() * 2.0 * PI;
            (x, y) = (r * a.cos(), r * a.sin());
        } else {
            let t = ((share - 0.16) / 0.84 * 0.8 + dice.next() * 0.2).min(1.0);
            let arm = (dice.next() * arms).floor();
            let r = size * (0.14 + 0.86 * t);
            let a = arm * 2.0 * PI / arms + turn * t + dice.bell() * (0.3 - 0.14 * t);
            (x, y) = (r * a.cos() + dice.bell() * size * 0.015, r * a.sin() + dice.bell() * size * 0.015);
        }
        y *= squash;
        let (sin, cos) = tilt.sin_cos();
        (x, y) = (x * cos - y * sin, x * sin + y * cos);
        xy[2 * i] = (centre[c][0] + x) as f32;
        xy[2 * i + 1] = (centre[c][1] + y) as f32;
    }
    xy
}
