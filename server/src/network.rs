//! The whole network held in memory as compact arrays, ready to answer the app.
//!
//! People are numbered 0..n-1 within one snapshot. Follow links are stored in
//! compressed rows (who each person follows, who follows each person, and an
//! undirected version without bots), so a person's neighbours are a slice.

use crate::layout;
use crate::louvain::louvain;
use rusqlite::{Connection, OpenFlags};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::time::{SystemTime, UNIX_EPOCH};

pub const FLAG_READ: u8 = 1;
pub const FLAG_BOT: u8 = 2;
pub const FLAG_PRIVATE: u8 = 4;
const GRID: usize = 192;
const FOLLOWING_LIMIT: i64 = 5000;
const MIN_CHECKED: usize = 5;
const MIN_CHECKED_WITH_FOLLOWERS: usize = 8;
const MAX_ROUTES: usize = 30;

pub struct Csr {
    pub ptr: Vec<usize>,
    pub idx: Vec<u32>,
}

impl Csr {
    fn build(n: usize, pairs: &[(u32, u32)]) -> Csr {
        let mut ptr = vec![0usize; n + 1];
        for &(a, _) in pairs {
            ptr[a as usize + 1] += 1;
        }
        for i in 0..n {
            ptr[i + 1] += ptr[i];
        }
        let mut fill = ptr.clone();
        let mut idx = vec![0u32; pairs.len()];
        for &(a, b) in pairs {
            idx[fill[a as usize]] = b;
            fill[a as usize] += 1;
        }
        for i in 0..n {
            idx[ptr[i]..ptr[i + 1]].sort_unstable();
        }
        Csr { ptr, idx }
    }
    pub fn row(&self, i: u32) -> &[u32] {
        &self.idx[self.ptr[i as usize]..self.ptr[i as usize + 1]]
    }
    pub fn has(&self, a: u32, b: u32) -> bool {
        self.row(a).binary_search(&b).is_ok()
    }
    pub fn len(&self, i: u32) -> usize {
        self.ptr[i as usize + 1] - self.ptr[i as usize]
    }
}

/// How many entries two sorted rows share.
fn shared(a: &[u32], b: &[u32]) -> usize {
    let (small, large) = if a.len() <= b.len() { (a, b) } else { (b, a) };
    if large.len() > small.len() * 16 {
        return small.iter().filter(|x| large.binary_search(x).is_ok()).count();
    }
    let (mut i, mut j, mut count) = (0, 0, 0);
    while i < small.len() && j < large.len() {
        match small[i].cmp(&large[j]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => j += 1,
            std::cmp::Ordering::Equal => {
                count += 1;
                i += 1;
                j += 1;
            }
        }
    }
    count
}

/// One way of dividing the network into groups, with its own picture.
/// Where everybody is drawn, with a grid over it to answer "who is on screen".
pub struct Picture {
    pub xy: Vec<f32>,
    pub bounds: [f32; 4],
    cells: Vec<Vec<u32>>,
}

pub struct Grouping {
    pub key: &'static str,
    pub title: &'static str,
    pub basis: &'static str,
    pub community: Vec<u32>,
    pub sizes: Vec<u32>,
    /// The community that collects everybody this grouping has nothing to say about.
    pub lump: Option<u32>,
    pub modularity: f64,
    /// The picture as packed bubbles, and as a sky of spiral galaxies.
    pub map: Picture,
    pub sky: Picture,
    pub groups: Vec<Value>,
    pub bridges: Vec<(u32, u32)>,
    /// Best-connected members of the larger communities, for showing faces.
    faces: Vec<Vec<u32>>,
    labels: Vec<Option<String>>,
    /// Weight of the ties between pairs of communities.
    ties: Vec<(u32, u32, f64)>,
}

impl Grouping {
    pub fn picture(&self, sky: bool) -> &Picture {
        if sky { &self.sky } else { &self.map }
    }
}

pub struct Network {
    pub version: u64,
    pub loaded_at: f64,
    pub ids: Vec<String>,
    pub names: Vec<String>,
    lowered: Vec<String>,
    pub avatars: Vec<Option<String>>,
    followers: Vec<Option<i64>>,
    following: Vec<Option<i64>>,
    collected: Vec<Option<i64>>,
    attempted: Vec<bool>,
    oversized: Vec<bool>,
    following_read: Vec<bool>,
    private: Vec<bool>,
    pub bot: Vec<bool>,
    bot_reason: HashMap<u32, String>,
    out: Csr,
    inn: Csr,
    /// Undirected, one entry per pair, nothing through bots.
    und: Csr,
    pub links: usize,
    pub degree: Vec<u32>,
    mutual: Vec<u32>,
    pub radius: Vec<f32>,
    by_degree: Vec<u32>,
    pub index_of: HashMap<String, u32>,
    pub groupings: Vec<Grouping>,
    pub mutual_pairs: usize,
    pub pairs: usize,
    pub read: usize,
    pub bots: usize,
    top_followed: Vec<u32>,
    top_mutual: Vec<u32>,
    overview: Value,
}

pub fn database_size(path: &str) -> rusqlite::Result<(i64, i64)> {
    let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    db.busy_timeout(std::time::Duration::from_secs(30))?;
    let people: i64 = db.query_row("SELECT count(*) FROM profiles", [], |r| r.get(0))?;
    let links: i64 = db.query_row("SELECT count(*) FROM edges", [], |r| r.get(0))?;
    Ok((people, links))
}

fn https(value: Option<String>) -> Option<String> {
    value.filter(|v| v.starts_with("https://"))
}

impl Network {
    /// Read one consistent snapshot of the database and prepare it for the app.
    pub fn load(path: &str, version: u64) -> rusqlite::Result<Network> {
        let db = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
        db.busy_timeout(std::time::Duration::from_secs(60))?;
        db.execute_batch("BEGIN")?; // one read transaction: people and links from the same moment
        let mut ids = Vec::new();
        let mut names = Vec::new();
        let mut avatars = Vec::new();
        let (mut followers, mut following, mut collected) = (Vec::new(), Vec::new(), Vec::new());
        let (mut attempted, mut oversized, mut following_read, mut private) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        {
            let mut statement = db.prepare(
                "SELECT id, display_name, followers, following, avatar_url, is_private, followers_fetch_attempted, \
                 followers_oversized, followers_collected, following_fetched FROM profiles",
            )?;
            let mut rows = statement.query([])?;
            while let Some(row) = rows.next()? {
                let id: String = row.get(0)?;
                let name: Option<String> = row.get(1)?;
                names.push(name.filter(|n| !n.is_empty()).unwrap_or_else(|| id.clone()));
                ids.push(id);
                followers.push(row.get::<_, Option<i64>>(2)?);
                following.push(row.get::<_, Option<i64>>(3)?);
                avatars.push(https(row.get::<_, Option<String>>(4)?));
                private.push(row.get::<_, i64>(5)? != 0);
                attempted.push(row.get::<_, i64>(6)? != 0);
                oversized.push(row.get::<_, i64>(7)? != 0);
                collected.push(row.get::<_, Option<i64>>(8)?);
                following_read.push(row.get::<_, i64>(9)? != 0);
            }
        }
        let n = ids.len();
        let index_of: HashMap<String, u32> = ids.iter().enumerate().map(|(i, id)| (id.clone(), i as u32)).collect();
        let mut directed: Vec<(u32, u32)> = Vec::new();
        {
            let mut statement = db.prepare("SELECT source_id, target_id FROM edges")?;
            let mut rows = statement.query([])?;
            while let Some(row) = rows.next()? {
                let source = row.get_ref(0)?.as_str().unwrap_or("");
                let target = row.get_ref(1)?.as_str().unwrap_or("");
                if let (Some(&a), Some(&b)) = (index_of.get(source), index_of.get(target)) {
                    if a != b {
                        directed.push((a, b));
                    }
                }
            }
        }
        let mut marks: Vec<(String, bool)> = Vec::new();
        {
            let mut statement = db.prepare("SELECT profile_id, is_bot FROM bot_marks")?;
            let mut rows = statement.query([])?;
            while let Some(row) = rows.next()? {
                marks.push((row.get(0)?, row.get::<_, i64>(1)? != 0));
            }
        }
        db.execute_batch("ROLLBACK")?;
        drop(db);

        let out = Csr::build(n, &directed);
        let reversed: Vec<(u32, u32)> = directed.iter().map(|&(a, b)| (b, a)).collect();
        let inn = Csr::build(n, &reversed);
        drop(reversed);

        // ---- bots: accounts that follow strangers in bulk ---------------------
        let mut bot = vec![false; n];
        let mut bot_reason: HashMap<u32, String> = HashMap::new();
        for i in 0..n {
            if let Some(many) = following[i] {
                if many >= FOLLOWING_LIMIT {
                    bot[i] = true;
                    bot_reason.insert(i as u32, format!("follows {} accounts on Spotify", many));
                    continue;
                }
            }
            if names[i].trim_start().starts_with('!') {
                bot[i] = true;
                bot_reason.insert(i as u32, "name starts with '!', a trick to appear first in follower lists".to_string());
            }
        }
        for i in 0..n as u32 {
            if bot[i as usize] || out.len(i) < MIN_CHECKED {
                continue;
            }
            let checked: Vec<u32> = out.row(i).iter().cloned().filter(|&t| following_read[t as usize]).collect();
            if checked.len() < MIN_CHECKED {
                continue;
            }
            let fans = inn.row(i);
            if checked.iter().any(|t| fans.binary_search(t).is_ok()) {
                continue;
            }
            if fans.is_empty() || checked.len() >= MIN_CHECKED_WITH_FOLLOWERS {
                bot[i as usize] = true;
                bot_reason.insert(i, format!("follows {} people here and none of the {} we could check follow back", out.len(i), checked.len()));
            }
        }
        for (id, verdict) in marks {
            if let Some(&i) = index_of.get(&id) {
                bot[i as usize] = verdict;
                if verdict {
                    bot_reason.insert(i, "marked as a bot by you".to_string());
                } else {
                    bot_reason.remove(&i);
                }
            }
        }

        // ---- undirected pairs, without bots -------------------------------------
        let mut pairs: Vec<(u32, u32)> = directed
            .iter()
            .filter(|&&(a, b)| !bot[a as usize] && !bot[b as usize])
            .map(|&(a, b)| (a.min(b), a.max(b)))
            .collect();
        pairs.sort_unstable();
        pairs.dedup();
        let mut both: Vec<(u32, u32)> = Vec::with_capacity(pairs.len() * 2);
        for &(a, b) in &pairs {
            both.push((a, b));
            both.push((b, a));
        }
        let und = Csr::build(n, &both);
        drop(both);
        let degree: Vec<u32> = (0..n as u32).map(|i| und.len(i) as u32).collect();
        let radius: Vec<f32> = degree.iter().map(|&d| layout::node_radius(d)).collect();
        let is_mutual: Vec<bool> = pairs.iter().map(|&(a, b)| out.has(a, b) && out.has(b, a)).collect();
        let mut mutual = vec![0u32; n];
        for (k, &(a, b)) in pairs.iter().enumerate() {
            if is_mutual[k] {
                mutual[a as usize] += 1;
                mutual[b as usize] += 1;
            }
        }
        let mut by_degree: Vec<u32> = (0..n as u32).collect();
        by_degree.sort_by(|&a, &b| degree[b as usize].cmp(&degree[a as usize]).then(a.cmp(&b)));

        // ---- three ways of grouping, each with its own picture ---------------------
        let common: Vec<f32> = pairs.iter().map(|&(a, b)| shared(und.row(a), und.row(b)).min(8) as f32).collect();
        let plain: Vec<(u32, u32, f32)> = pairs.iter().map(|&(a, b)| (a, b, 1.0)).collect();
        let weighted: Vec<(u32, u32, f32)> = pairs
            .iter()
            .enumerate()
            .map(|(k, &(a, b))| (a, b, (if is_mutual[k] { 2.0 } else { 1.0 }) * (1.0 + common[k] / 2.0)))
            .collect();
        let friends: Vec<(u32, u32, f32)> = pairs
            .iter()
            .enumerate()
            .filter(|(k, _)| is_mutual[*k])
            .map(|(k, &(a, b))| (a, b, 1.0 + common[k] / 2.0))
            .collect();
        drop(common);

        let mut net = Network {
            version,
            loaded_at: SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0),
            lowered: names.iter().map(|name| name.to_lowercase()).collect(),
            ids,
            names,
            avatars,
            followers,
            following,
            collected,
            read: (0..n).filter(|&i| attempted[i] || following_read[i]).count(),
            bots: bot.iter().filter(|&&b| b).count(),
            attempted,
            oversized,
            following_read,
            private,
            bot,
            bot_reason,
            out,
            inn,
            und,
            links: directed.len(),
            degree,
            mutual,
            radius,
            by_degree,
            index_of,
            groupings: Vec::new(),
            mutual_pairs: is_mutual.iter().filter(|&&m| m).count(),
            pairs: pairs.len(),
            top_followed: Vec::new(),
            top_mutual: Vec::new(),
            overview: Value::Null,
        };
        drop(directed);
        drop(pairs);
        let groupings = std::thread::scope(|scope| {
            let net = &net;
            let (plain, weighted, friends) = (&plain, &weighted, &friends);
            let jobs = vec![
                scope.spawn(move || net.divide("links", "Every link counts the same (Louvain)", "Groups are found from who is linked to whom. A follow in either direction is one link, and every link counts the same.", plain, None, false)),
                scope.spawn(move || net.divide("weighted", "Closer ties count more", "Links are weighted: people who follow each other count double, and every connection two people share makes their tie stronger. Groups form around the strong ties.", weighted, None, false)),
                scope.spawn(move || net.divide("friends", "Only people who follow each other", "Only pairs who follow each other are used, so these are groups of likely real friends. People with no such tie that we could see are set aside in grey.", friends, None, false)),
                scope.spawn(move || net.divide("labels", "Label spreading (many small groups)", "Everybody takes the label that most of their connections carry, again and again until it settles. No score is optimised. The result is one large mass plus thousands of small, tight groups that Louvain would have merged into bigger ones.", plain, Some(net.spread_labels()), false)),
                scope.spawn(move || net.divide("cores", "Core layers (how deep in the network)", "People are sorted by how tightly knit their surroundings are, not by who they know. Layer k holds the people who still have k connections after everybody with fewer is peeled away, again and again. High layers are the dense heart of the network, layer 1 is its fringe.", plain, Some(net.core_layers()), true)),
            ];
            jobs.into_iter().map(|job| job.join().expect("grouping")).collect::<Vec<_>>()
        });
        net.groupings = groupings;

        let mut order: Vec<u32> = (0..n as u32).filter(|&i| !net.bot[i as usize]).collect();
        order.sort_by(|&a, &b| net.inn.len(b).cmp(&net.inn.len(a)).then(a.cmp(&b)));
        net.top_followed = order.iter().cloned().take(30).collect();
        order.sort_by(|&a, &b| net.mutual[b as usize].cmp(&net.mutual[a as usize]).then(a.cmp(&b)));
        net.top_mutual = order.iter().cloned().take(30).filter(|&i| net.mutual[i as usize] > 0).collect();
        net.overview = net.survey();
        Ok(net)
    }

    fn picture(&self, xy: Vec<f32>) -> Picture {
        let n = self.ids.len();
        let (mut min_x, mut min_y, mut max_x, mut max_y) = (f32::MAX, f32::MAX, f32::MIN, f32::MIN);
        for i in 0..n {
            min_x = min_x.min(xy[2 * i]);
            max_x = max_x.max(xy[2 * i]);
            min_y = min_y.min(xy[2 * i + 1]);
            max_y = max_y.max(xy[2 * i + 1]);
        }
        if n == 0 {
            (min_x, min_y, max_x, max_y) = (0.0, 0.0, 1.0, 1.0);
        }
        let bounds = [min_x, min_y, (max_x - min_x).max(1e-6), (max_y - min_y).max(1e-6)];
        let mut cells: Vec<Vec<u32>> = vec![Vec::new(); GRID * GRID];
        for &i in &self.by_degree {
            let (x, y) = (xy[2 * i as usize], xy[2 * i as usize + 1]);
            cells[cell_of(&bounds, x, y)].push(i); // best connected first within each cell
        }
        Picture { xy, bounds, cells }
    }

    /// Label spreading: everybody takes the label most of their connections carry, until it settles.
    fn spread_labels(&self) -> Vec<u32> {
        let n = self.ids.len();
        let mut label: Vec<u32> = (0..n as u32).collect();
        // A fixed shuffle, so the same data always gives the same groups.
        let mut order: Vec<u32> = (0..n as u32).filter(|&i| self.degree[i as usize] > 0).collect();
        let mut state = 0x9E3779B97F4A7C15u64;
        for k in (1..order.len()).rev() {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            order.swap(k, (state >> 33) as usize % (k + 1));
        }
        let mut seen: Vec<u32> = Vec::new();
        for _ in 0..25 {
            let mut changed = 0usize;
            for &i in &order {
                seen.clear();
                seen.extend(self.und.row(i).iter().map(|&v| label[v as usize]));
                seen.sort_unstable();
                let current = label[i as usize];
                let (mut best, mut best_count, mut current_count) = (current, 0usize, 0usize);
                let mut at = 0;
                while at < seen.len() {
                    let mut end = at;
                    while end < seen.len() && seen[end] == seen[at] {
                        end += 1;
                    }
                    if seen[at] == current {
                        current_count = end - at;
                    }
                    if end - at > best_count {
                        best_count = end - at;
                        best = seen[at];
                    }
                    at = end;
                }
                if best != current && best_count > current_count {
                    label[i as usize] = best;
                    changed += 1;
                }
            }
            if changed * 2000 < order.len() {
                break;
            }
        }
        label
    }

    /// Core layers: layer k holds the people who still have k connections after
    /// everybody with fewer has been peeled away, again and again.
    fn core_layers(&self) -> Vec<u32> {
        let n = self.ids.len();
        let mut degree: Vec<u32> = self.degree.clone();
        let most = degree.iter().cloned().max().unwrap_or(0) as usize;
        let mut start = vec![0usize; most + 2];
        for &d in &degree {
            start[d as usize + 1] += 1;
        }
        for d in 0..=most {
            start[d + 1] += start[d];
        }
        let mut place = vec![0usize; n];
        let mut sorted = vec![0u32; n];
        let mut next = start.clone();
        for i in 0..n {
            place[i] = next[degree[i] as usize];
            sorted[place[i]] = i as u32;
            next[degree[i] as usize] += 1;
        }
        for at in 0..n {
            let v = sorted[at];
            for &u in self.und.row(v) {
                let (du, dv) = (degree[u as usize], degree[v as usize]);
                if du > dv {
                    // Move u to the front of its bin, then shrink its degree by one.
                    let first = start[du as usize];
                    let w = sorted[first];
                    if w != u {
                        sorted.swap(first, place[u as usize]);
                        place[w as usize] = place[u as usize];
                        place[u as usize] = first;
                    }
                    start[du as usize] += 1;
                    degree[u as usize] -= 1;
                }
            }
        }
        degree
    }

    fn divide(&self, key: &'static str, title: &'static str, basis: &'static str, edges: &[(u32, u32, f32)], parts: Option<Vec<u32>>, layers: bool) -> Grouping {
        let n = self.ids.len();
        let (mut fine, mut top) = match parts {
            Some(given) => (given.clone(), given),
            None => {
                let levels = louvain(n, edges);
                (levels[0].clone(), levels[levels.len() - 1].clone())
            }
        };
        let raw_top = top.clone();
        let mut touched = vec![false; n];
        let mut total = 0f64;
        for &(a, b, w) in edges {
            touched[a as usize] = true;
            touched[b as usize] = true;
            total += w as f64;
        }
        // Everybody this grouping has no ties for goes into one last community.
        let lonely = touched.iter().any(|&t| !t);
        let (lump_top, lump_fine) = (top.iter().max().map_or(0, |m| m + 1), fine.iter().max().map_or(0, |m| m + 1));
        if lonely {
            for i in 0..n {
                if !touched[i] {
                    top[i] = lump_top;
                    fine[i] = lump_fine;
                }
            }
        }
        // Number communities by size, biggest first; the set-aside one comes last.
        let raw_count = top.iter().max().map_or(0, |m| *m as usize + 1);
        let mut raw_sizes = vec![0u32; raw_count];
        for &c in &top {
            raw_sizes[c as usize] += 1;
        }
        let mut order: Vec<u32> = (0..raw_count as u32).filter(|&c| raw_sizes[c as usize] > 0).collect();
        order.sort_by(|&a, &b| {
            let (la, lb) = (lonely && a == lump_top, lonely && b == lump_top);
            la.cmp(&lb).then(raw_sizes[b as usize].cmp(&raw_sizes[a as usize])).then(a.cmp(&b))
        });
        let mut renumber = vec![0u32; raw_count];
        for (new, &old) in order.iter().enumerate() {
            renumber[old as usize] = new as u32;
        }
        let community: Vec<u32> = top.iter().map(|&c| renumber[c as usize]).collect();
        let tops = order.len();
        let sizes: Vec<u32> = order.iter().map(|&c| raw_sizes[c as usize]).collect();
        let lump = if lonely { Some(tops as u32 - 1) } else { None };

        let mut fine_number: HashMap<u32, u32> = HashMap::new();
        let mut top_of_fine: Vec<u32> = Vec::new();
        for i in 0..n {
            let next = fine_number.len() as u32;
            let f = *fine_number.entry(fine[i]).or_insert(next);
            if f == next {
                top_of_fine.push(community[i]);
            }
            fine[i] = f;
        }

        // How good the division is, and how strongly communities are tied to each other.
        let mut inside = vec![0f64; tops];
        let mut strength = vec![0f64; tops];
        let mut between: HashMap<(u32, u32), f64> = HashMap::new();
        for &(a, b, w) in edges {
            let (ca, cb) = (community[a as usize], community[b as usize]);
            strength[ca as usize] += w as f64;
            strength[cb as usize] += w as f64;
            if ca == cb {
                inside[ca as usize] += w as f64;
            } else {
                *between.entry((ca.min(cb), ca.max(cb))).or_insert(0.0) += w as f64;
            }
        }
        let modularity = if total > 0.0 {
            (0..tops).map(|c| inside[c] / total - (strength[c] / (2.0 * total)).powi(2)).sum()
        } else {
            0.0
        };
        let mut top_links: Vec<(u32, u32, f64)> = between.into_iter().map(|((a, b), w)| (a, b, w)).collect();
        top_links.sort_by(|a, b| (a.0, a.1).cmp(&(b.0, b.1)));
        // People set aside take little room, so the groups stay the centre of the picture.
        let room: Vec<f32> = (0..n).map(|i| if touched[i] { self.radius[i] } else { self.radius[i] * 0.3 }).collect();
        let xy = layout::compute(&self.degree, &room, &fine, &top_of_fine, tops, &top_links);

        let sky = layout::galaxy(&community, &sizes, lump, &xy, &self.by_degree);
        let (map, sky) = (self.picture(xy), self.picture(sky));
        // Layers are named by their number: the higher, the more tightly knit.
        let mut labels: Vec<Option<String>> = vec![None; tops];
        if layers {
            for i in 0..n {
                let c = community[i] as usize;
                if labels[c].is_none() && Some(c as u32) != lump {
                    labels[c] = Some(format!("Layer {}", raw_top[i]));
                }
            }
        }

        // ---- the groups themselves, and the people who tie groups together --------
        let mut members: Vec<Vec<u32>> = vec![Vec::new(); tops.min(200)];
        for &i in &self.by_degree {
            let c = community[i as usize] as usize;
            if c < members.len() && members[c].len() < 6 && !self.bot[i as usize] {
                members[c].push(i);
            }
        }
        let mut read = vec![0u32; tops];
        for i in 0..n {
            if self.attempted[i] || self.following_read[i] {
                read[community[i] as usize] += 1;
            }
        }
        let groups: Vec<Value> = (0..members.len())
            .filter(|&c| Some(c as u32) != lump && sizes[c] >= 3)
            .map(|c| {
                json!({
                    "c": c,
                    "label": labels[c],
                    "size": sizes[c],
                    "read": read[c],
                    "inside": if strength[c] > 0.0 { (2.0 * inside[c] / strength[c] * 100.0).round() } else { 0.0 },
                    "people": members[c].iter().map(|&i| self.brief(i)).collect::<Vec<_>>(),
                })
            })
            .collect();
        let mut bridges: Vec<(u32, u32)> = Vec::new();
        let mut seen: Vec<u32> = Vec::new();
        for i in 0..n as u32 {
            if self.degree[i as usize] < 4 || self.bot[i as usize] {
                continue;
            }
            seen.clear();
            for &other in self.und.row(i) {
                let c = community[other as usize];
                if Some(c) != lump && sizes[c as usize] >= 5 {
                    seen.push(c);
                }
            }
            seen.sort_unstable();
            seen.dedup();
            if seen.len() >= 3 {
                bridges.push((i, seen.len() as u32));
            }
        }
        bridges.sort_by(|a, b| b.1.cmp(&a.1).then(self.degree[b.0 as usize].cmp(&self.degree[a.0 as usize])).then(a.0.cmp(&b.0)));
        bridges.truncate(30);

        Grouping { key, title, basis, community, sizes, lump, modularity, map, sky, groups, bridges, faces: members, ties: top_links, labels }
    }

    // ---- small pieces ------------------------------------------------------------
    pub fn brief(&self, i: u32) -> Value {
        let k = i as usize;
        json!({"i": i, "id": self.ids[k], "name": self.names[k], "avatar": self.avatars[k], "links": self.degree[k], "bot": self.bot[k]})
    }

    pub fn flags(&self) -> Vec<u8> {
        (0..self.ids.len())
            .map(|i| {
                (if self.attempted[i] || self.following_read[i] { FLAG_READ } else { 0 })
                    | (if self.bot[i] { FLAG_BOT } else { 0 })
                    | (if self.private[i] { FLAG_PRIVATE } else { 0 })
            })
            .collect()
    }

    /// Positions, dot sizes, community and flags for everybody, as raw little-endian arrays.
    pub fn binary(&self, g: &Grouping, sky: bool) -> Vec<u8> {
        let n = self.ids.len();
        let mut out = Vec::with_capacity(n * 15);
        for v in &g.picture(sky).xy {
            out.extend_from_slice(&v.to_le_bytes());
        }
        for v in &self.radius {
            out.extend_from_slice(&v.to_le_bytes());
        }
        for &c in &g.community {
            out.extend_from_slice(&(c.min(65535) as u16).to_le_bytes());
        }
        out.extend_from_slice(&self.flags());
        out
    }

    pub fn search(&self, text: &str, limit: usize) -> Vec<Value> {
        let mut query = text.trim().to_string();
        if query.is_empty() {
            return Vec::new();
        }
        if let Some(at) = query.find("/user/") {
            query = query[at + 6..].split('?').next().unwrap_or("").trim_matches('/').to_string();
        }
        let exact = self.index_of.get(&query).cloned();
        let needle = query.to_lowercase();
        let mut hits: Vec<(bool, u8, u32, u32)> = Vec::new();
        for (i, name) in self.lowered.iter().enumerate() {
            if name.contains(&needle) {
                let kind = if *name == needle { 0 } else if name.starts_with(&needle) { 1 } else { 2 };
                hits.push((self.bot[i], kind, u32::MAX - self.degree[i], i as u32));
            }
        }
        hits.sort_unstable();
        let mut best: Vec<u32> = Vec::new();
        if let Some(i) = exact {
            best.push(i);
        }
        for hit in hits {
            if best.len() >= limit {
                break;
            }
            if Some(hit.3) != exact {
                best.push(hit.3);
            }
        }
        best.into_iter().map(|i| self.brief(i)).collect()
    }

    // ---- one person -----------------------------------------------------------------
    pub fn person(&self, i: u32, g: &Grouping) -> Value {
        let k = i as usize;
        let (follows, fans) = (self.out.row(i), self.inn.row(i));
        let mut mutual = Vec::new();
        let mut only_out = Vec::new();
        for &p in follows {
            if fans.binary_search(&p).is_ok() { mutual.push(p) } else { only_out.push(p) }
        }
        let only_in: Vec<u32> = fans.iter().cloned().filter(|p| follows.binary_search(p).is_err()).collect();
        let listing = |people: &[u32]| -> Value {
            let mut sorted = people.to_vec();
            sorted.sort_by(|&a, &b| self.degree[b as usize].cmp(&self.degree[a as usize]).then(a.cmp(&b)));
            json!({"total": people.len(), "people": sorted.iter().take(250).map(|&p| self.brief(p)).collect::<Vec<_>>()})
        };
        let mut gaps: Vec<String> = Vec::new();
        if self.private[k] {
            gaps.push("This profile is closed, so its lists could not be read.".into());
        } else if !self.attempted[k] {
            gaps.push("This person's follower list has not been read yet. Only links found from other people's lists are shown.".into());
        } else if self.oversized[k] {
            gaps.push("The follower list is too large to read in full, so only part of it is shown.".into());
        } else if let (Some(all), Some(got)) = (self.followers[k], self.collected[k]) {
            if got < all {
                gaps.push(format!("Spotify showed {} of {} followers. Closed accounts are not listed.", got, all));
            }
        }
        if !self.following_read[k] {
            gaps.push("Who this person follows is known only where it showed up in other people's follower lists.".into());
        }
        let mut neighbours: Vec<u32> = follows.iter().chain(fans.iter()).cloned().collect();
        neighbours.sort_unstable();
        neighbours.dedup();
        let c = g.community[k];
        json!({
            "i": i, "id": self.ids[k], "name": self.names[k], "avatar": self.avatars[k], "links": self.degree[k], "bot": self.bot[k],
            "url": format!("https://open.spotify.com/user/{}", self.ids[k]),
            "followers": self.followers[k], "following": self.following[k], "private": self.private[k],
            "botReason": self.bot_reason.get(&i).cloned().unwrap_or_default(),
            "community": c, "communitySize": g.sizes[c as usize], "setAside": Some(c) == g.lump,
            "mutual": listing(&mutual), "followersOnly": listing(&only_in), "followingOnly": listing(&only_out),
            "gaps": gaps,
            "neighbours": neighbours.iter().take(20000).collect::<Vec<_>>(),
            "mutualIndex": mutual.iter().take(20000).collect::<Vec<_>>(),
            "circles": self.circles(&neighbours),
            "closest": self.closest(i),
        })
    }

    /// Friend circles: groups among one person's own neighbours who know each other.
    fn circles(&self, neighbours: &[u32]) -> Vec<Value> {
        let mut people: Vec<u32> = neighbours.iter().cloned().filter(|&p| !self.bot[p as usize]).collect();
        if people.len() > 2500 {
            people.sort_by(|&a, &b| self.degree[b as usize].cmp(&self.degree[a as usize]).then(a.cmp(&b)));
            people.truncate(2500);
            people.sort_unstable();
        }
        if people.len() < 3 {
            return Vec::new();
        }
        let local: HashMap<u32, u32> = people.iter().enumerate().map(|(k, &p)| (p, k as u32)).collect();
        let mut edges: Vec<(u32, u32, f32)> = Vec::new();
        for (k, &p) in people.iter().enumerate() {
            for other in self.und.row(p) {
                if let Some(&j) = local.get(other) {
                    if j > k as u32 {
                        edges.push((k as u32, j, if self.out.has(p, *other) && self.out.has(*other, p) { 2.0 } else { 1.0 }));
                    }
                }
            }
        }
        if edges.is_empty() {
            return Vec::new();
        }
        let levels = louvain(people.len(), &edges);
        let membership = &levels[levels.len() - 1];
        let mut inner = vec![0u32; people.len()];
        for &(a, b, _) in &edges {
            inner[a as usize] += 1;
            inner[b as usize] += 1;
        }
        let mut groups: HashMap<u32, Vec<u32>> = HashMap::new();
        for (k, &c) in membership.iter().enumerate() {
            if inner[k] > 0 {
                groups.entry(c).or_default().push(k as u32);
            }
        }
        let mut found: Vec<(usize, f64, Vec<u32>)> = Vec::new();
        for (_, mut members) in groups {
            if members.len() < 3 {
                continue;
            }
            let set: std::collections::HashSet<u32> = members.iter().cloned().collect();
            let inside = edges.iter().filter(|e| set.contains(&e.0) && set.contains(&e.1)).count();
            let possible = members.len() * (members.len() - 1) / 2;
            members.sort_by(|&a, &b| inner[b as usize].cmp(&inner[a as usize]).then(a.cmp(&b)));
            found.push((members.len(), inside as f64 / possible as f64, members));
        }
        found.sort_by(|a, b| b.0.cmp(&a.0).then(b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal)).then(a.2.cmp(&b.2)));
        found
            .into_iter()
            .take(25)
            .map(|(size, density, members)| {
                json!({
                    "size": size,
                    "density": (density * 100.0).round() / 100.0,
                    "people": members.iter().take(60).map(|&m| self.brief(people[m as usize])).collect::<Vec<_>>(),
                    "index": members.iter().map(|&m| people[m as usize]).collect::<Vec<_>>(),
                })
            })
            .collect()
    }

    /// People this person is not linked to yet but shares the most connections with.
    /// A shared connection counts for more when that connection knows few people.
    fn closest(&self, i: u32) -> Vec<Value> {
        if self.bot[i as usize] {
            return Vec::new();
        }
        let own = self.und.row(i);
        let mut score: HashMap<u32, (f64, u32)> = HashMap::new();
        for &via in own {
            let reach = self.und.row(via);
            if reach.len() < 2 || reach.len() > 3000 {
                continue; // someone with thousands of links says little about closeness
            }
            let weight = 1.0 / (reach.len() as f64).ln();
            for &other in reach {
                if other != i && own.binary_search(&other).is_err() {
                    let entry = score.entry(other).or_insert((0.0, 0));
                    entry.0 += weight;
                    entry.1 += 1;
                }
            }
        }
        let mut ranked: Vec<(u32, f64, u32)> = score.into_iter().filter(|(_, v)| v.1 >= 2).map(|(p, v)| (p, v.0, v.1)).collect();
        ranked.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal).then(a.0.cmp(&b.0)));
        ranked
            .into_iter()
            .take(15)
            .map(|(p, _, sharing)| {
                let mut entry = self.brief(p);
                entry["shared"] = json!(sharing);
                entry
            })
            .collect()
    }

    // ---- routes -------------------------------------------------------------------------
    fn distances(&self, from: u32, skip: Option<(u32, u32)>) -> Vec<u32> {
        let mut dist = vec![u32::MAX; self.ids.len()];
        let mut queue = std::collections::VecDeque::new();
        dist[from as usize] = 0;
        queue.push_back(from);
        while let Some(node) = queue.pop_front() {
            let next = dist[node as usize] + 1;
            for &other in self.und.row(node) {
                if let Some((a, b)) = skip {
                    if (node == a && other == b) || (node == b && other == a) {
                        continue;
                    }
                }
                if dist[other as usize] == u32::MAX {
                    dist[other as usize] = next;
                    queue.push_back(other);
                }
            }
        }
        dist
    }

    pub fn routes(&self, start: u32, end: u32, extra: u32) -> Value {
        if start == end {
            return json!({"steps": 0, "direct": false, "routes": []});
        }
        let direct = self.und.has(start, end);
        // When they are linked directly, the ways round that link are what is interesting.
        let skip = if direct { Some((start, end)) } else { None };
        let to_end = self.distances(end, skip);
        let steps = to_end[start as usize];
        if steps == u32::MAX {
            return json!({"steps": Value::Null, "direct": direct, "routes": []});
        }
        let budget = steps + extra.min(2);
        let mut found: Vec<Vec<u32>> = Vec::new();
        let mut path = vec![start];
        self.walk(end, budget, skip, &to_end, &mut path, &mut found);
        found.sort_by(|a, b| a.len().cmp(&b.len()));
        let routes: Vec<Value> = found
            .iter()
            .map(|route| {
                let kinds: Vec<&str> = route
                    .windows(2)
                    .map(|pair| match (self.out.has(pair[0], pair[1]), self.out.has(pair[1], pair[0])) {
                        (true, true) => "mutual",
                        (true, false) => "follows",
                        _ => "followed",
                    })
                    .collect();
                json!({"people": route.iter().map(|&p| self.brief(p)).collect::<Vec<_>>(), "kinds": kinds})
            })
            .collect();
        json!({"steps": steps, "direct": direct, "routes": routes})
    }

    fn walk(&self, end: u32, budget: u32, skip: Option<(u32, u32)>, to_end: &[u32], path: &mut Vec<u32>, found: &mut Vec<Vec<u32>>) {
        if found.len() >= MAX_ROUTES {
            return;
        }
        let node = *path.last().unwrap();
        if node == end {
            found.push(path.clone());
            return;
        }
        let used = path.len() as u32 - 1;
        let mut options: Vec<u32> = self
            .und
            .row(node)
            .iter()
            .cloned()
            .filter(|&v| {
                if let Some((a, b)) = skip {
                    if (node == a && v == b) || (node == b && v == a) {
                        return false;
                    }
                }
                to_end[v as usize] != u32::MAX && used + 1 + to_end[v as usize] <= budget && !path.contains(&v)
            })
            .collect();
        options.sort_by(|&a, &b| to_end[a as usize].cmp(&to_end[b as usize]).then(self.degree[b as usize].cmp(&self.degree[a as usize])).then(a.cmp(&b)));
        options.truncate(400);
        for next in options {
            path.push(next);
            self.walk(end, budget, skip, to_end, path, found);
            path.pop();
            if found.len() >= MAX_ROUTES {
                return;
            }
        }
    }

    // ---- what is on screen -----------------------------------------------------------------
    pub fn view(&self, g: &Grouping, sky: bool, x0: f32, y0: f32, x1: f32, y1: f32) -> Value {
        let g = g.picture(sky);
        let label = |i: u32| json!({"i": i, "name": self.names[i as usize], "avatar": self.avatars[i as usize]});
        let inside = |i: u32| {
            let (x, y) = (g.xy[2 * i as usize], g.xy[2 * i as usize + 1]);
            x >= x0 && x <= x1 && y >= y0 && y <= y1
        };
        let col = |x: f32| (((x - g.bounds[0]) / g.bounds[2] * GRID as f32).floor().max(0.0) as usize).min(GRID - 1);
        let row = |y: f32| (((y - g.bounds[1]) / g.bounds[3] * GRID as f32).floor().max(0.0) as usize).min(GRID - 1);
        let (c0, c1, r0, r1) = (col(x0), col(x1), row(y0), row(y1));
        if (c1 - c0 + 1) * (r1 - r0 + 1) > GRID * GRID / 6 {
            let people: Vec<Value> = self.by_degree.iter().take(4000).cloned().filter(|&i| inside(i)).take(80).map(label).collect();
            return json!({"people": people, "edges": [], "count": Value::Null});
        }
        let mut here: Vec<u32> = Vec::new();
        'cells: for r in r0..=r1 {
            for c in c0..=c1 {
                for &i in &g.cells[r * GRID + c] {
                    if inside(i) {
                        here.push(i);
                    }
                }
                if here.len() > 200_000 {
                    break 'cells;
                }
            }
        }
        here.sort_by(|&a, &b| self.degree[b as usize].cmp(&self.degree[a as usize]).then(a.cmp(&b)));
        let mut edges: Vec<u32> = Vec::new();
        if !here.is_empty() && here.len() <= 2500 {
            let mut present = vec![false; self.ids.len()];
            for &i in &here {
                present[i as usize] = true;
            }
            'people: for &i in &here {
                for &other in self.out.row(i) {
                    if present[other as usize] {
                        edges.push(i);
                        edges.push(other);
                        if edges.len() > 60_000 {
                            break 'people;
                        }
                    }
                }
            }
        }
        json!({"people": here.iter().take(80).map(|&i| label(i)).collect::<Vec<_>>(), "edges": edges, "count": here.len()})
    }

    // ---- analyses of the whole network ---------------------------------------------------------
    pub fn insights(&self, g: &Grouping) -> Value {
        let with = |i: u32, key: &str, value: u32| {
            let mut entry = self.brief(i);
            entry[key] = json!(value);
            entry
        };
        let size_labels = ["3–10", "11–50", "51–200", "201–1,000", "1,001–10,000", "over 10,000"];
        let mut size_counts = [0u32; 6];
        for (c, &size) in g.sizes.iter().enumerate() {
            if Some(c as u32) == g.lump || size < 3 {
                continue;
            }
            let bucket = match size { 0..=10 => 0, 11..=50 => 1, 51..=200 => 2, 201..=1000 => 3, 1001..=10000 => 4, _ => 5 };
            size_counts[bucket] += 1;
        }
        json!({
            "overview": self.overview,
            "groupSizes": size_labels.iter().zip(size_counts.iter()).map(|(label, count)| json!({"label": label, "count": count})).collect::<Vec<_>>(),
            "groups": g.groups,
            "groupCount": g.sizes.len() - g.lump.map_or(0, |_| 1),
            "setAside": g.lump.map_or(0, |c| g.sizes[c as usize]),
            "modularity": (g.modularity * 100.0).round() / 100.0,
            "mostFollowed": self.top_followed.iter().map(|&i| with(i, "count", self.inn.len(i) as u32)).collect::<Vec<_>>(),
            "mostMutual": self.top_mutual.iter().map(|&i| with(i, "count", self.mutual[i as usize])).collect::<Vec<_>>(),
            "bridges": g.bridges.iter().map(|&(i, count)| with(i, "count", count)).collect::<Vec<_>>(),
        })
    }

    pub fn group(&self, g: &Grouping, c: u32) -> Value {
        let mut members: Vec<u32> = Vec::new();
        for &i in &self.by_degree {
            if g.community[i as usize] == c {
                members.push(i);
                if members.len() >= 30_000 {
                    break;
                }
            }
        }
        let mut linked: Vec<(u32, f64)> = g
            .ties
            .iter()
            .filter(|t| t.0 == c || t.1 == c)
            .map(|t| (if t.0 == c { t.1 } else { t.0 }, t.2))
            .filter(|t| Some(t.0) != g.lump)
            .collect();
        linked.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal).then(a.0.cmp(&b.0)));
        let total: f64 = linked.iter().map(|t| t.1).sum();
        json!({
            "c": c,
            "label": g.labels[c as usize],
            "size": g.sizes[c as usize],
            "people": members.iter().take(200).map(|&i| self.brief(i)).collect::<Vec<_>>(),
            "index": members,
            "linked": linked.iter().take(8).map(|&(other, weight)| json!({
                "c": other,
                "label": g.labels[other as usize],
                "size": g.sizes[other as usize],
                "share": if total > 0.0 { (weight / total * 100.0).round() } else { 0.0 },
                "people": g.faces.get(other as usize).map(|f| f.iter().take(3).map(|&i| self.brief(i)).collect::<Vec<_>>()).unwrap_or_default(),
            })).collect::<Vec<_>>(),
        })
    }
}

impl Network {
    /// How many steps everybody is from one person (255 = cannot be reached), one byte each.
    pub fn reach(&self, from: u32) -> Vec<u8> {
        self.distances(from, None).into_iter().map(|d| d.min(255) as u8).collect()
    }

    /// Numbers about the network as a whole. The slower ones are measured on a sample.
    fn survey(&self) -> Value {
        let n = self.ids.len();
        let labels = ["1", "2", "3–5", "6–10", "11–50", "51–200", "over 200"];
        let mut counts = [0u32; 7];
        let mut linked = 0u64;
        for i in 0..n {
            let d = self.degree[i];
            if d == 0 {
                continue;
            }
            linked += 1;
            counts[match d { 1 => 0, 2 => 1, 3..=5 => 2, 6..=10 => 3, 11..=50 => 4, 51..=200 => 5, _ => 6 }] += 1;
        }
        // Steps between people, measured from a spread of starting points.
        let starts: Vec<u32> = (0..24).filter_map(|k| (k * n / 24..n).map(|i| i as u32).find(|&i| self.degree[i as usize] >= 2)).collect();
        let mut steps = [0u64; 12];
        let (mut reached, mut sum) = (0u64, 0u64);
        for &from in &starts {
            for d in self.distances(from, None) {
                if d != 0 && d != u32::MAX {
                    steps[(d as usize).min(11)] += 1;
                    reached += 1;
                    sum += d as u64;
                }
            }
        }
        let farthest = (1..12).rev().find(|&d| steps[d] > 0).unwrap_or(1);
        // How often two of a person's connections are also connected to each other.
        let candidates: Vec<u32> = (0..n as u32).filter(|&i| (2..=300).contains(&self.degree[i as usize])).collect();
        let stride = (candidates.len() / 3000).max(1);
        let (mut closed, mut sampled) = (0f64, 0u32);
        for &i in candidates.iter().step_by(stride) {
            let row = self.und.row(i);
            let among: usize = row.iter().map(|&v| shared(row, self.und.row(v))).sum();
            closed += among as f64 / (row.len() * (row.len() - 1)) as f64;
            sampled += 1;
        }
        json!({
            "linkedPeople": linked,
            "averageLinks": if linked > 0 { (self.pairs as f64 * 2.0 / linked as f64 * 10.0).round() / 10.0 } else { 0.0 },
            "degrees": labels.iter().zip(counts.iter()).map(|(label, count)| json!({"label": label, "count": count})).collect::<Vec<_>>(),
            "steps": (1..=farthest).map(|d| json!({"label": if d == 11 { "11+".to_string() } else { d.to_string() }, "count": steps[d]})).collect::<Vec<_>>(),
            "averageSteps": if reached > 0 { (sum as f64 / reached as f64 * 10.0).round() / 10.0 } else { 0.0 },
            "stepSamples": starts.len(),
            "clustering": if sampled > 0 { (closed / sampled as f64 * 100.0).round() } else { 0.0 },
            "clusteringSamples": sampled,
        })
    }
}

fn cell_of(bounds: &[f32; 4], x: f32, y: f32) -> usize {
    let col = (((x - bounds[0]) / bounds[2] * GRID as f32).floor().max(0.0) as usize).min(GRID - 1);
    let row = (((y - bounds[1]) / bounds[3] * GRID as f32).floor().max(0.0) as usize).min(GRID - 1);
    row * GRID + col
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample() -> (std::path::PathBuf, Network) {
        let path = std::env::temp_dir().join(format!("spotify-graph-test-{}-{:?}.db", std::process::id(), std::thread::current().id()));
        let _ = std::fs::remove_file(&path);
        let db = Connection::open(&path).unwrap();
        db.execute_batch(
            "CREATE TABLE profiles (id TEXT PRIMARY KEY, display_name TEXT, followers INTEGER, following INTEGER, avatar_url TEXT,
               is_private INTEGER NOT NULL DEFAULT 0, followers_fetch_attempted INTEGER NOT NULL DEFAULT 0,
               followers_oversized INTEGER NOT NULL DEFAULT 0, followers_collected INTEGER, following_fetched INTEGER NOT NULL DEFAULT 0);
             CREATE TABLE edges (source_id TEXT NOT NULL, target_id TEXT NOT NULL, PRIMARY KEY (source_id, target_id));
             CREATE TABLE bot_marks (profile_id TEXT PRIMARY KEY, is_bot INTEGER NOT NULL);",
        )
        .unwrap();
        let people = [("ann", "Ann", 1, 1), ("bob", "Bob", 1, 0), ("cem", "Cem", 0, 0), ("dee", "Dee", 0, 0), ("eve", "Eve", 0, 0),
                      ("far", "Far away", 0, 0), ("spam", "!first", 0, 0), ("<x>", "<script>alert(1)</script>", 0, 0)];
        for (id, name, read, following_read) in people {
            let picture = if id == "<x>" { "javascript:alert(1)" } else { "https://i.scdn.co/image/x" };
            db.execute(
                "INSERT INTO profiles (id, display_name, followers, following, avatar_url, followers_fetch_attempted, followers_collected, following_fetched) VALUES (?1, ?2, 2, 2, ?3, ?4, 2, ?5)",
                rusqlite::params![id, name, picture, read, following_read],
            )
            .unwrap();
        }
        let links = [("ann", "bob"), ("bob", "ann"), ("ann", "cem"), ("cem", "ann"), ("bob", "cem"), ("cem", "bob"), ("cem", "dee"),
                     ("dee", "eve"), ("eve", "far"), ("ann", "eve"), ("<x>", "ann"), ("spam", "ann"), ("spam", "far"), ("ghost", "ann")];
        for (a, b) in links {
            db.execute("INSERT INTO edges VALUES (?1, ?2)", [a, b]).unwrap();
        }
        drop(db);
        let net = Network::load(path.to_str().unwrap(), 1).unwrap();
        (path, net)
    }

    fn ids(net: &Network, people: &Value) -> Vec<String> {
        let mut found: Vec<String> = people.as_array().unwrap().iter().map(|p| p["id"].as_str().unwrap().to_string()).collect();
        found.sort();
        let _ = net;
        found
    }

    #[test]
    fn snapshot_groups_search_person_and_routes() {
        let (path, net) = sample();
        let at = |id: &str| net.index_of[id];
        assert_eq!((net.ids.len(), net.links), (8, 13)); // the link from an unknown profile is ignored
        assert!(net.bot[at("spam") as usize] && net.degree[at("spam") as usize] == 0);
        assert_eq!(net.groupings.len(), 5);
        for g in &net.groupings {
            assert!(g.map.xy.iter().chain(g.sky.xy.iter()).all(|v| v.is_finite()));
            assert_eq!((net.binary(g, false).len(), net.binary(g, true).len()), (8 * 15, 8 * 15));
            assert_eq!(g.sizes.iter().sum::<u32>(), 8);
        }
        // Only pairs who follow each other form groups in the "friends" grouping; the rest are set aside.
        let friends = &net.groupings[2];
        let lump = friends.lump.unwrap();
        assert_eq!(friends.community[at("ann") as usize], friends.community[at("bob") as usize]);
        assert_eq!(friends.community[at("far") as usize], lump);
        assert_ne!(friends.community[at("ann") as usize], lump);

        assert_eq!(net.search("an", 20)[0]["name"], "Ann");
        assert_eq!(net.search("https://open.spotify.com/user/bob?si=abc", 20)[0]["id"], "bob");
        let ann = net.person(at("ann"), &net.groupings[0]);
        assert_eq!(ids(&net, &ann["mutual"]["people"]), vec!["bob", "cem"]);
        assert_eq!(ids(&net, &ann["followingOnly"]["people"]), vec!["eve"]);
        assert_eq!(ids(&net, &ann["followersOnly"]["people"]), vec!["<x>", "spam"]);
        assert_eq!(ann["gaps"].as_array().unwrap().len(), 0);
        assert!(net.person(at("dee"), &net.groupings[0])["gaps"][0].as_str().unwrap().contains("not been read"));
        assert!(net.person(at("<x>"), &net.groupings[0])["avatar"].is_null()); // only https pictures are passed on

        let far = net.routes(at("ann"), at("far"), 0);
        assert_eq!((far["steps"].as_u64(), far["direct"].as_bool()), (Some(2), Some(false)));
        let names: Vec<&str> = far["routes"][0]["people"].as_array().unwrap().iter().map(|p| p["id"].as_str().unwrap()).collect();
        assert_eq!(names, vec!["ann", "eve", "far"]); // not the shortcut through the bot
        assert_eq!(far["routes"][0]["kinds"], json!(["follows", "follows"]));
        let direct = net.routes(at("ann"), at("bob"), 0);
        assert_eq!((direct["steps"].as_u64(), direct["direct"].as_bool()), (Some(2), Some(true)));
        let longer = net.routes(at("ann"), at("dee"), 1);
        let lengths: std::collections::BTreeSet<usize> = longer["routes"].as_array().unwrap().iter().map(|r| r["people"].as_array().unwrap().len() - 1).collect();
        assert_eq!(lengths.into_iter().collect::<Vec<_>>(), vec![2, 3]);

        let everything = net.view(&net.groupings[0], true, -1e6, -1e6, 1e6, 1e6);
        assert!(!everything["people"].as_array().unwrap().is_empty());
        let reach = net.reach(at("ann"));
        assert_eq!((reach[at("ann") as usize], reach[at("bob") as usize], reach[at("far") as usize], reach[at("spam") as usize]), (0, 1, 2, 255));
        assert_eq!(net.overview["degrees"][0]["count"], 2); // "far" and "<x>" have one link each
        assert!(net.group(&net.groupings[0], 0)["linked"].is_array());
        // Ann, Bob and Cem all know each other: a core of 2. Far hangs on by one link.
        let cores = net.core_layers();
        assert_eq!((cores[at("ann") as usize], cores[at("bob") as usize], cores[at("far") as usize], cores[at("spam") as usize]), (2, 2, 1, 0));
        let spread = net.spread_labels();
        assert_eq!(spread[at("ann") as usize], spread[at("bob") as usize]);
        let insights = net.insights(&net.groupings[0]);
        assert_eq!(insights["mostMutual"][0]["count"], 2);
        let _ = std::fs::remove_file(path);
    }

    #[test]
    fn louvain_separates_two_cliques_joined_by_one_link() {
        let mut edges = Vec::new();
        for base in [0u32, 5] {
            for a in 0..5 {
                for b in (a + 1)..5 {
                    edges.push((base + a, base + b, 1.0f32));
                }
            }
        }
        edges.push((4, 5, 1.0));
        let levels = louvain(10, &edges);
        let top = levels.last().unwrap();
        assert!(top[..5].iter().all(|&c| c == top[0]) && top[5..].iter().all(|&c| c == top[5]) && top[0] != top[5]);
    }
}
