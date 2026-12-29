//! The app's server: reads the follow network from the SQLite database and
//! answers the browser. It listens on this computer only and never writes
//! to the database.

mod layout;
mod spread;
mod network;

use network::{database_size, Grouping, Network};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};
use tiny_http::{Header, Method, Request, Response, Server};

const CSP: &str = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data: blob:; \
                   connect-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

struct State {
    database: String,
    statics: PathBuf,
    network: RwLock<Arc<Network>>,
    pending: RwLock<(i64, i64)>,
    loading: AtomicBool,
    wanted: AtomicBool,
}

struct Reply {
    status: u16,
    kind: &'static str,
    body: Vec<u8>,
    cache: bool,
}

impl Reply {
    fn json(value: Value) -> Reply {
        Reply { status: 200, kind: "application/json", body: value.to_string().into_bytes(), cache: false }
    }
    fn error(status: u16, message: &str) -> Reply {
        Reply { status, kind: "application/json", body: json!({"detail": message}).to_string().into_bytes(), cache: false }
    }
}

fn decode(text: &str) -> String {
    let bytes = text.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'+' => out.push(b' '),
            b'%' if i + 3 <= bytes.len() && text.is_char_boundary(i + 1) && text.is_char_boundary(i + 3) => {
                match u8::from_str_radix(&text[i + 1..i + 3], 16) {
                    Ok(byte) => {
                        out.push(byte);
                        i += 2;
                    }
                    Err(_) => out.push(b'%'),
                }
            }
            other => out.push(other),
        }
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn query(url: &str) -> (String, HashMap<String, String>) {
    let (path, rest) = url.split_once('?').unwrap_or((url, ""));
    let mut map = HashMap::new();
    for pair in rest.split('&').filter(|p| !p.is_empty()) {
        let (key, value) = pair.split_once('=').unwrap_or((pair, ""));
        map.insert(decode(key), decode(value));
    }
    (path.to_string(), map)
}

fn number<T: std::str::FromStr>(params: &HashMap<String, String>, key: &str) -> Option<T> {
    params.get(key).and_then(|v| v.parse().ok())
}

fn api(state: &State, method: &Method, path: &str, params: &HashMap<String, String>) -> Reply {
    let net = state.network.read().unwrap().clone();
    if path == "/api/meta" {
        let pending = *state.pending.read().unwrap();
        let groupings: Vec<Value> = net
            .groupings
            .iter()
            .map(|g| {
                // Sizes are sorted biggest first, with the set-aside community last.
                let placed: Vec<u32> = g.sizes.iter().enumerate().filter(|(c, &s)| Some(*c as u32) != g.lump && s >= 3).map(|(_, &s)| s).collect();
                let total: u64 = placed.iter().map(|&s| s as u64).sum();
                let (mut running, mut half) = (0u64, 0usize);
                for &s in &placed {
                    if running * 2 >= total {
                        break;
                    }
                    running += s as u64;
                    half += 1;
                }
                json!({"key": g.key, "title": g.title, "basis": g.basis, "communities": g.sizes.len() - g.lump.map_or(0, |_| 1),
                       "lump": g.lump, "groups": placed.len(), "largest": placed.first().copied().unwrap_or(0), "placed": total,
                       "half": half, "setAside": g.lump.map_or(0, |l| g.sizes[l as usize]), "quality": (g.modularity * 100.0).round() / 100.0})
            })
            .collect();
        return Reply::json(json!({
            "version": net.version, "people": net.ids.len(), "links": net.links, "bots": net.bots, "read": net.read,
            "pairs": net.pairs, "mutualPairs": net.mutual_pairs, "loadedAt": net.loaded_at, "groupings": groupings,
            "inDatabase": {"people": pending.0, "links": pending.1}, "loading": state.loading.load(Ordering::Relaxed),
        }));
    }
    if path == "/api/reload" {
        if *method != Method::Post {
            return Reply::error(405, "Use POST.");
        }
        let started = !state.loading.load(Ordering::Relaxed);
        state.wanted.store(true, Ordering::Relaxed);
        return Reply::json(json!({"started": started}));
    }
    if *method != Method::Get {
        return Reply::error(405, "Use GET.");
    }
    if number::<u64>(params, "v") != Some(net.version) {
        return Reply::error(409, "The network was reloaded. Refresh to see the new data.");
    }
    let grouping: &Grouping = match params.get("g") {
        Some(key) => match net.groupings.iter().find(|g| g.key == key) {
            Some(g) => g,
            None => return Reply::error(400, "No such grouping."),
        },
        None => &net.groupings[0],
    };
    let shape = params.get("s").map_or("bubbles", |s| s.as_str());
    let person = |text: &str| text.parse::<u32>().ok().filter(|&i| (i as usize) < net.ids.len());
    match path {
        "/api/nodes.bin" => Reply { status: 200, kind: "application/octet-stream", body: net.binary(grouping, shape), cache: false },
        "/api/search" => {
            let text = params.get("q").map(|q| q.chars().take(200).collect::<String>()).unwrap_or_default();
            Reply::json(json!({"people": net.search(&text, 20)}))
        }
        "/api/find" => match params.get("id").and_then(|id| net.index_of.get(id)) {
            Some(&i) => Reply::json(net.brief(i)),
            None => Reply::error(404, "No such person."),
        },
        "/api/route" => match (params.get("a").and_then(|a| person(a)), params.get("b").and_then(|b| person(b))) {
            (Some(a), Some(b)) => Reply::json(net.routes(a, b, number::<u32>(params, "extra").unwrap_or(0))),
            _ => Reply::error(404, "No such person."),
        },
        "/api/view" => match (number::<f32>(params, "x0"), number::<f32>(params, "y0"), number::<f32>(params, "x1"), number::<f32>(params, "y1")) {
            (Some(x0), Some(y0), Some(x1), Some(y1)) if x0.is_finite() && y0.is_finite() && x1.is_finite() && y1.is_finite() => {
                Reply::json(net.view(grouping, shape, x0.min(x1), y0.min(y1), x0.max(x1), y0.max(y1)))
            }
            _ => Reply::error(400, "A box needs x0, y0, x1 and y1."),
        },
        "/api/insights" => Reply::json(net.insights(grouping)),
        "/api/group" => match number::<u32>(params, "c").filter(|&c| (c as usize) < grouping.sizes.len()) {
            Some(c) => Reply::json(net.group(grouping, c)),
            None => Reply::error(404, "No such group."),
        },
        _ => {
            if let Some(rest) = path.strip_prefix("/api/person/") {
                return match person(rest) {
                    Some(i) => Reply::json(net.person(i, grouping)),
                    None => Reply::error(404, "No such person."),
                };
            }
            if let Some(rest) = path.strip_prefix("/api/reach/") {
                return match person(rest) {
                    Some(i) => Reply { status: 200, kind: "application/octet-stream", body: net.reach(i), cache: false },
                    None => Reply::error(404, "No such person."),
                };
            }
            if let Some(rest) = path.strip_prefix("/api/brief/") {
                return match person(rest) {
                    Some(i) => Reply::json(net.brief(i)),
                    None => Reply::error(404, "No such person."),
                };
            }
            Reply::error(404, "Not found.")
        }
    }
}

fn file(statics: &Path, path: &str) -> Reply {
    let name = if path == "/" { "index.html".to_string() } else { path.trim_start_matches('/').to_string() };
    // Only plain names inside the built app: no "..", no hidden files, at most one folder deep.
    let safe = name.split('/').count() <= 2
        && name.split('/').all(|part| !part.is_empty() && !part.starts_with('.') && part.chars().all(|c| c.is_ascii_alphanumeric() || "._-".contains(c)));
    if !safe {
        return Reply::error(404, "Not found.");
    }
    let kind = match name.rsplit('.').next().unwrap_or("") {
        "html" => "text/html; charset=utf-8",
        "js" => "text/javascript; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "ico" => "image/x-icon",
        "json" | "map" => "application/json",
        _ => "application/octet-stream",
    };
    match std::fs::read(statics.join(&name)) {
        Ok(body) => Reply { status: 200, kind, body, cache: name.starts_with("assets/") },
        Err(_) => Reply::error(404, "Not found."),
    }
}

fn handle(state: &State, request: Request) {
    let url = request.url().to_string();
    let (path, params) = query(&url);
    let gzip = request.headers().iter().any(|h| h.field.equiv("Accept-Encoding") && h.value.as_str().contains("gzip"));
    // Only this computer may talk to the app: refuse anything arriving under another host name.
    let local = request
        .headers()
        .iter()
        .find(|h| h.field.equiv("Host"))
        .map(|h| {
            let host = h.value.as_str();
            host.starts_with("127.0.0.1") || host.starts_with("localhost") || host.starts_with("[::1]")
        })
        .unwrap_or(false);
    let mut reply = if !local {
        Reply::error(403, "This app only answers on this computer.")
    } else if path.starts_with("/api/") {
        api(state, request.method(), &path, &params)
    } else if *request.method() == Method::Get {
        file(&state.statics, &path)
    } else {
        Reply::error(405, "Use GET.")
    };
    let mut headers = vec![
        Header::from_bytes("Content-Type", reply.kind).unwrap(),
        Header::from_bytes("Content-Security-Policy", CSP).unwrap(),
        Header::from_bytes("X-Content-Type-Options", "nosniff").unwrap(),
        Header::from_bytes("Referrer-Policy", "no-referrer").unwrap(),
        Header::from_bytes("Cache-Control", if reply.cache { "public, max-age=31536000, immutable" } else { "no-store" }).unwrap(),
    ];
    if gzip && reply.body.len() > 2000 {
        let mut encoder = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::fast());
        if encoder.write_all(&reply.body).is_ok() {
            if let Ok(packed) = encoder.finish() {
                reply.body = packed;
                headers.push(Header::from_bytes("Content-Encoding", "gzip").unwrap());
            }
        }
    }
    let mut response = Response::from_data(reply.body).with_status_code(reply.status);
    for header in headers {
        response.add_header(header);
    }
    let _ = request.respond(response);
}

fn reload(state: &State) {
    state.loading.store(true, Ordering::Relaxed);
    let version = state.network.read().unwrap().version + 1;
    let began = Instant::now();
    match Network::load(&state.database, version) {
        Ok(fresh) => {
            println!("Loaded {} people and {} follow links in {:.1} s", fresh.ids.len(), fresh.links, began.elapsed().as_secs_f64());
            *state.network.write().unwrap() = Arc::new(fresh);
        }
        Err(error) => eprintln!("Could not reload the network: {error}"),
    }
    state.loading.store(false, Ordering::Relaxed);
}

/// Keeps an eye on the database and swaps in a fresh snapshot when it has grown.
fn watch(state: Arc<State>, refresh: Duration) {
    let mut last_load = Instant::now();
    let mut last_check = Instant::now();
    loop {
        std::thread::sleep(Duration::from_secs(1));
        let asked = state.wanted.swap(false, Ordering::Relaxed);
        if !asked && last_check.elapsed() < Duration::from_secs(60) {
            continue;
        }
        last_check = Instant::now();
        let size = match database_size(&state.database) {
            Ok(size) => size,
            Err(error) => {
                eprintln!("Could not check the database for new data: {error}");
                continue;
            }
        };
        *state.pending.write().unwrap() = size;
        let (people, links) = {
            let net = state.network.read().unwrap();
            (net.ids.len() as i64, net.links as i64)
        };
        // `links` counts only links between known people, so compare people, and links loosely.
        let grown = size.0 != people || size.1 > links + links / 200;
        if asked || (grown && last_load.elapsed() >= refresh) {
            reload(&state);
            last_load = Instant::now();
        }
    }
}

fn option(args: &[String], name: &str) -> Option<String> {
    args.iter().position(|a| a == name).and_then(|at| args.get(at + 1)).cloned()
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    let database = option(&args, "--db").unwrap_or_else(|| "data/graph.db".to_string());
    let statics = PathBuf::from(option(&args, "--static").unwrap_or_else(|| "web/dist".to_string()));
    let port: u16 = option(&args, "--port").and_then(|p| p.parse().ok()).unwrap_or(8765);
    let refresh = option(&args, "--refresh-minutes").and_then(|m| m.parse::<f64>().ok()).unwrap_or(10.0).max(1.0);
    if !Path::new(&database).is_file() {
        eprintln!("There is no database at {database}. Run `spotify-graph scrape <profile link>` first.");
        std::process::exit(1);
    }
    if !statics.join("index.html").is_file() {
        eprintln!("The app's pages are not built yet. Run: cd web && npm install && npm run build");
        std::process::exit(1);
    }
    println!("Reading the network…");
    let began = Instant::now();
    let network = match Network::load(&database, 1) {
        Ok(network) => network,
        Err(error) => {
            eprintln!("Could not read {database}: {error}");
            std::process::exit(1);
        }
    };
    println!("Loaded {} people and {} follow links in {:.1} s", network.ids.len(), network.links, began.elapsed().as_secs_f64());
    let pending = (network.ids.len() as i64, network.links as i64);
    let state = Arc::new(State {
        database,
        statics,
        network: RwLock::new(Arc::new(network)),
        pending: RwLock::new(pending),
        loading: AtomicBool::new(false),
        wanted: AtomicBool::new(false),
    });
    // 127.0.0.1 only: the app is for this computer, not for the network it is on.
    let server = match Server::http(("127.0.0.1", port)) {
        Ok(server) => Arc::new(server),
        Err(error) => {
            eprintln!("Could not listen on port {port}: {error}");
            std::process::exit(1);
        }
    };
    {
        let state = state.clone();
        std::thread::spawn(move || watch(state, Duration::from_secs_f64(refresh * 60.0)));
    }
    println!("The app is running at http://127.0.0.1:{port}  (Ctrl+C stops it)");
    let workers: Vec<_> = (0..8)
        .map(|_| {
            let (server, state) = (server.clone(), state.clone());
            std::thread::spawn(move || loop {
                match server.recv() {
                    Ok(mut request) => {
                        // Nothing here needs a request body; drain a small one so the connection stays usable.
                        let mut sink = [0u8; 1024];
                        let _ = request.as_reader().take(65536).read(&mut sink);
                        handle(&state, request);
                    }
                    Err(_) => break,
                }
            })
        })
        .collect();
    for worker in workers {
        let _ = worker.join();
    }
}
