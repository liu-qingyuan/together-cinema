//! HLS playlists through the relay, as `ExternalMedia.rewrite` / `link`: every child URI becomes a
//! signed relay link of the same source (or stays absolute for a direct source).
use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use hmac::{Hmac, KeyInit, Mac};
use sha2::Sha256;
use url::Url;

use super::address::public_url;

/// Largest playlist or page the relay reads (`MAX_MANIFEST`).
pub const MAX_MANIFEST: usize = 1024 * 1024;

/// What a source's links look like: `secret` signs relay links; a direct source keeps addresses.
pub struct Links<'a> {
    pub source: &'a str,
    pub relay: bool,
    pub secret: &'a [u8],
}

impl Links<'_> {
    pub fn link(&self, url: &str) -> Result<String, String> {
        public_url(url)?;
        if !self.relay {
            return Ok(url.to_owned());
        }
        let encoded = URL_SAFE_NO_PAD.encode(url);
        Ok(format!(
            "/api/network/{}/play?u={encoded}&s={}",
            self.source,
            sign(self.secret, url)
        ))
    }
}

pub fn sign(secret: &[u8], url: &str) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(secret).expect("any key length");
    mac.update(url.as_bytes());
    hex::encode(mac.finalize().into_bytes())
}

/// The playlist `body` fetched from `base`, its URIs replaced by `links`.
pub fn rewrite(body: &[u8], base: &Url, links: &Links) -> Result<String, String> {
    let body = body.strip_prefix(b"\xef\xbb\xbf").unwrap_or(body);
    let text = std::str::from_utf8(body).map_err(|error| format!("'utf-8' codec can't decode: {error}"))?;
    if !text.trim_start().starts_with("#EXTM3U") {
        return Err("原站返回的不是HLS播放列表".into());
    }
    if drm(text) {
        return Err("本版本不处理DRM播放列表".into());
    }
    let join = |reference: &str| {
        base.join(reference)
            .map_err(|error| error.to_string())
            .and_then(|url| links.link(url.as_str()))
    };
    let mut lines = Vec::new();
    for line in split_lines(text) {
        if !line.is_empty() && !line.starts_with('#') {
            lines.push(join(line.trim())?);
        } else if line.contains("URI=\"") {
            lines.push(replace_uris(line, &join)?);
        } else {
            lines.push(line.to_owned());
        }
    }
    Ok(lines.join("\n") + "\n")
}

/// `re.search(r'KEYFORMAT="(?!identity")', text)`.
fn drm(text: &str) -> bool {
    text.match_indices("KEYFORMAT=\"")
        .any(|(at, found)| !text[at + found.len()..].starts_with("identity\""))
}

/// `re.sub(r'URI="([^"]+)"', ...)`: each non-empty quoted URI, left to right.
fn replace_uris(line: &str, join: &dyn Fn(&str) -> Result<String, String>) -> Result<String, String> {
    let mut out = String::new();
    let mut rest = line;
    while let Some(at) = rest.find("URI=\"") {
        let value = &rest[at + 5..];
        match value.find('"') {
            Some(end) if end > 0 => {
                out.push_str(&rest[..at]);
                out.push_str("URI=\"");
                out.push_str(&join(&value[..end])?);
                out.push('"');
                rest = &value[end + 1..];
            }
            _ => {
                out.push_str(&rest[..at + 5]);
                rest = value;
            }
        }
    }
    out.push_str(rest);
    Ok(out)
}

/// Python's `str.splitlines()`: every line boundary it knows, `\r\n` as one.
fn split_lines(text: &str) -> Vec<&str> {
    const BREAKS: &[char] = &[
        '\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
    ];
    let mut lines = Vec::new();
    let mut rest = text;
    while let Some(at) = rest.find(BREAKS) {
        lines.push(&rest[..at]);
        let width = if rest[at..].starts_with("\r\n") {
            2
        } else {
            rest[at..].chars().next().map_or(1, char::len_utf8)
        };
        rest = &rest[at + width..];
    }
    if !rest.is_empty() {
        lines.push(rest);
    }
    lines
}

#[cfg(test)]
mod tests {
    use super::*;

    const SECRET: &[u8] = b"0123456789abcdef0123456789abcdef";

    fn relay() -> Links<'static> {
        Links {
            source: "abc",
            relay: true,
            secret: SECRET,
        }
    }

    fn base() -> Url {
        Url::parse("https://cdn.example/path/master.m3u8").unwrap()
    }

    fn link(url: &str) -> String {
        format!(
            "/api/network/abc/play?u={}&s={}",
            URL_SAFE_NO_PAD.encode(url),
            sign(SECRET, url)
        )
    }

    #[test]
    fn signs_like_python() {
        // python3 -c "import hmac,hashlib;print(hmac.new(b'0123456789abcdef0123456789abcdef',
        //   b'https://cdn.example/a.ts',hashlib.sha256).hexdigest())"
        assert_eq!(
            sign(SECRET, "https://cdn.example/a.ts"),
            "15e9958d021d4588c82e0ee3f3e6de0f451fff5081c4d1d679b30b4cddc8f0d6"
        );
        assert_eq!(URL_SAFE_NO_PAD.encode("https://a.b/?x"), "aHR0cHM6Ly9hLmIvP3g");
    }

    #[test]
    fn child_uris_become_signed_links() {
        let text = rewrite(
            b"\xef\xbb\xbf#EXTM3U\r\n#EXT-X-MAP:URI=\"init.mp4\"\r\n#EXT-X-KEY:METHOD=AES-128,URI=\"/k\",KEYFORMAT=\"identity\"\r\n#EXTINF:2,\r\n  seg1.ts  \r\n\r\nhttps://other.example/seg2.ts\r\n",
            &base(),
            &relay(),
        )
        .unwrap();
        assert_eq!(
            text,
            format!(
                "#EXTM3U\n#EXT-X-MAP:URI=\"{}\"\n#EXT-X-KEY:METHOD=AES-128,URI=\"{}\",KEYFORMAT=\"identity\"\n#EXTINF:2,\n{}\n\n{}\n",
                link("https://cdn.example/path/init.mp4"),
                link("https://cdn.example/k"),
                link("https://cdn.example/path/seg1.ts"),
                link("https://other.example/seg2.ts"),
            )
        );
    }

    #[test]
    fn a_direct_source_keeps_absolute_addresses() {
        let links = Links {
            source: "abc",
            relay: false,
            secret: SECRET,
        };
        assert_eq!(
            rewrite(b"#EXTM3U\nseg.ts", &base(), &links).unwrap(),
            "#EXTM3U\nhttps://cdn.example/path/seg.ts\n"
        );
    }

    #[test]
    fn refuses_non_playlists_drm_and_private_children() {
        assert_eq!(
            rewrite(b"<html>", &base(), &relay()).unwrap_err(),
            "原站返回的不是HLS播放列表"
        );
        assert_eq!(
            rewrite(
                b"#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"skd://x\",KEYFORMAT=\"com.apple.streamingkeydelivery\"\n",
                &base(),
                &relay()
            )
            .unwrap_err(),
            "本版本不处理DRM播放列表"
        );
        assert!(rewrite(b"#EXTM3U\nhttps://127.0.0.1/private\n", &base(), &relay()).is_err());
        assert!(rewrite(b"#EXTM3U\n\xff\n", &base(), &relay()).is_err());
    }

    #[test]
    fn splits_lines_as_python() {
        assert_eq!(split_lines("a\r\nb\rc\nd\u{2028}e\n"), ["a", "b", "c", "d", "e"]);
        assert_eq!(split_lines("a\n\nb"), ["a", "", "b"]);
    }
}
