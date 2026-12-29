//! Louvain community detection on a weighted, undirected graph.
//!
//! Each person starts alone; people move to the neighbouring group that
//! raises modularity most, the groups are then merged into single nodes, and
//! the same is repeated on the smaller graph. Every round gives one level:
//! the first is the finest (small groups), the last the coarsest.

/// Undirected weighted graph, every edge stored from both ends.
pub struct WGraph {
    pub ptr: Vec<usize>,
    pub idx: Vec<u32>,
    pub w: Vec<f32>,
    /// Weight of links inside a merged node (zero for plain people).
    pub loops: Vec<f64>,
}

impl WGraph {
    pub fn n(&self) -> usize {
        self.ptr.len() - 1
    }

    /// `edges` holds each pair once, with `a != b`.
    pub fn from_edges(n: usize, edges: &[(u32, u32, f32)], loops: Vec<f64>) -> WGraph {
        let mut ptr = vec![0usize; n + 1];
        for &(a, b, _) in edges {
            ptr[a as usize + 1] += 1;
            ptr[b as usize + 1] += 1;
        }
        for i in 0..n {
            ptr[i + 1] += ptr[i];
        }
        let mut fill = ptr.clone();
        let mut idx = vec![0u32; edges.len() * 2];
        let mut w = vec![0f32; edges.len() * 2];
        for &(a, b, weight) in edges {
            let (ia, ib) = (a as usize, b as usize);
            idx[fill[ia]] = b;
            w[fill[ia]] = weight;
            fill[ia] += 1;
            idx[fill[ib]] = a;
            w[fill[ib]] = weight;
            fill[ib] += 1;
        }
        WGraph { ptr, idx, w, loops }
    }

    fn strength(&self, i: usize) -> f64 {
        let own: f64 = self.w[self.ptr[i]..self.ptr[i + 1]].iter().map(|&x| x as f64).sum();
        own + 2.0 * self.loops[i]
    }
}

/// One round of moving nodes between groups. Returns each node's group, numbered from 0.
fn one_level(g: &WGraph) -> (Vec<u32>, usize) {
    let n = g.n();
    let k: Vec<f64> = (0..n).map(|i| g.strength(i)).collect();
    let m2: f64 = k.iter().sum();
    let mut comm: Vec<u32> = (0..n as u32).collect();
    if m2 <= 0.0 {
        return (comm, n);
    }
    let mut tot = k.clone();
    let mut toward = vec![-1.0f64; n];
    let mut touched: Vec<u32> = Vec::new();
    for _pass in 0..40 {
        let mut moved = 0usize;
        for i in 0..n {
            if g.ptr[i] == g.ptr[i + 1] {
                continue;
            }
            let own = comm[i];
            touched.clear();
            toward[own as usize] = 0.0;
            touched.push(own);
            for e in g.ptr[i]..g.ptr[i + 1] {
                let c = comm[g.idx[e] as usize];
                if toward[c as usize] < 0.0 {
                    toward[c as usize] = 0.0;
                    touched.push(c);
                }
                toward[c as usize] += g.w[e] as f64;
            }
            tot[own as usize] -= k[i];
            let mut best = own;
            let mut best_gain = toward[own as usize] - tot[own as usize] * k[i] / m2;
            for &c in &touched {
                let gain = toward[c as usize] - tot[c as usize] * k[i] / m2;
                if gain > best_gain + 1e-10 {
                    best_gain = gain;
                    best = c;
                }
            }
            tot[best as usize] += k[i];
            if best != own {
                comm[i] = best;
                moved += 1;
            }
            for &c in &touched {
                toward[c as usize] = -1.0;
            }
        }
        if moved * 2000 < n.max(1) {
            break;
        }
    }
    let mut renumber = vec![u32::MAX; n];
    let mut next = 0u32;
    for c in comm.iter_mut() {
        if renumber[*c as usize] == u32::MAX {
            renumber[*c as usize] = next;
            next += 1;
        }
        *c = renumber[*c as usize];
    }
    (comm, next as usize)
}

fn merge(g: &WGraph, comm: &[u32], groups: usize) -> WGraph {
    let mut loops = vec![0f64; groups];
    let mut pairs: Vec<(u32, u32, f32)> = Vec::new();
    for i in 0..g.n() {
        let ci = comm[i];
        loops[ci as usize] += g.loops[i];
        for e in g.ptr[i]..g.ptr[i + 1] {
            let j = g.idx[e] as usize;
            if j <= i {
                continue;
            }
            let cj = comm[j];
            if ci == cj {
                loops[ci as usize] += g.w[e] as f64;
            } else {
                pairs.push((ci.min(cj), ci.max(cj), g.w[e]));
            }
        }
    }
    pairs.sort_unstable_by(|a, b| (a.0, a.1).cmp(&(b.0, b.1)));
    let mut edges: Vec<(u32, u32, f32)> = Vec::new();
    for (a, b, w) in pairs {
        match edges.last_mut() {
            Some(last) if last.0 == a && last.1 == b => last.2 += w,
            _ => edges.push((a, b, w)),
        }
    }
    WGraph::from_edges(groups, &edges, loops)
}

/// Group membership of every original node at each level, finest first. Always at least one level.
pub fn louvain(n: usize, edges: &[(u32, u32, f32)]) -> Vec<Vec<u32>> {
    let mut graph = WGraph::from_edges(n, edges, vec![0.0; n]);
    let mut levels: Vec<Vec<u32>> = Vec::new();
    let mut current: Vec<u32> = (0..n as u32).collect();
    loop {
        let (comm, groups) = one_level(&graph);
        let stalled = groups == graph.n();
        if stalled && !levels.is_empty() {
            break;
        }
        for c in current.iter_mut() {
            *c = comm[*c as usize];
        }
        levels.push(current.clone());
        if stalled || groups <= 1 || levels.len() >= 12 {
            break;
        }
        graph = merge(&graph, &comm, groups);
    }
    levels
}
