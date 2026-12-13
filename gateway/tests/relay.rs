//! The relay end to end: a real gateway between a client, a fake watch (admission and quota
//! leases, as `ExternalMedia.gateway_open` / `gateway_lease`) and a fake media origin.
use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use bytes::Bytes;
use futures_util::stream;
use http_body_util::combinators::BoxBody;
use http_body_util::{BodyExt, Full, StreamBody};
use hyper::body::{Frame, Incoming};
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper::{Request, Response};
use hyper_util::rt::TokioIo;
use serde_json::{Value, json};
use together_cinema_gateway::relay::hls::sign;
use together_cinema_gateway::relay::{LEASE, ledger};
use together_cinema_gateway::{Config, Gateway, serve, session};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

const PASSWORD: &str = "gateway-relay-secret";
const SECRET: &[u8] = b"source-secret-0123456789abcdef!!";
type Reply = Response<BoxBody<Bytes, Infallible>>;

fn film() -> Vec<u8> {
    (0..100_000u32).map(|i| (i % 251) as u8).collect()
}

/// What the fake watch knows and saw.
#[derive(Default)]
struct Watch {
    /// source id -> (url, kind, mode)
    sources: HashMap<String, (String, String, String)>,
    limit: u64,
    sent: u64,
    streams: i64,
    opens: Vec<Value>,
    leases: Vec<Value>,
}

struct Site {
    base: String,
    watch: Arc<Mutex<Watch>>,
    segment_fetches: Arc<AtomicUsize>,
    gateway: Arc<Gateway>,
}

async fn listen<F, Fut>(handler: F) -> String
where
    F: Fn(Request<Incoming>) -> Fut + Clone + Send + Sync + 'static,
    Fut: std::future::Future<Output = Reply> + Send + 'static,
{
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        loop {
            let (stream, _) = listener.accept().await.unwrap();
            let handler = handler.clone();
            tokio::spawn(async move {
                let service = service_fn(move |request| {
                    let handler = handler.clone();
                    async move { Ok::<_, Infallible>(handler(request).await) }
                });
                let _ = http1::Builder::new()
                    .serve_connection(TokioIo::new(stream), service)
                    .await;
            });
        }
    });
    address
}

fn reply(status: u16, headers: &[(&str, &str)], body: impl Into<Bytes>) -> Reply {
    let mut response = Response::builder().status(status);
    for (name, value) in headers {
        response = response.header(*name, *value);
    }
    response.body(Full::new(body.into()).boxed()).unwrap()
}

async fn origin(request: Request<Incoming>, segment_fetches: Arc<AtomicUsize>) -> Reply {
    let range = request.headers().get("range").map(|v| v.to_str().unwrap().to_owned());
    match request.uri().path() {
        "/film.mp4" => {
            let film = film();
            match range.as_deref().and_then(|r| r.strip_prefix("bytes=")) {
                Some(r) => {
                    let (start, end) = r.split_once('-').unwrap();
                    let start: usize = start.parse().unwrap();
                    let end: usize = end.parse().unwrap_or(film.len() - 1);
                    let content_range = format!("bytes {start}-{end}/{}", film.len());
                    reply(
                        206,
                        &[
                            ("content-type", "video/mp4"),
                            ("content-range", &content_range),
                            ("accept-ranges", "bytes"),
                            ("x-origin-only", "1"),
                        ],
                        film[start..=end].to_vec(),
                    )
                }
                None => reply(200, &[("content-type", "video/mp4")], film),
            }
        }
        "/rejected.mp4" => reply(403, &[], "refused"),
        "/master.m3u8" => reply(
            200,
            &[("content-type", "application/vnd.apple.mpegurl")],
            "#EXTM3U\n#EXT-X-MAP:URI=\"init.mp4\"\n#EXTINF:2,\nseg1.ts\n#EXT-X-ENDLIST\n",
        ),
        "/seg1.ts" => {
            segment_fetches.fetch_add(1, Ordering::SeqCst);
            tokio::time::sleep(Duration::from_millis(100)).await;
            reply(200, &[("content-type", "video/mp2t")], vec![9u8; 1000])
        }
        "/slow.mp4" => {
            let frames = stream::unfold((), |()| async {
                tokio::time::sleep(Duration::from_millis(20)).await;
                Some((Ok::<_, Infallible>(Frame::data(Bytes::from(vec![1u8; 1024]))), ()))
            });
            Response::builder()
                .header("content-type", "video/mp4")
                .body(StreamBody::new(Box::pin(frames)).boxed())
                .unwrap()
        }
        "/redirect.mp4" => reply(302, &[("location", "/film.mp4")], ""),
        "/inside.mp4" => reply(302, &[("location", "https://127.0.0.1/film.mp4")], ""),
        _ => reply(404, &[], ""),
    }
}

async fn watch(request: Request<Incoming>, state: Arc<Mutex<Watch>>) -> Reply {
    assert_eq!(
        request.headers()["x-relay-key"].to_str().unwrap(),
        ledger::key(PASSWORD)
    );
    let path = request.uri().path().to_owned();
    let body: Value = serde_json::from_slice(&request.into_body().collect().await.unwrap().to_bytes()).unwrap();
    let parts: Vec<&str> = path.split('/').collect();
    let (source, action) = (parts[3].to_owned(), parts[4]);
    let mut state = state.lock().unwrap();
    let take = |state: &mut Watch, wanted: u64| {
        let granted = wanted.min(state.limit.saturating_sub(state.sent));
        state.sent += granted;
        granted
    };
    if action == "lease" {
        state.leases.push(body.clone());
        state.sent = state.sent.saturating_sub(body["give"].as_u64().unwrap());
        if body["done"].as_bool().unwrap() {
            state.streams -= 1;
        }
        let wanted = body["take"].as_u64().unwrap();
        if wanted > 0 && !state.sources.contains_key(&source) {
            return reply(410, &[("x-cinema-error", "source_expired")], "片源已释放，请重新解析");
        }
        let granted = take(&mut state, wanted);
        return reply(200, &[], json!({"granted": granted}).to_string());
    }
    state.opens.push(body.clone());
    let Some((url, kind, mode)) = state.sources.get(&source).cloned() else {
        return reply(
            410,
            &[
                ("content-type", "text/plain; charset=utf-8"),
                ("x-cinema-error", "source_expired"),
            ],
            "片源已释放，请重新解析",
        );
    };
    if body["busy"].as_bool().unwrap() {
        return reply(429, &[("x-cinema-error", "relay_busy")], "中转并发达到上限");
    }
    if state.sent >= state.limit {
        return reply(429, &[("x-cinema-error", "relay_quota")], "中转24小时流量额度已用完");
    }
    if kind == "split" {
        return reply(200, &[], json!({"manifest": "#EXTM3U\n#synthesized\n"}).to_string());
    }
    let url = match body["u"].as_str() {
        Some(u) => {
            let url = String::from_utf8(URL_SAFE_NO_PAD.decode(u).unwrap()).unwrap();
            if body["s"].as_str() != Some(sign(SECRET, &url).as_str()) {
                return reply(403, &[("x-cinema-error", "http_403")], "片源签名无效");
            }
            url
        }
        None => url,
    };
    state.streams += 1;
    let granted = take(&mut state, body["take"].as_u64().unwrap());
    reply(
        200,
        &[],
        json!({"url": url, "headers": {"Referer": "https://media.example/page"}, "kind": kind,
               "mode": mode, "secret": hex::encode(SECRET), "granted": granted})
        .to_string(),
    )
}

async fn site(limit: u64) -> Site {
    let segment_fetches = Arc::new(AtomicUsize::new(0));
    let fetches = segment_fetches.clone();
    let origin = listen(move |request| origin(request, fetches.clone())).await;
    let state = Arc::new(Mutex::new(Watch {
        limit,
        ..Watch::default()
    }));
    for (id, url, kind) in [
        ("film", "https://media.example/film.mp4", "mp4"),
        ("rejected", "https://media.example/rejected.mp4", "mp4"),
        ("hls", "https://media.example/master.m3u8", "hls"),
        ("redirect", "https://media.example/redirect.mp4", "mp4"),
        ("inside", "https://media.example/inside.mp4", "mp4"),
        ("split", "https://media.example/video.m3u8", "split"),
    ] {
        state
            .lock()
            .unwrap()
            .sources
            .insert(id.into(), (url.into(), kind.into(), "relay".into()));
    }
    // Slow streams from distinct hosts: an origin host gets at most 4 connections.
    for n in 0..6 {
        state.lock().unwrap().sources.insert(
            format!("slow{n}"),
            (format!("https://h{n}.example/slow.mp4"), "mp4".into(), "relay".into()),
        );
    }
    let shared = state.clone();
    let upstream = listen(move |request| watch(request, shared.clone())).await;
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = listener.local_addr().unwrap().to_string();
    let root = std::env::temp_dir();
    let gateway = Gateway::new(Config {
        listen: listener.local_addr().unwrap(),
        upstream,
        web_dir: root.clone(),
        media_dir: root,
        session_key: session::key(PASSWORD),
        relay_key: ledger::key(PASSWORD),
        relay_test_origin: Some(format!("http://{origin}")),
    });
    tokio::spawn(serve(listener, gateway.clone()));
    Site {
        base,
        watch: state,
        segment_fetches,
        gateway,
    }
}

fn cookie() -> String {
    let expiry = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64
        + 3600;
    format!("watch_session={}", session::signed(&session::key(PASSWORD), expiry))
}

struct Answer {
    status: u16,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
    complete: bool,
}

impl Answer {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|(n, _)| n == name).map(|(_, v)| v.as_str())
    }
}

/// A member's request on its own connection, read until the server closes it.
async fn get(base: &str, path: &str, extra: &str) -> Answer {
    get_as(base, &format!("GET {path} HTTP/1.1\r\nCookie: {}{extra}", cookie())).await
}

async fn get_as(base: &str, head: &str) -> Answer {
    let mut stream = TcpStream::connect(base).await.unwrap();
    stream
        .write_all(format!("{head}\r\nHost: cinema.test\r\nConnection: close\r\n\r\n").as_bytes())
        .await
        .unwrap();
    let mut raw = Vec::new();
    let mut buffer = [0u8; 65536];
    loop {
        match tokio::time::timeout(Duration::from_secs(10), stream.read(&mut buffer))
            .await
            .unwrap()
        {
            Ok(0) | Err(_) => break,
            Ok(n) => raw.extend_from_slice(&buffer[..n]),
        }
    }
    parse(&raw)
}

fn parse(raw: &[u8]) -> Answer {
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
    let head = String::from_utf8(raw[..split].to_vec()).unwrap();
    let mut lines = head.split("\r\n");
    let status = lines.next().unwrap()[9..12].parse().unwrap();
    let headers: Vec<_> = lines
        .map(|l| l.split_once(": ").unwrap())
        .map(|(n, v)| (n.to_ascii_lowercase(), v.to_owned()))
        .collect();
    let mut body = raw[split + 4..].to_vec();
    let mut complete = true;
    if headers.iter().any(|(n, v)| n == "transfer-encoding" && v == "chunked") {
        (body, complete) = dechunk(&body);
    } else if let Some((_, length)) = headers.iter().find(|(n, _)| n == "content-length") {
        complete = body.len() == length.parse::<usize>().unwrap();
    }
    Answer {
        status,
        headers,
        body,
        complete,
    }
}

/// The chunked body and whether its last chunk arrived.
fn dechunk(mut raw: &[u8]) -> (Vec<u8>, bool) {
    let mut out = Vec::new();
    loop {
        let Some(line) = raw.windows(2).position(|w| w == b"\r\n") else {
            return (out, false);
        };
        let size = usize::from_str_radix(std::str::from_utf8(&raw[..line]).unwrap(), 16).unwrap();
        if size == 0 {
            return (out, true);
        }
        if raw.len() < line + 4 + size {
            out.extend_from_slice(&raw[line + 2..raw.len().min(line + 2 + size)]);
            return (out, false);
        }
        out.extend_from_slice(&raw[line + 2..line + 2 + size]);
        raw = &raw[line + 4 + size..];
    }
}

/// Wait until the fake watch has seen what `done` looks for (leases go back after a response).
async fn until(site: &Site, done: impl Fn(&Watch) -> bool) {
    for _ in 0..200 {
        if done(&site.watch.lock().unwrap()) {
            return;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    panic!("watch never saw it");
}

#[tokio::test]
async fn members_only() {
    let site = site(1 << 30).await;
    let answer = get_as(&site.base, "GET /api/network/film/play HTTP/1.1").await;
    assert_eq!(
        (answer.status, answer.header("x-cinema-error")),
        (401, Some("login_required"))
    );
    assert!(site.watch.lock().unwrap().opens.is_empty());
}

#[tokio::test]
async fn a_range_is_relayed_with_the_python_headers_and_its_quota_counted_once() {
    let site = site(1 << 30).await;
    let answer = get(&site.base, "/api/network/film/play", "\r\nRange: bytes=0-31").await;
    assert_eq!(answer.status, 206);
    assert_eq!(answer.body, film()[..32]);
    assert_eq!(answer.header("content-range"), Some("bytes 0-31/100000"));
    assert_eq!(answer.header("cache-control"), Some("no-store"));
    assert_eq!(answer.header("content-type"), Some("video/mp4"));
    assert_eq!(answer.header("accept-ranges"), Some("bytes"));
    assert_eq!(answer.header("x-origin-only"), None);
    until(&site, |watch| watch.streams == 0 && !watch.leases.is_empty()).await;
    let watch = site.watch.lock().unwrap();
    assert_eq!(
        watch.opens[0],
        json!({"u": null, "s": null, "busy": false, "take": LEASE})
    );
    assert_eq!(watch.leases, [json!({"take": 0, "give": LEASE - 32, "done": true})]);
    assert_eq!(watch.sent, 32);
}

#[tokio::test]
async fn head_keeps_the_length_without_a_body() {
    let site = site(1 << 30).await;
    let answer = get_as(
        &site.base,
        &format!("HEAD /api/network/film/play HTTP/1.1\r\nCookie: {}", cookie()),
    )
    .await;
    assert_eq!((answer.status, answer.body.len()), (200, 0));
    assert_eq!(answer.header("content-length"), Some("100000"));
}

#[tokio::test]
async fn refusals_and_failures_keep_their_identifiers() {
    let site = site(1 << 30).await;
    let gone = get(&site.base, "/api/network/nope/play", "").await;
    assert_eq!(
        (gone.status, gone.header("x-cinema-error")),
        (410, Some("source_expired"))
    );
    assert_eq!(String::from_utf8(gone.body).unwrap(), "片源已释放，请重新解析");
    let refused = get(&site.base, "/api/network/rejected/play", "\r\nRange: bytes=0-31").await;
    assert_eq!(
        (refused.status, refused.header("x-cinema-error")),
        (502, Some("http_502"))
    );
    assert_eq!(String::from_utf8(refused.body).unwrap(), "原站拒绝请求 HTTP 403");
    let range = get(&site.base, "/api/network/film/play", "\r\nRange: bytes=0-1,4-5").await;
    assert_eq!((range.status, range.header("x-cinema-error")), (400, Some("http_400")));
    let tampered = get(
        &site.base,
        &format!(
            "/api/network/film/play?u={}&s={}",
            URL_SAFE_NO_PAD.encode("https://media.example/other.mp4"),
            "0".repeat(64)
        ),
        "",
    )
    .await;
    assert_eq!(
        (tampered.status, tampered.header("x-cinema-error")),
        (403, Some("http_403"))
    );
    let inside = get(&site.base, "/api/network/inside/play", "").await;
    assert_eq!(
        (inside.status, inside.header("x-cinema-error")),
        (502, Some("network_source_failed"))
    );
    let redirected = get(&site.base, "/api/network/redirect/play", "").await;
    assert_eq!((redirected.status, redirected.body), (200, film()));
    until(&site, |watch| watch.streams == 0).await;
}

#[tokio::test]
async fn playlists_are_rewritten_and_fragments_shared() {
    let site = site(1 << 30).await;
    let answer = get(&site.base, "/api/network/hls/play", "").await;
    assert_eq!(answer.status, 200);
    assert_eq!(
        answer.header("content-type"),
        Some("application/vnd.apple.mpegurl; charset=utf-8")
    );
    let text = String::from_utf8(answer.body).unwrap();
    let link = |url: &str| {
        format!(
            "/api/network/hls/play?u={}&s={}",
            URL_SAFE_NO_PAD.encode(url),
            sign(SECRET, url)
        )
    };
    assert_eq!(
        text,
        format!(
            "#EXTM3U\n#EXT-X-MAP:URI=\"{}\"\n#EXTINF:2,\n{}\n#EXT-X-ENDLIST\n",
            link("https://media.example/init.mp4"),
            link("https://media.example/seg1.ts")
        )
    );
    let segment = link("https://media.example/seg1.ts");
    let (a, b) = tokio::join!(get(&site.base, &segment, ""), get(&site.base, &segment, ""));
    assert_eq!((a.status, a.body.len(), b.body.len()), (200, 1000, 1000));
    assert_eq!(a.header("content-length"), Some("1000"));
    assert_eq!(a.header("cache-control"), Some("no-store"));
    assert_eq!(site.segment_fetches.load(Ordering::SeqCst), 1);
    let again = get(&site.base, &segment, "").await;
    assert_eq!(again.body, vec![9u8; 1000]);
    assert_eq!(site.segment_fetches.load(Ordering::SeqCst), 1);
    let stats = site.gateway.relay().fragments().stats();
    assert_eq!((stats.loads, stats.entries, stats.bytes), (1, 1, 1000));
    until(&site, |watch| watch.streams == 0).await;
    assert_eq!(site.watch.lock().unwrap().sent, 3000);
}

#[tokio::test]
async fn watch_s_master_playlist_is_the_whole_answer() {
    let site = site(1 << 30).await;
    let answer = get(&site.base, "/api/network/split/play", "").await;
    assert_eq!(
        (answer.status, answer.body.as_slice()),
        (200, &b"#EXTM3U\n#synthesized\n"[..])
    );
    assert_eq!(answer.header("cache-control"), Some("no-store"));
}

#[tokio::test]
async fn a_stream_ends_when_the_quota_runs_out() {
    let site = site(40_000).await;
    let answer = get(&site.base, "/api/network/film/play", "").await;
    assert_eq!(answer.status, 200);
    assert!(!answer.complete);
    assert!(answer.body.len() <= 40_000, "{}", answer.body.len());
    until(&site, |watch| watch.streams == 0).await;
    // What was not relayed went back: watch counted exactly the bytes sent.
    assert_eq!(site.watch.lock().unwrap().sent, answer.body.len() as u64);
    site.watch.lock().unwrap().sent = 40_000;
    let refused = get(&site.base, "/api/network/film/play", "\r\nRange: bytes=0-31").await;
    assert_eq!(
        (refused.status, refused.header("x-cinema-error")),
        (429, Some("relay_quota"))
    );
}

#[tokio::test]
async fn a_seventh_stream_is_refused_while_six_play() {
    let site = site(1 << 30).await;
    let mut open = Vec::new();
    for n in 0..6 {
        let mut stream = TcpStream::connect(&site.base).await.unwrap();
        stream
            .write_all(
                format!(
                    "GET /api/network/slow{n}/play HTTP/1.1\r\nCookie: {}\r\nHost: cinema.test\r\n\r\n",
                    cookie()
                )
                .as_bytes(),
            )
            .await
            .unwrap();
        let mut first = [0u8; 12];
        stream.read_exact(&mut first).await.unwrap();
        assert_eq!(&first, b"HTTP/1.1 200");
        open.push(stream);
    }
    let busy = get(&site.base, "/api/network/film/play", "").await;
    assert_eq!((busy.status, busy.header("x-cinema-error")), (429, Some("relay_busy")));
    assert_eq!(site.watch.lock().unwrap().opens[6]["busy"], json!(true));
    drop(open);
    until(&site, |watch| watch.streams == 0).await;
    let free = get(&site.base, "/api/network/film/play", "\r\nRange: bytes=0-31").await;
    assert_eq!(free.status, 206);
}
