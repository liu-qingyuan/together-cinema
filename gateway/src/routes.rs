//! Which requests the gateway answers itself; everything else goes to the Python app.
//!
//! The allowlists copy `cinema/server.py` (`guide`, `player_asset`, `scene_asset`, `room_art`).
//! A name outside them is not refused here but proxied, so Python stays the authority: an asset
//! Python learns about before the gateway does is still served, by Python.
use hyper::Method;
use percent_encoding::percent_decode_str;

pub const NO_STORE: &str = "no-store";
pub const ONE_YEAR: &str = "public, max-age=31536000, immutable";
pub const ONE_HOUR: &str = "public, max-age=3600";

const ASSETS: &[&str] = &[
    "upload-meter.js",
    "guide.css",
    "locale.js",
    "locale-zh-CN.js",
    "locale-en.js",
    "appearance.js",
    "appearance.css",
    "memory-reel.js",
    "room-groups.css",
    "site-nav.css",
    "site-nav.js",
    "comfort-motion-1.js",
    "room-comfort.css",
    "room-atlas-v2.css",
    "room-atlas-v2.js",
    "libpgs-0.9.0.js",
    "libpgs-0.9.0.worker.js",
    "danmaku-2.0.10.dom.js",
    "artplayer-5.4.0.js",
    "hls-1.7.4.js",
];
const SCENE_FILES: &[&str] = &["sources.json", "LICENSE-CC-BY-4.0.txt"];
const ROOM_ART_STYLES: &[&str] = &[
    "anime", "minimal", "cute", "portrait", "real", "cartoon", "future", "tech",
];
const ROOM_ART_SIZES: &[&str] = &["wide", "compact", "thumb", "thumb-144"];

#[derive(Debug, PartialEq, Eq)]
pub enum Route {
    /// A file under the web directory, with the headers Python sends for it.
    File {
        path: String,
        cache: &'static str,
        nosniff: bool,
    },
    /// `/media/{name}`: a film of the shared library, for members only.
    Media(String),
    /// `/api/network/{source}/play`: the network relay, for members only; the segment as sent.
    Relay(String),
    Proxy,
}

pub fn classify(method: &Method, path: &str) -> Route {
    if method != Method::GET && method != Method::HEAD {
        return Route::Proxy;
    }
    match path {
        "/" => return file("index.html", NO_STORE, false),
        "/admin" => return file("admin.html", NO_STORE, false),
        _ => {}
    }
    if let Some(source) = path
        .strip_prefix("/api/network/")
        .and_then(|rest| rest.strip_suffix("/play"))
        .filter(|source| !source.is_empty() && !source.contains('/'))
    {
        return Route::Relay(source.to_owned());
    }
    let Some((prefix, name)) = path.strip_prefix('/').and_then(|rest| rest.split_once('/')) else {
        return Route::Proxy;
    };
    // Like aiohttp's `{name}`: one non-empty segment, percent-decoded after matching.
    let Some(name) = segment(name) else { return Route::Proxy };
    match prefix {
        "help" if name == "zh-CN.html" || name == "en.html" => file(&format!("help/{name}"), NO_STORE, true),
        "assets" if ASSETS.contains(&name.as_str()) => file(&format!("assets/{name}"), ONE_YEAR, false),
        "scenes" if scene(&name) => file(&format!("assets/scenes/{name}"), ONE_HOUR, true),
        "room-art" if room_art(&name) => file(&format!("assets/room-art/{name}"), ONE_HOUR, true),
        "media" => Route::Media(name),
        _ => Route::Proxy,
    }
}

fn file(path: &str, cache: &'static str, nosniff: bool) -> Route {
    Route::File {
        path: path.to_owned(),
        cache,
        nosniff,
    }
}

fn segment(raw: &str) -> Option<String> {
    if raw.is_empty() || raw.contains('/') {
        return None;
    }
    let name = percent_decode_str(raw).decode_utf8().ok()?;
    (!name.contains('/') && !name.contains('\0')).then(|| name.into_owned())
}

fn scene(name: &str) -> bool {
    SCENE_FILES.contains(&name)
        || ["sky", "galaxy"].iter().any(|key| {
            ["desktop", "mobile"]
                .iter()
                .any(|size| name == format!("v1-{key}-{size}.webp"))
        })
}

fn room_art(name: &str) -> bool {
    name == "anime-opening-v1.mp4"
        || name
            .strip_suffix(".webp")
            .and_then(|stem| stem.split_once('-'))
            .is_some_and(|(style, size)| ROOM_ART_STYLES.contains(&style) && ROOM_ART_SIZES.contains(&size))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn get(path: &str) -> Route {
        classify(&Method::GET, path)
    }

    #[test]
    fn pages_are_served_without_storing() {
        assert_eq!(get("/"), file("index.html", NO_STORE, false));
        assert_eq!(classify(&Method::HEAD, "/admin"), file("admin.html", NO_STORE, false));
        assert_eq!(get("/help/en.html"), file("help/en.html", NO_STORE, true));
        assert_eq!(get("/help/zh-CN.html"), file("help/zh-CN.html", NO_STORE, true));
    }

    #[test]
    fn allowlisted_assets_have_python_cache_headers() {
        assert_eq!(get("/assets/site-nav.js"), file("assets/site-nav.js", ONE_YEAR, false));
        assert_eq!(
            get("/assets/site%2Dnav.js"),
            file("assets/site-nav.js", ONE_YEAR, false)
        );
        assert_eq!(
            get("/scenes/v1-galaxy-mobile.webp"),
            file("assets/scenes/v1-galaxy-mobile.webp", ONE_HOUR, true)
        );
        assert_eq!(
            get("/scenes/sources.json"),
            file("assets/scenes/sources.json", ONE_HOUR, true)
        );
        assert_eq!(
            get("/room-art/cartoon-thumb-144.webp"),
            file("assets/room-art/cartoon-thumb-144.webp", ONE_HOUR, true)
        );
        assert_eq!(
            get("/room-art/anime-opening-v1.mp4"),
            file("assets/room-art/anime-opening-v1.mp4", ONE_HOUR, true)
        );
    }

    #[test]
    fn media_names_are_decoded_single_segments() {
        assert_eq!(get("/media/film.mp4"), Route::Media("film.mp4".into()));
        assert_eq!(get("/media/a%20b.mp4"), Route::Media("a b.mp4".into()));
        assert_eq!(classify(&Method::HEAD, "/media/x.webm"), Route::Media("x.webm".into()));
    }

    #[test]
    fn the_relay_is_answered_here() {
        assert_eq!(get("/api/network/abc123/play"), Route::Relay("abc123".into()));
        assert_eq!(
            classify(&Method::HEAD, "/api/network/a%20b/play"),
            Route::Relay("a%20b".into())
        );
        for path in [
            "/api/network//play",
            "/api/network/a/b/play",
            "/api/network/abc/source",
            "/api/network/stats",
        ] {
            assert_eq!(get(path), Route::Proxy, "{path}");
        }
        assert_eq!(classify(&Method::POST, "/api/network/abc/play"), Route::Proxy);
    }

    #[test]
    fn everything_else_goes_to_python() {
        for path in [
            "/admin/",
            "/help/xx.html",
            "/assets/nope.js",
            "/assets/../index.html",
            "/assets/sub/site-nav.js",
            "/scenes/v1-sky-wide.webp",
            "/room-art/zzz-wide.webp",
            "/room-art/anime-huge.webp",
            "/media/",
            "/media/a/b.mp4",
            "/media/a%2Fb.mp4",
            "/media/%ff.mp4",
            "/api/library",
            "/ws",
            "/healthz",
            "/covers/x/320.webp",
            "/index.html",
            "",
        ] {
            assert_eq!(get(path), Route::Proxy, "{path}");
        }
        for method in [Method::POST, Method::PUT, Method::DELETE, Method::OPTIONS] {
            assert_eq!(classify(&method, "/"), Route::Proxy);
            assert_eq!(classify(&method, "/media/film.mp4"), Route::Proxy);
        }
    }
}
