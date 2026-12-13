//! Requests the gateway does not answer, passed to the Python app as they came: method, path, query,
//! Host and every end-to-end header and body byte, streamed both ways (uploads are never buffered).
//! A WebSocket (or any `Upgrade`) handshake is forwarded too; after Python's 101 the two connections
//! are joined byte for byte.
use std::time::Duration;

use http_body_util::BodyExt;
use hyper::body::Incoming;
use hyper::header::{CONNECTION, EXPECT, HeaderMap, HeaderName, HeaderValue, TE, TRAILER, TRANSFER_ENCODING, UPGRADE};
use hyper::{Request, Response, StatusCode, Uri, Version};
use hyper_util::client::legacy::Client;
use hyper_util::client::legacy::connect::HttpConnector;
use hyper_util::rt::{TokioExecutor, TokioIo, TokioTimer};

use crate::{Body, empty, full};

pub struct Proxy {
    client: Client<HttpConnector, Incoming>,
    upstream: String,
}

impl Proxy {
    /// `upstream` is `host:port` of the Python app.
    pub fn new(upstream: String) -> Self {
        let mut connector = HttpConnector::new();
        connector.set_nodelay(true);
        // Idle connections close before aiohttp's 75 s keep-alive would drop them under us.
        let client = Client::builder(TokioExecutor::new())
            .pool_idle_timeout(Duration::from_secs(30))
            .pool_timer(TokioTimer::new())
            .build(connector);
        Proxy { client, upstream }
    }

    pub async fn forward(&self, mut request: Request<Incoming>) -> Response<Body> {
        let upgrade = request.headers().contains_key(UPGRADE) && listed(request.headers()).contains(&UPGRADE);
        let downstream = upgrade.then(|| hyper::upgrade::on(&mut request));
        let target = request.uri().path_and_query().map_or("/", |p| p.as_str());
        *request.uri_mut() = Uri::try_from(format!("http://{}{target}", self.upstream)).expect("valid upstream URI");
        *request.version_mut() = Version::HTTP_11;
        strip_hop_by_hop(request.headers_mut(), upgrade);
        // The gateway already answered any `Expect: 100-continue` by reading the body.
        request.headers_mut().remove(EXPECT);

        let mut response = match self.client.request(request).await {
            Ok(response) => response,
            Err(error) => {
                eprintln!("gateway: upstream {} failed: {error:?}", self.upstream);
                let mut response = Response::new(full("502: Bad Gateway"));
                *response.status_mut() = StatusCode::BAD_GATEWAY;
                response.headers_mut().insert(
                    hyper::header::CONTENT_TYPE,
                    HeaderValue::from_static("text/plain; charset=utf-8"),
                );
                return response;
            }
        };
        if response.status() == StatusCode::SWITCHING_PROTOCOLS {
            if let Some(downstream) = downstream {
                let upstream = hyper::upgrade::on(&mut response);
                tokio::spawn(async move {
                    if let (Ok(down), Ok(up)) = tokio::join!(downstream, upstream) {
                        let _ = tokio::io::copy_bidirectional(&mut TokioIo::new(down), &mut TokioIo::new(up)).await;
                    }
                });
            }
            return response.map(|_| empty());
        }
        strip_hop_by_hop(response.headers_mut(), false);
        response.map(|body| body.map_err(Into::into).boxed())
    }
}

/// Header names listed in `Connection`.
fn listed(headers: &HeaderMap) -> Vec<HeaderName> {
    headers
        .get_all(CONNECTION)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(','))
        .filter_map(|name| HeaderName::try_from(name.trim()).ok())
        .collect()
}

/// Remove headers that belong to one connection (RFC 9110 §7.6.1); an upgrade keeps its two.
pub(crate) fn strip_hop_by_hop(headers: &mut HeaderMap, upgrade: bool) {
    for name in listed(headers) {
        if !(upgrade && name == UPGRADE) {
            headers.remove(name);
        }
    }
    for name in [
        TE,
        TRAILER,
        TRANSFER_ENCODING,
        HeaderName::from_static("keep-alive"),
        HeaderName::from_static("proxy-connection"),
    ] {
        headers.remove(name);
    }
    if !upgrade {
        headers.remove(CONNECTION);
        headers.remove(UPGRADE);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn hop_by_hop_headers_are_dropped_and_upgrades_keep_theirs() {
        let mut headers = HeaderMap::new();
        headers.insert(CONNECTION, HeaderValue::from_static("keep-alive, Upgrade, X-Hop"));
        headers.insert(UPGRADE, HeaderValue::from_static("websocket"));
        headers.insert("x-hop", HeaderValue::from_static("1"));
        headers.insert("keep-alive", HeaderValue::from_static("timeout=5"));
        headers.insert(TRANSFER_ENCODING, HeaderValue::from_static("chunked"));
        headers.insert("cookie", HeaderValue::from_static("watch_session=1.x"));
        let mut upgrade = headers.clone();
        strip_hop_by_hop(&mut upgrade, true);
        assert_eq!(upgrade.get(UPGRADE).unwrap(), "websocket");
        assert!(upgrade.contains_key(CONNECTION));
        assert!(!upgrade.contains_key("x-hop") && !upgrade.contains_key("keep-alive"));
        strip_hop_by_hop(&mut headers, false);
        assert_eq!(headers.keys().map(|k| k.as_str()).collect::<Vec<_>>(), ["cookie"]);
    }
}
