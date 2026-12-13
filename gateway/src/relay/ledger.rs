//! watch's side of the relay: it owns the network sources (their targets, upstream headers and link
//! secrets) and the 24-hour relay quota. Each relay request is admitted by watch
//! (`POST /internal/relay/{source}/open`, the same checks as its own relay) and streams on quota
//! leased from it (`POST /internal/relay/{source}/lease`), so the quota is counted once, in watch.
use std::time::Duration;

use bytes::Bytes;
use http_body_util::{BodyExt, Full};
use hyper::body::Incoming;
use hyper::header::{CONTENT_TYPE, HeaderName, HeaderValue};
use hyper::{Request, Response, StatusCode};
use hyper_util::client::legacy::Client;
use hyper_util::client::legacy::connect::HttpConnector;
use hyper_util::rt::{TokioExecutor, TokioTimer};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use crate::{Body, full};

const RELAY_KEY: HeaderName = HeaderName::from_static("x-relay-key");

/// The header value watch expects: `hex(sha256("relay-gateway:" + WATCH_PASSWORD))`.
pub fn key(password: &str) -> String {
    hex::encode(Sha256::digest(format!("relay-gateway:{password}").as_bytes()))
}

pub enum Admission {
    /// A source with separate audio: watch's master playlist, the whole answer.
    Playlist(String),
    Stream(Grant),
}

pub struct Grant {
    pub url: String,
    pub headers: Vec<(String, String)>,
    pub hls: bool,
    pub relay: bool,
    pub secret: Vec<u8>,
    /// Quota bytes already leased to this stream.
    pub granted: u64,
}

pub struct Ledger {
    client: Client<HttpConnector, Full<Bytes>>,
    upstream: String,
    key: String,
}

impl Ledger {
    pub fn new(upstream: String, key: String) -> Ledger {
        let client = Client::builder(TokioExecutor::new())
            .pool_idle_timeout(Duration::from_secs(30))
            .pool_timer(TokioTimer::new())
            .build_http();
        Ledger { client, upstream, key }
    }

    /// Admit a relay request for `source` (its path segment as the browser sent it); a refusal is
    /// watch's response, passed on as it is.
    pub async fn open(
        &self,
        source: &str,
        u: Option<&str>,
        s: Option<&str>,
        busy: bool,
        take: u64,
    ) -> Result<Admission, Response<Body>> {
        let body = json!({"u": u, "s": s, "busy": busy, "take": take});
        let response = match self.post(source, "open", body).await {
            Ok(response) => response,
            Err(error) => {
                eprintln!("gateway: relay admission failed: {error}");
                let mut response = Response::new(full("502: Bad Gateway"));
                *response.status_mut() = StatusCode::BAD_GATEWAY;
                response
                    .headers_mut()
                    .insert(CONTENT_TYPE, HeaderValue::from_static("text/plain; charset=utf-8"));
                return Err(response);
            }
        };
        if response.status() != StatusCode::OK {
            let mut response = response.map(|body| body.map_err(Into::into).boxed());
            crate::proxy::strip_hop_by_hop(response.headers_mut(), false);
            return Err(response);
        }
        let grant: Value = read(response).await.map_err(|error| {
            eprintln!("gateway: relay admission unreadable: {error}");
            let mut response = Response::new(full("502: Bad Gateway"));
            *response.status_mut() = StatusCode::BAD_GATEWAY;
            response
        })?;
        if let Some(playlist) = grant["manifest"].as_str() {
            return Ok(Admission::Playlist(playlist.to_owned()));
        }
        let text = |name: &str| grant[name].as_str().unwrap_or_default().to_owned();
        Ok(Admission::Stream(Grant {
            url: text("url"),
            headers: grant["headers"]
                .as_object()
                .into_iter()
                .flatten()
                .map(|(name, value)| (name.clone(), value.as_str().unwrap_or_default().to_owned()))
                .collect(),
            hls: text("kind") == "hls",
            relay: text("mode") == "relay",
            secret: hex::decode(text("secret")).unwrap_or_default(),
            granted: grant["granted"].as_u64().unwrap_or(0),
        }))
    }

    /// Return `give` unused bytes, end the stream when `done`, and lease up to `take` more:
    /// the bytes granted, `None` when watch grants nothing (the source is released or unreachable).
    pub async fn lease(&self, source: &str, take: u64, give: u64, done: bool) -> Option<u64> {
        let response = self
            .post(source, "lease", json!({"take": take, "give": give, "done": done}))
            .await
            .ok()?;
        if response.status() != StatusCode::OK {
            return None;
        }
        read(response).await.ok()?["granted"].as_u64()
    }

    async fn post(&self, source: &str, action: &str, body: Value) -> Result<Response<Incoming>, String> {
        let request = Request::post(format!("http://{}/internal/relay/{source}/{action}", self.upstream))
            .header(CONTENT_TYPE, "application/json")
            .header(RELAY_KEY, &self.key)
            .body(Full::new(Bytes::from(body.to_string())))
            .map_err(|error| error.to_string())?;
        self.client.request(request).await.map_err(|error| error.to_string())
    }
}

async fn read(response: Response<Incoming>) -> Result<Value, String> {
    let body = response
        .into_body()
        .collect()
        .await
        .map_err(|error| error.to_string())?;
    serde_json::from_slice(&body.to_bytes()).map_err(|error| error.to_string())
}

#[cfg(test)]
mod tests {
    #[test]
    fn key_matches_python() {
        // python3 -c "import hashlib;print(hashlib.sha256(b'relay-gateway:gateway-test-secret').hexdigest())"
        assert_eq!(
            super::key("gateway-test-secret"),
            "6e30170647a5de39d8bcfd73a5c5f027c3d3e1abf064c192f54f8592bea22c61"
        );
    }
}
