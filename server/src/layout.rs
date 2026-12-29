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
