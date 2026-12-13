//! Together Cinema's entry service: in front of the Python `watch` app, it serves the static pages
//! and assets, the films of `/media` and the network relay itself, and passes every other request
//! through (Spec #81).
pub mod files;
pub mod proxy;
pub mod relay;
pub mod routes;
pub mod session;

use std::convert::Infallible;
use std::net::SocketAddr;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use bytes::Bytes;
use http_body_util::combinators::BoxBody;
use http_body_util::{BodyExt, Empty, Full};
use hyper::body::Incoming;
use hyper::header::{CACHE_CONTROL, CONTENT_TYPE, HeaderName, HeaderValue};
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper::{Request, Response, StatusCode};
use hyper_util::rt::{TokioIo, TokioTimer};
use tokio::net::TcpListener;

use routes::Route;

pub type BoxError = Box<dyn std::error::Error + Send + Sync>;
pub type Body = BoxBody<Bytes, BoxError>;

const NOSNIFF: HeaderName = HeaderName::from_static("x-content-type-options");
pub(crate) const CINEMA_ERROR: HeaderName = HeaderName::from_static("x-cinema-error");
/// Containers a published film may have (`cinema/library.py` `EXTENSIONS`).
const FILM_EXTENSIONS: &[&str] = &["mp4", "m4v", "webm"];

pub fn empty() -> Body {
    Empty::new().map_err(|never| match never {}).boxed()
}

pub fn full(text: impl Into<Bytes>) -> Body {
    Full::new(text.into()).map_err(|never| match never {}).boxed()
}

pub struct Config {
    pub listen: SocketAddr,
    /// `host:port` of the Python app.
    pub upstream: String,
    pub web_dir: PathBuf,
    pub media_dir: PathBuf,
    pub session_key: session::Key,
    /// watch's key for the relay's internal endpoints (`relay::ledger::key`).
    pub relay_key: String,
    /// Tests only: the plain-HTTP origin every relay request goes to (`relay::upstream`).
    pub relay_test_origin: Option<String>,
}

impl Config {
    /// `WATCH_PASSWORD` (required, as for watch), `GATEWAY_LISTEN` (`0.0.0.0:8080`),
    /// `GATEWAY_UPSTREAM` (`watch:8080`), `WEB_DIR` (`/app/web`), `DATA_DIR` (`/data`);
    /// `GATEWAY_RELAY_TEST_ORIGIN` only in tests.
    pub fn from_env() -> Result<Config, String> {
        let var = |name: &str, default: &str| std::env::var(name).unwrap_or_else(|_| default.to_owned());
        let password = std::env::var("WATCH_PASSWORD").map_err(|_| "WATCH_PASSWORD is required".to_owned())?;
        if password.chars().count() < 12 {
            return Err("WATCH_PASSWORD must have at least 12 characters".into());
        }
        let listen = var("GATEWAY_LISTEN", "0.0.0.0:8080");
        Ok(Config {
            listen: listen
                .parse()
                .map_err(|_| format!("GATEWAY_LISTEN is not host:port: {listen}"))?,
            upstream: var("GATEWAY_UPSTREAM", "watch:8080"),
            web_dir: var("WEB_DIR", "/app/web").into(),
            media_dir: Path::new(&var("DATA_DIR", "/data")).join("media"),
            session_key: session::key(&password),
            relay_key: relay::ledger::key(&password),
            relay_test_origin: std::env::var("GATEWAY_RELAY_TEST_ORIGIN").ok(),
        })
    }
}

pub struct Gateway {
    config: Config,
    proxy: proxy::Proxy,
    relay: relay::Relay,
}

impl Gateway {
    pub fn new(config: Config) -> Arc<Gateway> {
        let proxy = proxy::Proxy::new(config.upstream.clone());
        let relay = relay::Relay::new(
            config.upstream.clone(),
            config.relay_key.clone(),
            config.relay_test_origin.clone(),
        );
        Arc::new(Gateway { config, proxy, relay })
    }

    pub fn relay(&self) -> &relay::Relay {
        &self.relay
    }

    fn member(&self, request: &Request<Incoming>) -> bool {
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64();
        session::valid(request.headers(), &self.config.session_key, now)
    }

    pub async fn handle(&self, request: Request<Incoming>) -> Response<Body> {
        match routes::classify(request.method(), request.uri().path()) {
            Route::File { path, cache, nosniff } => {
                let path = self.config.web_dir.join(path);
                // A file the gateway cannot read is Python's to answer, as is any name outside the allowlists.
                let Some(file) = open_file(&path).await else {
                    return self.proxy.forward(request).await;
                };
                let mut extra = vec![(CACHE_CONTROL, cache)];
                if nosniff {
                    extra.push((NOSNIFF, "nosniff"));
                }
                files::serve(request.method(), request.headers(), file, &path, &extra).await
            }
            Route::Media(name) => {
                if !self.member(&request) {
                    return refusal(StatusCode::UNAUTHORIZED, "请先登录", "login_required");
                }
                let Some(path) = film(&self.config.media_dir, &name).await else {
                    return refusal(StatusCode::NOT_FOUND, "404: Not Found", "http_404");
                };
                let Some(file) = open_file(&path).await else {
                    return refusal(StatusCode::NOT_FOUND, "404: Not Found", "http_404");
                };
                let extra = vec![(CACHE_CONTROL, "private, no-store"), (NOSNIFF, "nosniff")];
                files::serve(request.method(), request.headers(), file, &path, &extra).await
            }
            Route::Relay(source) => {
                if !self.member(&request) {
                    return refusal(StatusCode::UNAUTHORIZED, "请先登录", "login_required");
                }
                self.relay.play(request, &source).await
            }
            Route::Proxy => self.proxy.forward(request).await,
        }
    }
}

/// A regular file opened for reading, `None` when missing, unreadable or not a file.
async fn open_file(path: &Path) -> Option<tokio::fs::File> {
    let file = tokio::fs::File::open(path).await.ok()?;
    file.metadata().await.ok()?.is_file().then_some(file)
}

/// A published film by name, as `Library.files()`: a visible regular file (not a symlink) with a
/// film extension, directly in the media folder.
pub async fn film(media_dir: &Path, name: &str) -> Option<PathBuf> {
    let extension = Path::new(name).extension()?.to_str()?.to_ascii_lowercase();
    if name.starts_with('.') || !FILM_EXTENSIONS.contains(&extension.as_str()) {
        return None;
    }
    let path = media_dir.join(name);
    tokio::fs::symlink_metadata(&path).await.ok()?.is_file().then_some(path)
}

/// Python's refusal: its plain-text reason and the `X-Cinema-Error` identifier.
fn refusal(code: StatusCode, text: &'static str, identifier: &'static str) -> Response<Body> {
    let mut response = Response::new(full(text));
    *response.status_mut() = code;
    let headers = response.headers_mut();
    headers.insert(CONTENT_TYPE, HeaderValue::from_static("text/plain; charset=utf-8"));
    headers.insert(CINEMA_ERROR, HeaderValue::from_static(identifier));
    response
}

/// Accept connections until the listener fails; each connection may upgrade (WebSocket).
pub async fn serve(listener: TcpListener, gateway: Arc<Gateway>) -> std::io::Result<()> {
    loop {
        let (stream, _) = listener.accept().await?;
        let _ = stream.set_nodelay(true);
        let gateway = gateway.clone();
        tokio::spawn(async move {
            let service = service_fn(move |request| {
                let gateway = gateway.clone();
                async move { Ok::<_, Infallible>(gateway.handle(request).await) }
            });
            let connection = http1::Builder::new()
                .timer(TokioTimer::new())
                .serve_connection(TokioIo::new(stream), service)
                .with_upgrades();
            if let Err(error) = connection.await
                && !error.is_incomplete_message()
            {
                eprintln!("gateway: connection: {error}");
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn films_are_visible_regular_files_with_a_film_extension() {
        let dir = std::env::temp_dir().join(format!("gateway-film-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        for name in ["a.mp4", "b.WEBM", "c.m4v", ".hidden.mp4", "notes.txt"] {
            std::fs::write(dir.join(name), b"x").unwrap();
        }
        std::fs::create_dir_all(dir.join("folder.mp4")).unwrap();
        #[cfg(unix)]
        let _ = std::os::unix::fs::symlink(dir.join("a.mp4"), dir.join("link.mp4"));
        for name in ["a.mp4", "b.WEBM", "c.m4v"] {
            assert_eq!(film(&dir, name).await, Some(dir.join(name)), "{name}");
        }
        for name in [
            ".hidden.mp4",
            "notes.txt",
            "link.mp4",
            "folder.mp4",
            "missing.mp4",
            "..",
            "mp4",
        ] {
            assert_eq!(film(&dir, name).await, None, "{name}");
        }
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
