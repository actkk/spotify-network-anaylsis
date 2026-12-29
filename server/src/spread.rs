//! Finding groups by label spreading.
//!
//! Everybody starts with a label of their own and then, again and again, takes
//! the label that the largest share of their ties carries. Tight groups agree
//! on one label quickly, and labels stop at the thin places between groups.
//!
//! Plain label spreading tends to let one label swallow most of a large
//! network. `balance` holds that back: a label's pull is divided by the size
//! it has already reached, raised to `balance` (0 = plain, about 0.5 = groups
//! of comparable weight).

pub fn spread(n: usize, edges: &[(u32, u32, f32)], balance: f64) -> Vec<u32> {
    // Neighbour lists with weights.
    let mut start = vec![0usize; n + 1];
    for &(a, b, _) in edges {
        start[a as usize + 1] += 1;
        start[b as usize + 1] += 1;
    }
    for i in 0..n {
        start[i + 1] += start[i];
    }
    let mut next = start.clone();
    let mut other = vec![0u32; edges.len() * 2];
    let mut weight = vec![0f32; edges.len() * 2];
    let mut strength = vec![0f64; n];
    for &(a, b, w) in edges {
        for (from, to) in [(a, b), (b, a)] {
            other[next[from as usize]] = to;
            weight[next[from as usize]] = w;
            next[from as usize] += 1;
            strength[from as usize] += w as f64;
        }
    }

    let mut label: Vec<u32> = (0..n as u32).collect();
    let mut volume = strength.clone(); // total strength carried by each label
    // A fixed shuffle, so the same data always gives the same groups.
    let mut order: Vec<u32> = (0..n as u32).filter(|&i| start[i as usize + 1] > start[i as usize]).collect();
    let mut state = 0x9E3779B97F4A7C15u64;
    for k in (1..order.len()).rev() {
        state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        order.swap(k, (state >> 33) as usize % (k + 1));
    }
    let mut seen: Vec<(u32, f32)> = Vec::new();
    for _ in 0..40 {
        let mut changed = 0usize;
        for &i in &order {
            let me = i as usize;
            seen.clear();
            seen.extend((start[me]..start[me + 1]).map(|at| (label[other[at] as usize], weight[at])));
            seen.sort_unstable_by_key(|entry| entry.0);
            let current = label[me];
            let pull = |l: u32, ties: f64| {
                // The size the label would have without this person, so staying and leaving compare fairly.
                let size = volume[l as usize] - if l == current { strength[me] } else { 0.0 };
                ties / (size + strength[me]).max(1e-9).powf(balance)
            };
            let (mut best, mut best_pull, mut current_pull) = (current, 0f64, 0f64);
            let mut at = 0;
            while at < seen.len() {
                let mut end = at;
                let mut ties = 0f64;
                while end < seen.len() && seen[end].0 == seen[at].0 {
                    ties += seen[end].1 as f64;
                    end += 1;
                }
                let p = pull(seen[at].0, ties);
                if seen[at].0 == current {
                    current_pull = p;
                }
                if p > best_pull {
                    best_pull = p;
                    best = seen[at].0;
                }
                at = end;
            }
            if best != current && best_pull > current_pull * 1.000001 {
                volume[current as usize] -= strength[me];
                volume[best as usize] += strength[me];
                label[me] = best;
                changed += 1;
            }
        }
        if changed * 2000 < order.len() {
            break;
        }
    }
    label
}

/// Label spreading in rounds: the groups of one round become the single points
/// of the next, so small groups can join into larger ones. Returns everybody's
/// small group and large group.
pub fn spread_in_rounds(n: usize, edges: &[(u32, u32, f32)], balance: f64, rounds: usize) -> (Vec<u32>, Vec<u32>) {
    let renumber = |label: &mut Vec<u32>| -> usize {
        let mut number = std::collections::HashMap::new();
        for l in label.iter_mut() {
            let next = number.len() as u32;
            *l = *number.entry(*l).or_insert(next);
        }
        number.len()
    };
    let mut fine = spread(n, edges, balance);
    let mut count = renumber(&mut fine);
    let mut top = fine.clone();
    // Remember every round. Without a check a late round can pour everything into one group.
    let mut tried = vec![(quality(edges, &top, count), top.clone())];
    for _ in 1..rounds {
        let mut between: std::collections::HashMap<(u32, u32), f32> = std::collections::HashMap::new();
        for &(a, b, w) in edges {
            let (ca, cb) = (top[a as usize], top[b as usize]);
            if ca != cb {
                *between.entry((ca.min(cb), ca.max(cb))).or_insert(0.0) += w;
            }
        }
        let mut joined: Vec<(u32, u32, f32)> = between.into_iter().map(|((a, b), w)| (a, b, w)).collect();
        joined.sort_unstable_by_key(|e| (e.0, e.1));
        // Whole groups are heavy, so they need a firmer hand than single people to keep one from taking all.
        let mut merged = spread(count, &joined, 0.9);
        let fewer = renumber(&mut merged);
        if fewer == count {
            break;
        }
        for l in top.iter_mut() {
            *l = merged[*l as usize];
        }
        count = fewer;
        tried.push((quality(edges, &top, count), top.clone()));
    }
    // Rounds near the best differ little in quality but a lot in how many groups they give,
    // and which is narrowly best changes with every new batch of data. So:
    // keep the round with the fewest groups among those that leave nearly as many ties inside
    // groups (beyond what chance would give) as the best round does.
    let best = tried.iter().map(|t| t.0).fold(f64::MIN, f64::max);
    let top = tried.into_iter().rev().find(|t| t.0 >= best - 0.02).map(|t| t.1).unwrap_or(top);
    (fine, top)
}

/// The share of ties that fall inside groups, beyond what chance would give (modularity).
fn quality(edges: &[(u32, u32, f32)], label: &[u32], count: usize) -> f64 {
    let (mut inside, mut total) = (0f64, 0f64);
    let mut strength = vec![0f64; count];
    for &(a, b, w) in edges {
        let (la, lb) = (label[a as usize] as usize, label[b as usize] as usize);
        total += w as f64;
        strength[la] += w as f64;
        strength[lb] += w as f64;
        if la == lb {
            inside += w as f64;
        }
    }
    if total == 0.0 {
        return 0.0;
    }
    inside / total - strength.iter().map(|s| (s / (2.0 * total)).powi(2)).sum::<f64>()
}

#[cfg(test)]
mod tests {
    use super::spread;

    #[test]
    fn two_cliques_joined_by_one_link_stay_apart() {
        let mut edges = Vec::new();
        for base in [0u32, 5] {
            for a in 0..5 {
                for b in (a + 1)..5 {
                    edges.push((base + a, base + b, 1.0f32));
                }
            }
        }
        edges.push((4, 5, 1.0));
        for balance in [0.0, 0.5] {
            let label = spread(10, &edges, balance);
            assert!(label[..5].iter().all(|&c| c == label[0]) && label[5..].iter().all(|&c| c == label[5]) && label[0] != label[5]);
        }
    }
}
