//! The network relay, `GET|HEAD /api/network/{source}/play`, with the semantics of
//! `ExternalMedia.play` (#90): watch admits each request and leases its quota (`ledger`); the
//! gateway fetches the origin (`upstream`), rewrites HLS playlists (`hls`), shares small fragments
//! (`fragments`) and streams at most six responses at a time in 32 KiB pieces with backpressure.
pub mod address;
pub mod fragments;
pub mod hls;
pub mod ledger;
pub mod upstream;

use std::pin::Pin;
use std::sync::Arc;
use std::task::{Context, Poll};

use bytes::Bytes;
use futures_util::stream;
use http_body_util::BodyExt;
use hyper::body::{Frame, Incoming};
use hyper::header::{
    ACCEPT_RANGES, CACHE_CONTROL, CONTENT_ENCODING, CONTENT_LENGTH, CONTENT_RANGE, CONTENT_TYPE, HeaderName,
    HeaderValue, RANGE,
};
use hyper::{Method, Request, Response, StatusCode};
use sha2::{Digest, Sha256};
use tokio::sync::{OwnedSemaphorePermit, Semaphore, mpsc};

use crate::{Body, BoxError, CINEMA_ERROR, empty, full};
use fragments::{FragmentData, Fragments};
use ledger::{Admission, Ledger};
use upstream::{Fetched, Upstream};

pub const CHUNK_SIZE: usize = 32 * 1024;
pub const MAX_STREAMS: usize = 6;
/// Quota leased from watch at a time; a released source's stream ends at its next lease.
pub const LEASE: u64 = 1024 * 1024;
const PASSED: [HeaderName; 4] = [CONTENT_TYPE, CONTENT_LENGTH, CONTENT_RANGE, ACCEPT_RANGES];

pub struct Relay {
    ledger: Arc<Ledger>,
    upstream: Arc<Upstream>,
    fragments: Fragments,
    streams: Arc<Semaphore>,
}

impl Relay {
    /// `watch` is `host:port` of the Python app, `key` its relay key (`ledger::key`).
    pub fn new(watch: String, key: String, test_origin: Option<String>) -> Relay {
        Relay {
            ledger: Arc::new(Ledger::new(watch, key)),
            upstream: Arc::new(Upstream::new(test_origin)),
            fragments: Fragments::default(),
            streams: Arc::new(Semaphore::new(MAX_STREAMS)),
        }
    }

    pub fn fragments(&self) -> &Fragments {
        &self.fragments
    }

    /// A member's relay request for `source`, its path segment as sent.
    pub async fn play(&self, request: Request<Incoming>, source: &str) -> Response<Body> {
        let (u, s) = link(request.uri().query());
        let slot = self.streams.clone().try_acquire_owned().ok();
        let admission = self
            .ledger
            .open(source, u.as_deref(), s.as_deref(), slot.is_none(), LEASE)
            .await;
        let grant = match admission {
            Ok(Admission::Stream(grant)) => grant,
            Ok(Admission::Playlist(text)) => return playlist(text),
            Err(refusal) => {
                if refusal.status() == StatusCode::GONE {
                    self.fragments.release(source);
                }
                return refusal;
            }
        };
        let meter = Meter {
            ledger: self.ledger.clone(),
            source: source.to_owned(),
            left: grant.granted,
        };
        let slot = slot.expect("watch admits a stream only while a slot is free");
        let method = request.method().clone();
        let range = match request.headers().get(RANGE).map(|value| value.to_str()) {
            None => None,
            Some(Ok(range)) if single_range(range) => Some(range.to_owned()),
            Some(_) => return failure(StatusCode::BAD_REQUEST, "仅支持单段字节范围".into(), "http_400"),
        };
        let mut headers = grant.headers.clone();
        if let Some(range) = &range {
            headers.push(("Range".into(), range.clone()));
        }
        let signed = u.as_deref().is_some_and(|u| !u.is_empty());
        if grant.relay && grant.hls && signed && method == Method::GET && !playlist_path(&grant.url) {
            let key = (source.to_owned(), Sha256::digest(grant.url.as_bytes()).into(), range);
            let (upstream, url, asked) = (self.upstream.clone(), grant.url.clone(), headers.clone());
            match self
                .fragments
                .obtain(key, async move { fragment(&upstream, &url, &asked).await })
                .await
            {
                Err(message) => return source_failed(&message),
                Ok(Some(data)) => return cached(data, meter, slot),
                Ok(None) => {}
            }
        }
        let mut fetched = match self.upstream.request(&grant.url, &method, &headers).await {
            Ok(fetched) => fetched,
            Err(message) => return source_failed(&message),
        };
        if !matches!(fetched.status, StatusCode::OK | StatusCode::PARTIAL_CONTENT) {
            return failure(
                StatusCode::BAD_GATEWAY,
                format!("原站拒绝请求 HTTP {}", fetched.status.as_u16()),
                "http_502",
            );
        }
        let content = fetched.header(CONTENT_TYPE).unwrap_or("application/octet-stream");
        if content.contains("mpegurl") || playlist_path(fetched.url.as_str()) {
            let links = hls::Links {
                source,
                relay: grant.relay,
                secret: &grant.secret,
            };
            let rewritten = match fetched.limited(hls::MAX_MANIFEST).await {
                Ok(body) => hls::rewrite(&body, &fetched.url, &links),
                Err(message) => Err(message),
            };
            return match rewritten {
                Ok(text) => playlist(text),
                Err(message) => source_failed(&message),
            };
        }
        let mut response = Response::new(empty());
        *response.status_mut() = fetched.status;
        for name in PASSED {
            if let Some(value) = fetched.headers.get(&name) {
                response.headers_mut().insert(name, value.clone());
            }
        }
        finish(&mut response);
        if method != Method::HEAD {
            *response.body_mut() = streamed(fetched, meter, slot);
        }
        response
    }
}

/// The quota a stream holds, leased from watch as it goes; what is left goes back when it ends.
struct Meter {
    ledger: Arc<Ledger>,
    source: String,
    left: u64,
}

impl Meter {
    /// Whether `size` more bytes may be relayed (the Python relay's per-chunk quota check).
    async fn spend(&mut self, size: u64) -> bool {
        if self.left < size {
            self.left += self
                .ledger
                .lease(&self.source, LEASE.max(size), 0, false)
                .await
                .unwrap_or(0);
        }
        let allowed = self.left >= size;
        if allowed {
            self.left -= size;
        }
        allowed
    }
}

impl Drop for Meter {
    fn drop(&mut self) {
        let (ledger, source, left) = (self.ledger.clone(), std::mem::take(&mut self.source), self.left);
        // A runtime shutting down has no stream left to account for.
        if let Ok(runtime) = tokio::runtime::Handle::try_current() {
            runtime.spawn(async move { ledger.lease(&source, 0, left, true).await });
        }
    }
}

/// A body of `pieces` metered against the quota, produced by its own task one piece ahead of
/// the client; it ends the connection when the quota runs out, and stops when the client leaves.
fn metered<S>(mut pieces: S, mut meter: Meter, slot: OwnedSemaphorePermit) -> Body
where
    S: futures_util::Stream<Item = Result<Bytes, String>> + Send + Unpin + 'static,
{
    use futures_util::StreamExt;
    let (sender, receiver) = mpsc::channel(1);
    tokio::spawn(async move {
        let _slot = slot;
        while let Some(piece) = pieces.next().await {
            let frame = match piece {
                Ok(piece) if meter.spend(piece.len() as u64).await => Ok(Frame::data(piece)),
                Ok(_) => Err(BoxError::from("中转流量额度已达上限")),
                Err(message) => Err(BoxError::from(message)),
            };
            let last = frame.is_err();
            if sender.send(frame).await.is_err() || last {
                break;
            }
        }
    });
    Channel(receiver).boxed()
}

struct Channel(mpsc::Receiver<Result<Frame<Bytes>, BoxError>>);

impl hyper::body::Body for Channel {
    type Data = Bytes;
    type Error = BoxError;

    fn poll_frame(mut self: Pin<&mut Self>, context: &mut Context<'_>) -> Poll<Option<Result<Frame<Bytes>, BoxError>>> {
        self.0.poll_recv(context)
    }
}

fn streamed(fetched: Fetched, meter: Meter, slot: OwnedSemaphorePermit) -> Body {
    let pieces = stream::unfold(Some(fetched), |fetched| async move {
        let mut fetched = fetched?;
        match fetched.chunk().await {
            Ok(Some(piece)) => Some((Ok(piece), Some(fetched))),
            Ok(None) => None,
            Err(message) => Some((Err(message), None)),
        }
    });
    metered(Box::pin(pieces), meter, slot)
}

fn cached(data: Arc<FragmentData>, meter: Meter, slot: OwnedSemaphorePermit) -> Response<Body> {
    let mut response = Response::new(empty());
    *response.status_mut() = data.status;
    for (name, value) in &data.headers {
        response.headers_mut().insert(name.clone(), value.clone());
    }
    let pieces: Vec<Result<Bytes, String>> = (0..data.body.len())
        .step_by(CHUNK_SIZE)
        .map(|at| Ok(data.body.slice(at..data.body.len().min(at + CHUNK_SIZE))))
        .collect();
    *response.body_mut() = metered(stream::iter(pieces), meter, slot);
    response
}

/// A small fragment for the shared cache (`ExternalMedia.load_fragment`): `None` when it is a
/// playlist, encoded, too large or empty.
async fn fragment(
    upstream: &Upstream,
    url: &str,
    headers: &[(String, String)],
) -> Result<Option<FragmentData>, String> {
    let mut fetched = upstream.request(url, &Method::GET, headers).await?;
    if !matches!(fetched.status, StatusCode::OK | StatusCode::PARTIAL_CONTENT) {
        return Err(format!("原站拒绝请求 HTTP {}", fetched.status.as_u16()));
    }
    let size = fetched.content_length();
    let limit = fragments::FRAGMENT_LIMIT as u64;
    if fetched.header(CONTENT_TYPE).unwrap_or("").contains("mpegurl")
        || playlist_path(fetched.url.as_str())
        || fetched.header(CONTENT_ENCODING).unwrap_or("identity") != "identity"
        || size.is_some_and(|size| !(0 < size && size <= limit))
    {
        return Ok(None);
    }
    let mut body = Vec::new();
    while let Some(chunk) = fetched.chunk().await? {
        body.extend_from_slice(&chunk);
        if body.len() as u64 > limit {
            return Ok(None);
        }
    }
    if size.is_some_and(|size| size != body.len() as u64) {
        return Err("分片未完整接收".into());
    }
    if body.is_empty() {
        return Ok(None);
    }
    let mut headers: Vec<(HeaderName, HeaderValue)> = PASSED
        .iter()
        .filter_map(|name| Some((name.clone(), fetched.headers.get(name)?.clone())))
        .collect();
    headers.retain(|(name, _)| name != CONTENT_LENGTH);
    headers.push((CACHE_CONTROL, HeaderValue::from_static("no-store")));
    headers.push((CONTENT_LENGTH, HeaderValue::from(body.len())));
    Ok(Some(FragmentData {
        status: fetched.status,
        headers,
        body: Bytes::from(body),
    }))
}

/// `no-store`, and aiohttp's default type for a stream without one.
fn finish(response: &mut Response<Body>) {
    let headers = response.headers_mut();
    headers.insert(CACHE_CONTROL, HeaderValue::from_static("no-store"));
    headers
        .entry(CONTENT_TYPE)
        .or_insert(HeaderValue::from_static("application/octet-stream"));
}

fn playlist(text: String) -> Response<Body> {
    let mut response = Response::new(full(text));
    let headers = response.headers_mut();
    headers.insert(
        CONTENT_TYPE,
        HeaderValue::from_static("application/vnd.apple.mpegurl; charset=utf-8"),
    );
    headers.insert(CACHE_CONTROL, HeaderValue::from_static("no-store"));
    response
}

fn source_failed(message: &str) -> Response<Body> {
    let message: String = message.chars().take(400).collect();
    failure(
        StatusCode::BAD_GATEWAY,
        format!("网络片源错误：{message}"),
        "network_source_failed",
    )
}

/// An aiohttp HTTP error: plain-text reason and its `X-Cinema-Error`.
fn failure(code: StatusCode, text: String, identifier: &'static str) -> Response<Body> {
    let mut response = Response::new(full(text));
    *response.status_mut() = code;
    let headers = response.headers_mut();
    headers.insert(CONTENT_TYPE, HeaderValue::from_static("text/plain; charset=utf-8"));
    headers.insert(CINEMA_ERROR, HeaderValue::from_static(identifier));
    response
}

/// The signed link's `u` and `s`, the first of each, decoded as aiohttp's `request.query`.
fn link(query: Option<&str>) -> (Option<String>, Option<String>) {
    let mut found = (None, None);
    for (name, value) in url::form_urlencoded::parse(query.unwrap_or("").as_bytes()) {
        match name.as_ref() {
            "u" if found.0.is_none() => found.0 = Some(value.into_owned()),
            "s" if found.1.is_none() => found.1 = Some(value.into_owned()),
            _ => {}
        }
    }
    found
}

/// `re.fullmatch(r'bytes=\d+-\d*', range)`.
fn single_range(range: &str) -> bool {
    range
        .strip_prefix("bytes=")
        .and_then(|r| r.split_once('-'))
        .is_some_and(|(start, end)| {
            !start.is_empty() && start.bytes().all(|b| b.is_ascii_digit()) && end.bytes().all(|b| b.is_ascii_digit())
        })
}

/// Whether a URL's path (without query) ends in `.m3u8`, any case.
fn playlist_path(url: &str) -> bool {
    let path = url.split(['?', '#']).next().unwrap_or(url);
    path.to_ascii_lowercase().ends_with(".m3u8")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn single_ranges_only() {
        for range in ["bytes=0-", "bytes=0-31", "bytes=100-99"] {
            assert!(single_range(range), "{range}");
        }
        for range in ["bytes=-16", "bytes=0-1,4-5", "bytes= 0-1", "items=0-1", "bytes=a-"] {
            assert!(!single_range(range), "{range}");
        }
    }

    #[test]
    fn links_and_playlists() {
        assert_eq!(
            link(Some("u=a%2Db&s=x&u=second")),
            (Some("a-b".into()), Some("x".into()))
        );
        assert_eq!(link(None), (None, None));
        assert!(playlist_path("https://a/b/INDEX.M3U8?x=.ts"));
        assert!(!playlist_path("https://a/b/seg.ts?list=.m3u8"));
    }
}
