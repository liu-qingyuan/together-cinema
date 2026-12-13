//! One file as aiohttp's `FileResponse` (3.14) sends it: the same ETag (`"{mtime_ns:x}-{size:x}"`),
//! Last-Modified, conditional answers (304 / 412), single byte range (206 / 416), content type and
//! empty HEAD bodies, so browsers and caches cannot tell which service answered.
use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use bytes::Bytes;
use futures_util::{StreamExt, stream};
use http_body_util::{BodyExt, StreamBody};
use hyper::body::Frame;
use hyper::header::{
    ACCEPT_RANGES, CONTENT_LENGTH, CONTENT_RANGE, CONTENT_TYPE, ETAG, HeaderMap, HeaderName, HeaderValue, IF_MATCH,
    IF_MODIFIED_SINCE, IF_NONE_MATCH, IF_RANGE, IF_UNMODIFIED_SINCE, LAST_MODIFIED, RANGE,
};
use hyper::{Method, Response, StatusCode};
use tokio::io::{AsyncReadExt, AsyncSeekExt};
use tokio_util::io::ReaderStream;

use crate::{Body, empty};

pub type Extra = Vec<(HeaderName, &'static str)>;

/// `file` is open on `path`; the caller decides what an unopenable file means.
pub async fn serve(
    method: &Method,
    headers: &HeaderMap,
    file: tokio::fs::File,
    path: &Path,
    extra: &Extra,
) -> Response<Body> {
    let metadata = match file.metadata().await {
        Ok(metadata) if metadata.is_file() => metadata,
        Ok(_) => return status(StatusCode::FORBIDDEN, extra, empty()),
        Err(error) => return failed(&error, extra),
    };
    let size = metadata.len();
    let mtime_ns = metadata
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .unwrap_or_default()
        .as_nanos();
    let etag = format!("\"{mtime_ns:x}-{size:x}\"");
    // aiohttp rounds Last-Modified up to the next whole second.
    let modified = UNIX_EPOCH + Duration::from_secs(mtime_ns.div_ceil(1_000_000_000) as u64);
    let since = |name| date(headers, name).map(|secs| mtime_ns > u128::from(secs) * 1_000_000_000);

    let if_match = etags(headers, IF_MATCH);
    if if_match.as_ref().is_some_and(|tags| !matches(&etag, tags, false))
        || (if_match.is_none() && since(IF_UNMODIFIED_SINCE) == Some(true))
    {
        let mut response = status(StatusCode::PRECONDITION_FAILED, extra, empty());
        response
            .headers_mut()
            .insert(CONTENT_LENGTH, HeaderValue::from_static("0"));
        return response;
    }
    let if_none_match = etags(headers, IF_NONE_MATCH);
    if if_none_match.as_ref().is_some_and(|tags| matches(&etag, tags, true))
        || (if_none_match.is_none() && since(IF_MODIFIED_SINCE) == Some(false))
    {
        let mut response = status(StatusCode::NOT_MODIFIED, extra, empty());
        validators(response.headers_mut(), &etag, modified);
        return response;
    }

    let mut code = StatusCode::OK;
    let (mut start, mut count) = (0, size);
    if since(IF_RANGE) != Some(true) {
        match byte_range(headers.get(RANGE).map(HeaderValue::as_bytes), size) {
            Err(Unsatisfiable) => {
                // aiohttp: empty chunked body, its default content type, no validators.
                let none = StreamBody::new(stream::empty::<Result<Frame<Bytes>, crate::BoxError>>());
                let mut response = status(StatusCode::RANGE_NOT_SATISFIABLE, extra, none.boxed());
                let headers = response.headers_mut();
                headers.insert(CONTENT_RANGE, value(format!("bytes */{size}")));
                headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/octet-stream"));
                return response;
            }
            Ok(Some(range)) => (code, start, count) = (StatusCode::PARTIAL_CONTENT, range.0, range.1),
            Ok(None) => {}
        }
    }
    let body = if count == 0 || method == Method::HEAD {
        empty()
    } else {
        read(file, start, count).await
    };
    let mut response = status(code, extra, body);
    let out = response.headers_mut();
    out.insert(CONTENT_TYPE, HeaderValue::from_static(content_type(path)));
    validators(out, &etag, modified);
    out.insert(CONTENT_LENGTH, value(count.to_string()));
    out.insert(ACCEPT_RANGES, HeaderValue::from_static("bytes"));
    if code == StatusCode::PARTIAL_CONTENT {
        out.insert(
            CONTENT_RANGE,
            value(format!("bytes {start}-{}/{size}", start + count - 1)),
        );
    }
    response
}

/// `(start, count)` of `Range`, `None` without one, `Err` for 416 — aiohttp's `http_range` and
/// `FileResponse` arithmetic, quirks included (`bytes=-0` is the whole file as 206).
/// A `Range` header aiohttp answers with 416.
#[derive(Debug, PartialEq, Eq)]
pub struct Unsatisfiable;

pub fn byte_range(header: Option<&[u8]>, size: u64) -> Result<Option<(u64, u64)>, Unsatisfiable> {
    let Some(header) = header else { return Ok(None) };
    if header.len() < 6 || !header[..6].eq_ignore_ascii_case(b"bytes=") {
        return Err(Unsatisfiable);
    }
    let [first, last]: [&[u8]; 2] = header[6..]
        .split(|&b| b == b'-')
        .collect::<Vec<_>>()
        .try_into()
        .map_err(|_| Unsatisfiable)?;
    if !first.iter().chain(last).all(u8::is_ascii_digit) {
        return Err(Unsatisfiable);
    }
    // Python's integers are unbounded; anything past any file size behaves the same.
    const CAP: i128 = 10i128.pow(30);
    let number = |digits: &[u8]| {
        (!digits.is_empty()).then(|| {
            digits
                .iter()
                .fold(0i128, |n, d| (n * 10 + i128::from(d - b'0')).min(CAP))
        })
    };
    let (mut start, mut end) = (number(first), number(last));
    if start.is_none() {
        start = end.map(|n| -n);
        end = None;
    }
    let Some(start) = start else { return Err(Unsatisfiable) };
    if let Some(last) = end {
        end = Some(last + 1);
        if start > last {
            return Err(Unsatisfiable);
        }
    }
    let size = i128::from(size);
    let (start, count) = if start < 0 && end.is_none() {
        let start = (start + size).max(0);
        (start, size - start)
    } else {
        (start, end.unwrap_or(size).min(size) - start)
    };
    if start >= size {
        return Err(Unsatisfiable);
    }
    Ok(Some((start as u64, count as u64)))
}

enum Tags {
    Any,
    List(Vec<(bool, Vec<u8>)>),
}

/// aiohttp's `If-Match` / `If-None-Match` parsing: `*`, or quoted (optionally weak) tags separated by
/// commas, stopping at the first malformed one; absent or empty is `None`.
fn etags(headers: &HeaderMap, name: HeaderName) -> Option<Tags> {
    let header = headers.get(name)?.as_bytes();
    if header.is_empty() {
        return None;
    }
    if header == b"*" {
        return Some(Tags::Any);
    }
    let mut tags = Vec::new();
    let mut rest = header;
    while !rest.is_empty() {
        let (weak, tail) = match rest.strip_prefix(b"W/") {
            Some(tail) => (true, tail),
            None => (false, rest),
        };
        let Some(tail) = tail.strip_prefix(b"\"") else { break };
        let Some(close) = tail.iter().position(|&b| b == b'"') else {
            break;
        };
        let tag = &tail[..close];
        if tag.is_empty()
            || !tag
                .iter()
                .all(|&b| b == b'!' || (0x23..=0x7e).contains(&b) || b >= 0x80)
        {
            break;
        }
        let after = &tail[close + 1..];
        let trimmed = after.trim_ascii_start();
        if after.is_empty() {
            tags.push((weak, tag.to_vec()));
            break;
        }
        let Some(next) = trimmed.strip_prefix(b",") else { break };
        tags.push((weak, tag.to_vec()));
        rest = next.trim_ascii_start();
    }
    Some(Tags::List(tags))
}

fn matches(etag: &str, tags: &Tags, weak: bool) -> bool {
    let value = etag.trim_matches('"').as_bytes();
    match tags {
        Tags::Any => true,
        Tags::List(tags) => tags.iter().any(|(is_weak, tag)| (weak || !is_weak) && tag == value),
    }
}

/// Whole seconds of an HTTP date header, `None` when absent or unparsable.
fn date(headers: &HeaderMap, name: HeaderName) -> Option<u64> {
    let text = headers.get(name)?.to_str().ok()?;
    httpdate::parse_http_date(text)
        .ok()?
        .duration_since(UNIX_EPOCH)
        .ok()
        .map(|d| d.as_secs())
}

/// The production image's guess (python:3.13-slim has no /etc/mime.types).
pub fn content_type(path: &Path) -> &'static str {
    let extension = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    match extension.as_str() {
        "html" | "htm" => "text/html",
        "js" | "mjs" => "text/javascript",
        "css" => "text/css",
        "json" => "application/json",
        "txt" => "text/plain",
        "svg" => "image/svg+xml",
        "webp" => "image/webp",
        "png" => "image/png",
        "mp4" => "video/mp4",
        "webm" => "video/webm",
        _ => "application/octet-stream",
    }
}

async fn read(mut file: tokio::fs::File, start: u64, count: u64) -> Body {
    if let Err(error) = file.seek(std::io::SeekFrom::Start(start)).await {
        return StreamBody::new(stream::once(async move { Err(error.into()) })).boxed();
    }
    let frames = ReaderStream::with_capacity(file.take(count), 256 * 1024)
        .map(|chunk| chunk.map(Frame::data).map_err(Into::into));
    StreamBody::new(frames).boxed()
}

fn validators(headers: &mut HeaderMap, etag: &str, modified: SystemTime) {
    headers.insert(ETAG, value(etag.to_owned()));
    headers.insert(LAST_MODIFIED, value(httpdate::fmt_http_date(modified)));
}

fn failed(error: &std::io::Error, extra: &Extra) -> Response<Body> {
    let code = match error.kind() {
        std::io::ErrorKind::PermissionDenied => StatusCode::FORBIDDEN,
        _ => StatusCode::NOT_FOUND,
    };
    status(code, extra, empty())
}

fn status(code: StatusCode, extra: &Extra, body: Body) -> Response<Body> {
    let mut response = Response::new(body);
    *response.status_mut() = code;
    for (name, text) in extra {
        response
            .headers_mut()
            .insert(name.clone(), HeaderValue::from_static(text));
    }
    response
}

fn value(text: String) -> HeaderValue {
    HeaderValue::try_from(text).expect("ASCII header value")
}

#[cfg(test)]
mod tests {
    use super::*;

    fn range(header: &str, size: u64) -> Result<Option<(u64, u64)>, Unsatisfiable> {
        byte_range(Some(header.as_bytes()), size)
    }

    #[test]
    fn ranges_follow_aiohttp() {
        assert_eq!(byte_range(None, 100), Ok(None));
        assert_eq!(range("bytes=0-31", 100), Ok(Some((0, 32))));
        assert_eq!(range("BYTES=0-1", 100), Ok(Some((0, 2))));
        assert_eq!(range("bytes=10-", 100), Ok(Some((10, 90))));
        assert_eq!(range("bytes=-16", 100), Ok(Some((84, 16))));
        assert_eq!(range("bytes=-1000", 100), Ok(Some((0, 100))));
        assert_eq!(range("bytes=96-1000", 100), Ok(Some((96, 4))));
        assert_eq!(
            range("bytes=0-99999999999999999999999999999999999999999", 100),
            Ok(Some((0, 100)))
        );
        assert_eq!(range("bytes=-0", 100), Ok(Some((0, 100))));
    }

    #[test]
    fn unsatisfiable_or_malformed_ranges_are_416() {
        for header in [
            "bytes=100-",
            "bytes=100-200",
            "bytes=5-3",
            "bytes=0-1,4-5",
            "items=0-1",
            "bytes=-",
            "bytes= 0-1",
            "bytes=0-1-2",
            "bytes=a-",
            "bytes",
        ] {
            assert_eq!(range(header, 100), Err(Unsatisfiable), "{header}");
        }
        assert_eq!(range("bytes=0-", 0), Err(Unsatisfiable));
    }

    fn tags(header: &str) -> Option<Vec<(bool, String)>> {
        let mut headers = HeaderMap::new();
        headers.insert(IF_NONE_MATCH, HeaderValue::from_str(header).unwrap());
        etags(&headers, IF_NONE_MATCH).map(|tags| match tags {
            Tags::Any => vec![(false, "*".into())],
            Tags::List(list) => list
                .into_iter()
                .map(|(w, t)| (w, String::from_utf8(t).unwrap()))
                .collect(),
        })
    }

    #[test]
    fn etag_lists_follow_aiohttp() {
        let tag = |w, t: &str| (w, t.to_owned());
        assert_eq!(tags("*"), Some(vec![tag(false, "*")]));
        assert_eq!(tags("\"a\""), Some(vec![tag(false, "a")]));
        assert_eq!(tags("W/\"a\" , \"b\","), Some(vec![tag(true, "a"), tag(false, "b")]));
        assert_eq!(tags("\"a\" \"b\""), Some(vec![]));
        assert_eq!(tags("\"a\", junk, \"b\""), Some(vec![tag(false, "a")]));
        assert_eq!(tags(" \"a\""), Some(vec![]));
        assert_eq!(tags(""), None);
        assert!(matches("\"1-2\"", &Tags::List(vec![(true, b"1-2".to_vec())]), true));
        assert!(!matches("\"1-2\"", &Tags::List(vec![(true, b"1-2".to_vec())]), false));
    }

    #[test]
    fn content_types_match_the_python_image() {
        for (name, kind) in [
            ("index.html", "text/html"),
            ("a.js", "text/javascript"),
            ("a.css", "text/css"),
            ("sources.json", "application/json"),
            ("L.txt", "text/plain"),
            ("a.webp", "image/webp"),
            ("f.MP4", "video/mp4"),
            ("f.webm", "video/webm"),
            ("f.m4v", "application/octet-stream"),
        ] {
            assert_eq!(content_type(Path::new(name)), kind, "{name}");
        }
    }
}
