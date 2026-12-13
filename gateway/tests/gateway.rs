//! The gateway end to end: a real listener in front of a fake Python app.
use std::convert::Infallible;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use bytes::Bytes;
use http_body_util::{BodyExt, Full};
use hyper::body::Incoming;
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper::{Request, Response, StatusCode};
use hyper_util::rt::TokioIo;
use sha2::{Digest, Sha256};
use together_cinema_gateway::{Config, Gateway, serve, session};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::mpsc;

const PASSWORD: &str = "gateway-test-secret";

/// What the fake app saw: `METHOD path?query host cookie body-bytes body-sha256`.
type Seen = Arc<Mutex<Vec<String>>>;

struct Site {
    base: String,
    seen: Seen,
    first_bytes: mpsc::UnboundedReceiver<()>,
    root: PathBuf,
}

impl Drop for Site {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

async fn upstream(seen: Seen, first_bytes: mpsc::UnboundedSender<()>) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        loop {
            let (stream, _) = listener.accept().await.unwrap();
            let (seen, first_bytes) = (seen.clone(), first_bytes.clone());
            tokio::spawn(async move {
                let service = service_fn(move |request| app(request, seen.clone(), first_bytes.clone()));
                let _ = http1::Builder::new()
                    .serve_connection(TokioIo::new(stream), service)
                    .with_upgrades()
                    .await;
            });
        }
    });
    address
}

async fn app(
    mut request: Request<Incoming>,
    seen: Seen,
    first_bytes: mpsc::UnboundedSender<()>,
) -> Result<Response<Full<Bytes>>, Infallible> {
    let header = |name: &str| {
        request
            .headers()
            .get(name)
            .map_or("-", |v| v.to_str().unwrap())
            .to_owned()
    };
    let line = format!(
        "{} {} {} {}",
        request.method(),
        request.uri(),
        header("host"),
        header("cookie")
    );
    if request.uri().path() == "/ws" {
        let upgrade = hyper::upgrade::on(&mut request);
        tokio::spawn(async move {
            let mut io = TokioIo::new(upgrade.await.unwrap());
            let mut buffer = [0u8; 64];
            let n = io.read(&mut buffer).await.unwrap();
            io.write_all(&[b"echo:", &buffer[..n]].concat()).await.unwrap();
        });
        seen.lock().unwrap().push(line);
        return Ok(Response::builder()
            .status(StatusCode::SWITCHING_PROTOCOLS)
            .header("connection", "upgrade")
            .header("upgrade", "websocket")
            .body(Full::default())
            .unwrap());
    }
    let mut body = request.into_body();
    let (mut length, mut digest) = (0, Sha256::new());
    while let Some(frame) = body.frame().await {
        if let Ok(data) = frame.unwrap().into_data() {
            if length == 0 {
                let _ = first_bytes.send(());
            }
            length += data.len();
            digest.update(&data);
        }
    }
    seen.lock()
        .unwrap()
        .push(format!("{line} {length} {}", hex::encode(digest.finalize())));
    Ok(Response::builder()
        .status(StatusCode::IM_A_TEAPOT)
        .header("set-cookie", "a=1")
        .header("set-cookie", "b=2")
        .header("x-from", "python")
        .body(Full::new(Bytes::from_static(b"from python")))
        .unwrap())
}

async fn site() -> Site {
    let root = std::env::temp_dir().join(format!("gateway-site-{}-{}", std::process::id(), rand_suffix()));
    let (web, data) = (root.join("web"), root.join("data"));
    std::fs::create_dir_all(web.join("assets")).unwrap();
    std::fs::create_dir_all(data.join("media")).unwrap();
    std::fs::write(web.join("index.html"), "<!doctype html>home").unwrap();
    std::fs::write(web.join("assets/site-nav.js"), "console.log('nav')").unwrap();
    std::fs::write(data.join("media/film.mp4"), film()).unwrap();
    std::fs::write(data.join("media/.hidden.mp4"), film()).unwrap();
    let seen = Seen::default();
    let (tx, first_bytes) = mpsc::unbounded_channel();
    let upstream = upstream(seen.clone(), tx).await;
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = listener.local_addr().unwrap().to_string();
    let config = Config {
        listen: listener.local_addr().unwrap(),
        upstream,
        web_dir: web,
        media_dir: data.join("media"),
        session_key: session::key(PASSWORD),
        relay_key: together_cinema_gateway::relay::ledger::key(PASSWORD),
        relay_test_origin: None,
    };
    tokio::spawn(serve(listener, Gateway::new(config)));
    Site {
        base,
        seen,
        first_bytes,
        root,
    }
}

/// A distinct directory per site: tests run in parallel and clocks can repeat.
fn rand_suffix() -> usize {
    static NEXT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    NEXT.fetch_add(1, std::sync::atomic::Ordering::Relaxed)
}

fn film() -> Vec<u8> {
    (0..10_000u32).map(|i| (i % 251) as u8).collect()
}

fn cookie() -> String {
    let expiry = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64
        + 3600;
    format!("watch_session={}", session::signed(&session::key(PASSWORD), expiry))
}

struct Reply {
    status: u16,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl Reply {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|(n, _)| n == name).map(|(_, v)| v.as_str())
    }
}

/// One HTTP/1.1 request on its own connection; the reply is read to the end.
async fn send(base: &str, head: &str, body: &[u8]) -> Reply {
    let mut stream = TcpStream::connect(base).await.unwrap();
    stream
        .write_all(format!("{head}\r\nHost: cinema.test\r\nConnection: close\r\n\r\n").as_bytes())
        .await
        .unwrap();
    stream.write_all(body).await.unwrap();
    let mut raw = Vec::new();
    tokio::time::timeout(Duration::from_secs(10), stream.read_to_end(&mut raw))
        .await
        .unwrap()
        .unwrap();
    parse(&raw)
}

fn parse(raw: &[u8]) -> Reply {
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
    let head = String::from_utf8(raw[..split].to_vec()).unwrap();
    let mut lines = head.split("\r\n");
    let status = lines.next().unwrap()[9..12].parse().unwrap();
    let headers: Vec<_> = lines
        .map(|l| l.split_once(": ").unwrap())
        .map(|(n, v)| (n.to_ascii_lowercase(), v.to_owned()))
        .collect();
    let mut body = raw[split + 4..].to_vec();
    if headers.iter().any(|(n, v)| n == "transfer-encoding" && v == "chunked") {
        body = dechunk(&body);
    }
    Reply { status, headers, body }
}

fn dechunk(mut raw: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    loop {
        let line = raw.windows(2).position(|w| w == b"\r\n").unwrap();
        let size = usize::from_str_radix(std::str::from_utf8(&raw[..line]).unwrap(), 16).unwrap();
        if size == 0 {
            return out;
        }
        out.extend_from_slice(&raw[line + 2..line + 2 + size]);
        raw = &raw[line + 4 + size..];
    }
}

#[tokio::test]
async fn static_files_are_served_by_the_gateway_with_python_headers() {
    let site = site().await;
    let reply = send(&site.base, "GET /assets/site-nav.js HTTP/1.1", b"").await;
    assert_eq!(reply.status, 200);
    assert_eq!(reply.body, b"console.log('nav')");
    assert_eq!(
        reply.header("cache-control"),
        Some("public, max-age=31536000, immutable")
    );
    assert_eq!(reply.header("content-type"), Some("text/javascript"));
    assert_eq!(reply.header("accept-ranges"), Some("bytes"));
    let etag = reply.header("etag").unwrap().to_owned();
    assert!(etag.starts_with('"') && etag.contains('-'));
    let again = send(
        &site.base,
        &format!("GET /assets/site-nav.js HTTP/1.1\r\nIf-None-Match: {etag}"),
        b"",
    )
    .await;
    assert_eq!((again.status, again.body.as_slice()), (304, &b""[..]));
    assert_eq!(again.header("etag"), Some(etag.as_str()));
    let home = send(&site.base, "GET /?room=01 HTTP/1.1", b"").await;
    assert_eq!((home.status, home.header("cache-control")), (200, Some("no-store")));
    assert_eq!(home.header("content-type"), Some("text/html"));
    let head = send(&site.base, "HEAD / HTTP/1.1", b"").await;
    assert_eq!(
        (head.status, head.header("content-length"), head.body.len()),
        (200, Some("19"), 0)
    );
    assert!(site.seen.lock().unwrap().is_empty(), "Python was not asked");
}

#[tokio::test]
async fn missing_or_unknown_static_names_and_other_methods_go_to_python() {
    let site = site().await;
    for head in [
        "GET /admin HTTP/1.1",
        "GET /assets/new-thing.js HTTP/1.1",
        "POST / HTTP/1.1\r\nContent-Length: 0",
    ] {
        let reply = send(&site.base, head, b"").await;
        assert_eq!(
            (reply.status, reply.body.as_slice()),
            (418, &b"from python"[..]),
            "{head}"
        );
    }
    let seen = site.seen.lock().unwrap();
    assert_eq!(seen.len(), 3);
    assert!(seen[0].starts_with("GET /admin cinema.test"));
    assert!(seen[2].starts_with("POST / cinema.test"));
}

#[tokio::test]
async fn api_requests_pass_through_verbatim() {
    let site = site().await;
    let reply = send(
        &site.base,
        "GET /api/library?x=1&y=%20 HTTP/1.1\r\nCookie: watch_session=abc; admin_session=def",
        b"",
    )
    .await;
    assert_eq!(reply.status, 418);
    assert_eq!(reply.body, b"from python");
    let cookies: Vec<_> = reply
        .headers
        .iter()
        .filter(|(n, _)| n == "set-cookie")
        .map(|(_, v)| v.as_str())
        .collect();
    assert_eq!(cookies, ["a=1", "b=2"]);
    assert_eq!(reply.header("x-from"), Some("python"));
    let seen = site.seen.lock().unwrap();
    assert!(
        seen[0].starts_with("GET /api/library?x=1&y=%20 cinema.test watch_session=abc; admin_session=def 0 "),
        "{}",
        seen[0]
    );
}

#[tokio::test]
async fn media_needs_a_watch_session_and_honours_ranges() {
    let site = site().await;
    for head in [
        "GET /media/film.mp4 HTTP/1.1",
        "GET /media/film.mp4 HTTP/1.1\r\nCookie: watch_session=1.forged",
    ] {
        let reply = send(&site.base, head, b"").await;
        assert_eq!(reply.status, 401);
        assert_eq!(reply.header("x-cinema-error"), Some("login_required"));
        assert_eq!(reply.header("content-type"), Some("text/plain; charset=utf-8"));
        assert_eq!(String::from_utf8(reply.body).unwrap(), "请先登录");
    }
    let cookie = cookie();
    let whole = send(
        &site.base,
        &format!("GET /media/film.mp4 HTTP/1.1\r\nCookie: {cookie}"),
        b"",
    )
    .await;
    assert_eq!((whole.status, whole.body.clone()), (200, film()));
    assert_eq!(whole.header("cache-control"), Some("private, no-store"));
    assert_eq!(whole.header("x-content-type-options"), Some("nosniff"));
    assert_eq!(whole.header("content-type"), Some("video/mp4"));
    let part = send(
        &site.base,
        &format!("GET /media/film.mp4 HTTP/1.1\r\nCookie: {cookie}\r\nRange: bytes=100-131"),
        b"",
    )
    .await;
    assert_eq!(part.status, 206);
    assert_eq!(part.header("content-range"), Some("bytes 100-131/10000"));
    assert_eq!(part.body, film()[100..132]);
    let tail = send(
        &site.base,
        &format!("GET /media/film.mp4 HTTP/1.1\r\nCookie: {cookie}\r\nRange: bytes=-16"),
        b"",
    )
    .await;
    assert_eq!((tail.status, tail.body.as_slice()), (206, &film()[9984..]));
    let beyond = send(
        &site.base,
        &format!("GET /media/film.mp4 HTTP/1.1\r\nCookie: {cookie}\r\nRange: bytes=10000-"),
        b"",
    )
    .await;
    assert_eq!(
        (beyond.status, beyond.header("content-range")),
        (416, Some("bytes */10000"))
    );
    let head = send(
        &site.base,
        &format!("HEAD /media/film.mp4 HTTP/1.1\r\nCookie: {cookie}"),
        b"",
    )
    .await;
    assert_eq!(
        (head.status, head.header("content-length"), head.body.len()),
        (200, Some("10000"), 0)
    );
    for name in [".hidden.mp4", "missing.mp4"] {
        let reply = send(
            &site.base,
            &format!("GET /media/{name} HTTP/1.1\r\nCookie: {cookie}"),
            b"",
        )
        .await;
        assert_eq!(
            (reply.status, reply.header("x-cinema-error")),
            (404, Some("http_404")),
            "{name}"
        );
        assert_eq!(reply.body, b"404: Not Found");
    }
    assert!(site.seen.lock().unwrap().is_empty(), "Python was not asked");
}

#[tokio::test]
async fn uploads_stream_to_python_before_the_body_ends() {
    let mut site = site().await;
    let chunk = vec![7u8; 1024 * 1024];
    let total = 8 * chunk.len();
    let mut stream = TcpStream::connect(&site.base).await.unwrap();
    let head = format!(
        "PUT /api/uploads/x/0 HTTP/1.1\r\nHost: cinema.test\r\nContent-Length: {total}\r\nConnection: close\r\n\r\n"
    );
    stream.write_all(head.as_bytes()).await.unwrap();
    stream.write_all(&chunk).await.unwrap();
    // Python sees the first bytes while seven mebibytes are still unsent.
    tokio::time::timeout(Duration::from_secs(5), site.first_bytes.recv())
        .await
        .expect("streamed")
        .unwrap();
    for _ in 1..8 {
        stream.write_all(&chunk).await.unwrap();
    }
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).await.unwrap();
    assert_eq!(parse(&raw).status, 418);
    let expected = hex::encode(Sha256::digest(chunk.repeat(8)));
    assert!(site.seen.lock().unwrap()[0].ends_with(&format!(" {total} {expected}")));
}

#[tokio::test]
async fn websocket_upgrades_are_tunnelled() {
    let site = site().await;
    let mut stream = TcpStream::connect(&site.base).await.unwrap();
    let head = "GET /ws?room=01 HTTP/1.1\r\nHost: cinema.test\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\
                Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nCookie: watch_session=s\r\n\r\n";
    stream.write_all(head.as_bytes()).await.unwrap();
    let mut buffer = vec![0u8; 1024];
    let n = stream.read(&mut buffer).await.unwrap();
    let reply = String::from_utf8_lossy(&buffer[..n]).to_string();
    assert!(reply.starts_with("HTTP/1.1 101"), "{reply}");
    assert!(reply.to_ascii_lowercase().contains("upgrade: websocket"));
    stream.write_all(b"hello").await.unwrap();
    let mut echo = [0u8; 10];
    tokio::time::timeout(Duration::from_secs(5), stream.read_exact(&mut echo))
        .await
        .unwrap()
        .unwrap();
    assert_eq!(&echo, b"echo:hello");
    assert_eq!(
        site.seen.lock().unwrap()[0],
        "GET /ws?room=01 cinema.test watch_session=s"
    );
}

#[tokio::test]
async fn an_unreachable_python_app_is_a_bad_gateway() {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = listener.local_addr().unwrap().to_string();
    let config = Config {
        listen: listener.local_addr().unwrap(),
        upstream: "127.0.0.1:9".into(),
        web_dir: std::env::temp_dir().join("gateway-no-web"),
        media_dir: std::env::temp_dir().join("gateway-no-media"),
        session_key: session::key(PASSWORD),
        relay_key: together_cinema_gateway::relay::ledger::key(PASSWORD),
        relay_test_origin: None,
    };
    tokio::spawn(serve(listener, Gateway::new(config)));
    let reply = send(&base, "GET /healthz HTTP/1.1", b"").await;
    assert_eq!(reply.status, 502);
}
