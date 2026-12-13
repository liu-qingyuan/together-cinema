//! Which addresses the relay may fetch, as `cinema/external_media.py` decides: `public_url` for a
//! URL, `PublicResolver` for what its name resolves to (so a public name cannot point inside).
use std::future::Future;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, SocketAddr};
use std::pin::Pin;
use std::task::{Context, Poll};

use hyper_util::client::legacy::connect::dns::Name;
use url::{Host, Url};

/// A URL the relay may request: HTTPS without credentials on the default port, its host neither a
/// local name nor a non-public IP literal. The message is Python's.
pub fn public_url(value: &str) -> Result<Url, String> {
    if value.chars().count() > 16384 || value.chars().any(|c| (c as u32) < 32) {
        return Err("无效网络网址".into());
    }
    let url = Url::parse(value).map_err(|error| error.to_string())?;
    if url.scheme() != "https"
        || url.host_str().is_none_or(str::is_empty)
        || !url.username().is_empty()
        || url.password().is_some()
        || url.port().is_some_and(|port| port != 443)
    {
        return Err("只支持不含账号密码的HTTPS地址".into());
    }
    match url.host() {
        Some(Host::Ipv4(ip)) if !public(IpAddr::V4(ip)) => return Err("禁止本机、内网或特殊网络地址".into()),
        Some(Host::Ipv6(ip)) if !public(IpAddr::V6(ip)) => return Err("禁止本机、内网或特殊网络地址".into()),
        Some(Host::Domain(name)) => {
            let name = name.to_ascii_lowercase();
            if ["localhost", "localhost.localdomain"].contains(&name.as_str())
                || [".localhost", ".local", ".internal"]
                    .iter()
                    .any(|end| name.ends_with(end))
            {
                return Err("禁止内网地址".into());
            }
        }
        _ => {}
    }
    Ok(url)
}

/// Python's `ip.is_global and not ip.is_multicast`.
pub fn public(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(ip) => public_v4(ip),
        IpAddr::V6(ip) => match ip.to_ipv4_mapped() {
            Some(v4) => public_v4(v4),
            None => public_v6(ip),
        },
    }
}

fn within_v4(ip: Ipv4Addr, net: [u8; 4], bits: u32) -> bool {
    let mask = u32::MAX.checked_shl(32 - bits).unwrap_or(0);
    u32::from(ip) & mask == u32::from(Ipv4Addr::from(net)) & mask
}

fn public_v4(ip: Ipv4Addr) -> bool {
    const NOT_GLOBAL: &[([u8; 4], u32)] = &[
        ([0, 0, 0, 0], 8),
        ([10, 0, 0, 0], 8),
        ([100, 64, 0, 0], 10),
        ([127, 0, 0, 0], 8),
        ([169, 254, 0, 0], 16),
        ([172, 16, 0, 0], 12),
        ([192, 0, 0, 0], 24),
        ([192, 0, 2, 0], 24),
        ([192, 168, 0, 0], 16),
        ([198, 18, 0, 0], 15),
        ([198, 51, 100, 0], 24),
        ([203, 0, 113, 0], 24),
        ([224, 0, 0, 0], 4),
        ([240, 0, 0, 0], 4),
    ];
    !NOT_GLOBAL.iter().any(|&(net, bits)| within_v4(ip, net, bits))
}

fn within_v6(ip: Ipv6Addr, net: [u16; 8], bits: u32) -> bool {
    let mask = u128::MAX.checked_shl(128 - bits).unwrap_or(0);
    u128::from(ip) & mask == u128::from(Ipv6Addr::from(net)) & mask
}

fn public_v6(ip: Ipv6Addr) -> bool {
    const NOT_GLOBAL: &[([u16; 8], u32)] = &[
        ([0, 0, 0, 0, 0, 0, 0, 0], 127), // :: and ::1
        ([0x64, 0xff9b, 1, 0, 0, 0, 0, 0], 48),
        ([0x100, 0, 0, 0, 0, 0, 0, 0], 64),
        ([0x2001, 0, 0, 0, 0, 0, 0, 0], 23),
        ([0x2001, 0xdb8, 0, 0, 0, 0, 0, 0], 32),
        ([0x2002, 0, 0, 0, 0, 0, 0, 0], 16),
        ([0xfc00, 0, 0, 0, 0, 0, 0, 0], 7),
        ([0xfe80, 0, 0, 0, 0, 0, 0, 0], 10),
        ([0xff00, 0, 0, 0, 0, 0, 0, 0], 8),
    ];
    !NOT_GLOBAL.iter().any(|&(net, bits)| within_v6(ip, net, bits))
}

/// DNS for the relay's connections: every address of the name must be public, as `PublicResolver`.
#[derive(Clone, Default)]
pub struct PublicResolver;

impl tower_service::Service<Name> for PublicResolver {
    type Response = std::vec::IntoIter<SocketAddr>;
    type Error = std::io::Error;
    type Future = Pin<Box<dyn Future<Output = Result<Self::Response, Self::Error>> + Send>>;

    fn poll_ready(&mut self, _: &mut Context<'_>) -> Poll<Result<(), Self::Error>> {
        Poll::Ready(Ok(()))
    }

    fn call(&mut self, name: Name) -> Self::Future {
        Box::pin(async move {
            let addresses: Vec<SocketAddr> = tokio::net::lookup_host((name.as_str(), 443)).await?.collect();
            if addresses.iter().any(|address| !public(address.ip())) {
                return Err(std::io::Error::other("目标DNS包含内网或特殊地址"));
            }
            if addresses.is_empty() {
                return Err(std::io::Error::other("目标无法解析"));
            }
            Ok(addresses.into_iter())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn refuses_what_python_refuses() {
        for url in [
            "http://example.com/v.mp4",
            "https://127.0.0.1/a",
            "https://169.254.169.254/a",
            "https://[::1]/a",
            "https://[::ffff:10.0.0.1]/a",
            "https://[fd00::1]/a",
            "https://100.64.0.1/a",
            "https://224.0.0.1/a",
            "https://u:p@example.com/a",
            "https://example.com:8443/a",
            "https://localhost/a",
            "https://cinema.local/a",
            "https://watch.internal/a",
            "https://example.com/a\nb",
            "not a url",
        ] {
            assert!(public_url(url).is_err(), "{url}");
        }
        for url in [
            "https://example.com/v.mp4",
            "https://example.com:443/v.m3u8?a=1",
            "https://8.8.8.8/a",
            "https://[2606:4700::1111]/a",
        ] {
            assert!(public_url(url).is_ok(), "{url}");
        }
    }

    #[tokio::test]
    async fn names_resolving_inside_are_refused() {
        use tower_service::Service;
        let error = PublicResolver.call("localhost".parse().unwrap()).await.unwrap_err();
        assert_eq!(error.to_string(), "目标DNS包含内网或特殊地址");
    }
}
