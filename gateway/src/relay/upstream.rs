//! Requests to media origins, as `ExternalMedia.request` makes them: public HTTPS only (checked
//! again after each of up to three redirects and at DNS), no decompression, at most 8 connections
//! and 4 per host, 10 s to get a connection, 20 s per read and 90 s for a whole response.
use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use bytes::Bytes;
use http_body_util::{BodyExt, Empty};
use hyper::body::Incoming;
use hyper::header::{ACCEPT_ENCODING, CONTENT_LENGTH, HeaderMap, HeaderName, HeaderValue, LOCATION, USER_AGENT};
use hyper::{Method, Request, StatusCode};
use hyper_rustls::HttpsConnector;
use hyper_util::client::legacy::Client;
use hyper_util::client::legacy::connect::HttpConnector;
use hyper_util::rt::{TokioExecutor, TokioTimer};
use tokio::sync::{OwnedSemaphorePermit, Semaphore};
use tokio::time::{Instant, timeout};
use url::Url;

use super::CHUNK_SIZE;
use super::address::{PublicResolver, public_url};

const CONNECTIONS: usize = 8;
const CONNECTIONS_PER_HOST: usize = 4;
const CONNECT: Duration = Duration::from_secs(10);
const READ: Duration = Duration::from_secs(20);
const TOTAL: Duration = Duration::from_secs(90);

type Secure = Client<HttpsConnector<HttpConnector<PublicResolver>>, Empty<Bytes>>;
type Plain = Client<HttpConnector, Empty<Bytes>>;

pub struct Upstream {
    secure: Secure,
    /// Tests only (`GATEWAY_RELAY_TEST_ORIGIN`): every request, its URL checked as usual, goes to
    /// this plain-HTTP origin by path, as the Python test fixtures map `https://media.example`.
    origin: Option<(String, Plain)>,
    connections: Arc<Semaphore>,
    hosts: Mutex<HashMap<String, Arc<Semaphore>>>,
}

/// An origin's response; its connection slots are held until it is dropped.
pub struct Fetched {
    pub status: StatusCode,
    pub headers: HeaderMap,
    /// The URL that answered, after redirects.
    pub url: Url,
    body: Incoming,
    pending: Bytes,
    deadline: Instant,
    _slots: (OwnedSemaphorePermit, OwnedSemaphorePermit),
}

impl Fetched {
    /// The next piece of the body, at most 32 KiB; `None` at its end.
    pub async fn chunk(&mut self) -> Result<Option<Bytes>, String> {
        while self.pending.is_empty() {
            let wait = READ.min(self.deadline.saturating_duration_since(Instant::now()));
            match timeout(wait, self.body.frame()).await {
                Err(_) => return Err("读取原站超时".into()),
                Ok(None) => return Ok(None),
                Ok(Some(Err(error))) => return Err(error.to_string()),
                Ok(Some(Ok(frame))) => {
                    if let Ok(data) = frame.into_data() {
                        self.pending = data;
                    }
                }
            }
        }
        let size = self.pending.len().min(CHUNK_SIZE);
        Ok(Some(self.pending.split_to(size)))
    }

    /// The whole body of a page or playlist, at most `MAX_MANIFEST` bytes.
    pub async fn limited(&mut self, limit: usize) -> Result<Vec<u8>, String> {
        let mut body = Vec::new();
        while let Some(chunk) = self.chunk().await? {
            body.extend_from_slice(&chunk);
            if body.len() > limit {
                return Err("网页或播放列表超出1MiB上限".into());
            }
        }
        Ok(body)
    }

    pub fn header(&self, name: HeaderName) -> Option<&str> {
        self.headers.get(name).and_then(|value| value.to_str().ok())
    }

    pub fn content_length(&self) -> Option<u64> {
        self.header(CONTENT_LENGTH).and_then(|value| value.parse().ok())
    }
}

impl Upstream {
    pub fn new(origin: Option<String>) -> Upstream {
        let mut http = HttpConnector::new_with_resolver(PublicResolver);
        http.enforce_http(false);
        http.set_nodelay(true);
        http.set_connect_timeout(Some(CONNECT));
        let https = hyper_rustls::HttpsConnectorBuilder::new()
            .with_webpki_roots()
            .https_only()
            .enable_http1()
            .wrap_connector(http);
        let builder = || {
            let mut builder = Client::builder(TokioExecutor::new());
            builder
                .pool_idle_timeout(Duration::from_secs(30))
                .pool_timer(TokioTimer::new());
            builder
        };
        Upstream {
            secure: builder().build(https),
            origin: origin.map(|origin| (origin.trim_end_matches('/').to_owned(), builder().build_http())),
            connections: Arc::new(Semaphore::new(CONNECTIONS)),
            hosts: Mutex::default(),
        }
    }

    /// `method url` with the relay's headers, `headers` added (and winning); redirects followed.
    pub async fn request(&self, url: &str, method: &Method, headers: &[(String, String)]) -> Result<Fetched, String> {
        let mut url = public_url(url)?;
        for _ in 0..4 {
            let fetched = self.send(&url, method, headers).await?;
            if !matches!(fetched.status.as_u16(), 301 | 302 | 303 | 307 | 308) {
                return Ok(fetched);
            }
            let location = fetched.header(LOCATION).unwrap_or("").to_owned();
            url = public_url(url.join(&location).map_err(|error| error.to_string())?.as_str())?;
        }
        Err("跳转次数超出限制".into())
    }

    async fn send(&self, url: &Url, method: &Method, headers: &[(String, String)]) -> Result<Fetched, String> {
        let deadline = Instant::now() + TOTAL;
        let host = format!(
            "{}:{}",
            url.host_str().unwrap_or(""),
            url.port_or_known_default().unwrap_or(443)
        );
        let per_host = self
            .hosts
            .lock()
            .unwrap()
            .entry(host)
            .or_insert_with(|| Arc::new(Semaphore::new(CONNECTIONS_PER_HOST)))
            .clone();
        let slots = timeout(CONNECT, async {
            let all = self.connections.clone().acquire_owned().await.expect("never closed");
            (all, per_host.acquire_owned().await.expect("never closed"))
        })
        .await
        .map_err(|_| "连接原站超时".to_owned())?;

        let target = match &self.origin {
            Some((origin, _)) => format!("{origin}{}", &url[url::Position::BeforePath..]),
            None => url.to_string(),
        };
        let mut request = Request::builder()
            .method(method)
            .uri(target)
            .body(Empty::new())
            .map_err(|error| error.to_string())?;
        let outgoing = request.headers_mut();
        outgoing.insert(USER_AGENT, HeaderValue::from_static("Mozilla/5.0"));
        outgoing.insert(ACCEPT_ENCODING, HeaderValue::from_static("identity"));
        for (name, value) in headers {
            let name = HeaderName::try_from(name.as_str()).map_err(|error| error.to_string())?;
            outgoing.insert(
                name,
                HeaderValue::try_from(value.as_str()).map_err(|error| error.to_string())?,
            );
        }
        let response = match &self.origin {
            Some((_, plain)) => plain.request(request),
            None => self.secure.request(request),
        };
        let wait = READ.min(deadline.saturating_duration_since(Instant::now()));
        let response = timeout(wait, response)
            .await
            .map_err(|_| "原站响应超时".to_owned())?
            .map_err(|error| describe(&error))?;
        let (parts, body) = response.into_parts();
        Ok(Fetched {
            status: parts.status,
            headers: parts.headers,
            url: url.clone(),
            body,
            pending: Bytes::new(),
            deadline,
            _slots: slots,
        })
    }
}

/// An error with its causes, as aiohttp's messages name the underlying failure.
fn describe(error: &dyn std::error::Error) -> String {
    let mut text = error.to_string();
    let mut cause = error.source();
    while let Some(inner) = cause {
        text = format!("{text}: {inner}");
        cause = inner.source();
    }
    text
}
