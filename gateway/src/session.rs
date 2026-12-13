//! The `watch_session` cookie, verified exactly as `cinema/server.py` signs it:
//! `"{expiry}.{hex(hmac_sha256(key, str(expiry)))}"` with `key = sha256("watch-session:" + WATCH_PASSWORD)`,
//! valid while `expiry` (Unix seconds) is in the future.
use hmac::{Hmac, KeyInit, Mac};
use hyper::HeaderMap;
use hyper::header::COOKIE;
use sha2::{Digest, Sha256};

pub type Key = [u8; 32];

pub fn key(password: &str) -> Key {
    Sha256::digest(format!("watch-session:{password}").as_bytes()).into()
}

pub fn signed(key: &Key, expiry: i64) -> String {
    let value = expiry.to_string();
    format!("{value}.{}", hex::encode(mac(key, &value).finalize().into_bytes()))
}

/// Whether the request's `watch_session` cookie is a live signature; `now` is Unix seconds.
pub fn valid(headers: &HeaderMap, key: &Key, now: f64) -> bool {
    let Some(token) = cookie(headers, "watch_session") else {
        return false;
    };
    let Some((value, signature)) = token.split_once('.') else {
        return false;
    };
    // Python compares the whole token with the canonical `str(int(value))` and a lowercase hex digest.
    let Ok(expiry) = value.parse::<i64>() else { return false };
    if expiry.to_string() != value
        || signature.len() != 64
        || !signature
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return false;
    }
    let signature = hex::decode(signature).expect("checked hex");
    (expiry as f64) > now && mac(key, value).verify_slice(&signature).is_ok()
}

fn mac(key: &Key, value: &str) -> Hmac<Sha256> {
    let mut mac = Hmac::<Sha256>::new_from_slice(key).expect("any key length");
    mac.update(value.as_bytes());
    mac
}

/// A cookie's value from the first `Cookie` header, the last of equal names winning (as aiohttp's dict).
fn cookie<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    let header = headers.get(COOKIE)?.to_str().ok()?;
    header
        .split(';')
        .filter_map(|pair| pair.trim().split_once('='))
        .filter(|(key, _)| key.trim() == name)
        .map(|(_, value)| {
            let value = value.trim();
            value
                .strip_prefix('"')
                .and_then(|v| v.strip_suffix('"'))
                .unwrap_or(value)
        })
        .next_back()
}

#[cfg(test)]
mod tests {
    use super::*;
    use hyper::header::HeaderValue;

    const NOW: f64 = 1_800_000_000.5;

    fn headers(cookie: &str) -> HeaderMap {
        let mut headers = HeaderMap::new();
        headers.insert(COOKIE, HeaderValue::from_str(cookie).unwrap());
        headers
    }

    #[test]
    fn matches_python_signature() {
        // python3 -c "import hashlib,hmac; k=hashlib.sha256(b'watch-session:parity-synthetic-secret-89').digest();
        //   print(hmac.new(k, b'1800000100', hashlib.sha256).hexdigest())"
        assert_eq!(
            signed(&key("parity-synthetic-secret-89"), 1_800_000_100),
            "1800000100.3a161cbea793ecdb9fa194d93f39dc511a29f7bc0c98e26b6af0cbcedab0f8bb"
        );
    }

    #[test]
    fn accepts_a_live_signed_cookie_among_others() {
        let key = key("a-long-enough-password");
        let token = signed(&key, 1_800_000_100);
        assert!(valid(&headers(&format!("watch_session={token}")), &key, NOW));
        assert!(valid(
            &headers(&format!("a=1; watch_session={token}; admin_session=x")),
            &key,
            NOW
        ));
        assert!(valid(&headers(&format!("watch_session=\"{token}\"")), &key, NOW));
    }

    #[test]
    fn refuses_missing_expired_forged_or_non_canonical_cookies() {
        let key = key("a-long-enough-password");
        let live = signed(&key, 1_800_000_100);
        let expired = signed(&key, 1_800_000_000);
        let other = signed(&super::key("another-long-password"), 1_800_000_100);
        let (_, signature) = live.split_once('.').unwrap();
        for cookie in [
            "other=1".to_owned(),
            format!("watch_session={expired}"),
            format!("watch_session={other}"),
            "watch_session=1.forged".to_owned(),
            format!("watch_session=01800000100.{signature}"),
            format!("watch_session=+1800000100.{signature}"),
            format!("watch_session=1800000100.{}", signature.to_uppercase()),
            format!("watch_session={live}.x"),
            format!("watch_session={live}; watch_session=1.forged"),
            "watch_session=".to_owned(),
        ] {
            assert!(!valid(&headers(&cookie), &key, NOW), "{cookie}");
        }
        assert!(!valid(&HeaderMap::new(), &key, NOW));
    }
}
