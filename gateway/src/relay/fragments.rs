//! The relay's shared fragment cache, as `SharedFragments` in `cinema/external_media.py`: small HLS
//! fragments of one source, fetched once for every viewer asking for them at the same time, kept
//! briefly, bounded in bytes and entries; a load nobody waits for any more is cancelled.
use std::collections::HashMap;
use std::future::Future;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use bytes::Bytes;
use hyper::StatusCode;
use hyper::header::{HeaderName, HeaderValue};
use tokio::sync::watch;
use tokio::task::AbortHandle;
use tokio::time::Instant;

pub const LIMIT: usize = 16 * 1024 * 1024;
pub const FRAGMENT_LIMIT: usize = 2 * 1024 * 1024;
pub const LOAD_RESERVATION: usize = 2 * FRAGMENT_LIMIT;
pub const MAX_ENTRIES: usize = 128;
pub const TTL: Duration = Duration::from_secs(45);

pub struct FragmentData {
    pub status: StatusCode,
    pub headers: Vec<(HeaderName, HeaderValue)>,
    pub body: Bytes,
}

/// `(source id, sha256 of the fragment URL, Range header)`.
pub type Key = (String, [u8; 32], Option<String>);
/// A fragment, `None` when it is not cacheable (the caller fetches it itself), or the source's error.
pub type Outcome = Result<Option<Arc<FragmentData>>, String>;

#[derive(Debug, Default, Clone, PartialEq, Eq)]
pub struct Stats {
    pub bytes: usize,
    pub reserved: usize,
    pub entries: usize,
    pub inflight: usize,
    pub hits: u64,
    pub coalesced: u64,
    pub loads: u64,
    pub skips: u64,
}

struct Job {
    id: u64,
    waiters: usize,
    done: watch::Receiver<Option<Outcome>>,
    task: AbortHandle,
}

#[derive(Default)]
struct State {
    /// Least recently used first.
    entries: Vec<(Key, Arc<FragmentData>, Instant)>,
    jobs: HashMap<Key, Job>,
    bytes: usize,
    reserved: usize,
    next: u64,
    hits: u64,
    coalesced: u64,
    loads: u64,
    skips: u64,
}

impl State {
    fn remove(&mut self, index: usize) {
        let (_, data, _) = self.entries.remove(index);
        self.bytes -= data.body.len();
    }

    fn sweep(&mut self) {
        let now = Instant::now();
        while let Some(index) = self.entries.iter().position(|(_, _, expires)| *expires <= now) {
            self.remove(index);
        }
    }
}

#[derive(Default)]
pub struct Fragments {
    state: Arc<Mutex<State>>,
}

/// A load's reserved bytes, given back when it ends, however it ends.
struct Reservation(Arc<Mutex<State>>);

impl Drop for Reservation {
    fn drop(&mut self) {
        self.0.lock().unwrap().reserved -= LOAD_RESERVATION;
    }
}

/// One request waiting for a load; the last to leave cancels a load still running.
struct Waiter {
    state: Arc<Mutex<State>>,
    key: Key,
    id: u64,
}

impl Drop for Waiter {
    fn drop(&mut self) {
        let abandoned = {
            let mut state = self.state.lock().unwrap();
            match state.jobs.get_mut(&self.key) {
                Some(job) if job.id == self.id => {
                    job.waiters -= 1;
                    (job.waiters == 0).then(|| state.jobs.remove(&self.key).expect("present"))
                }
                _ => None,
            }
        };
        if let Some(job) = abandoned
            && job.done.borrow().is_none()
        {
            job.task.abort();
        }
    }
}

impl Fragments {
    /// The fragment `key`, from the cache, from a load already running, or from `loader` started now
    /// when its reservation fits (else `Ok(None)`: the caller streams the fragment uncached).
    pub async fn obtain<F>(&self, key: Key, loader: F) -> Outcome
    where
        F: Future<Output = Result<Option<FragmentData>, String>> + Send + 'static,
    {
        let (id, mut done) = {
            let mut state = self.state.lock().unwrap();
            state.sweep();
            if let Some(index) = state.entries.iter().position(|(k, _, _)| *k == key) {
                state.hits += 1;
                let entry = state.entries.remove(index);
                let data = entry.1.clone();
                state.entries.push(entry);
                return Ok(Some(data));
            }
            if state.jobs.contains_key(&key) {
                state.coalesced += 1;
                let job = state.jobs.get_mut(&key).expect("present");
                job.waiters += 1;
                (job.id, job.done.clone())
            } else {
                while !state.entries.is_empty() && state.bytes + state.reserved + LOAD_RESERVATION > LIMIT {
                    state.remove(0);
                }
                if state.bytes + state.reserved + LOAD_RESERVATION > LIMIT {
                    state.skips += 1;
                    return Ok(None);
                }
                state.reserved += LOAD_RESERVATION;
                state.loads += 1;
                state.next += 1;
                let id = state.next;
                let (sender, done) = watch::channel(None);
                let task = tokio::spawn(load(self.state.clone(), key.clone(), loader, sender));
                state.jobs.insert(
                    key.clone(),
                    Job {
                        id,
                        waiters: 1,
                        done: done.clone(),
                        task: task.abort_handle(),
                    },
                );
                (id, done)
            }
        };
        let _waiter = Waiter {
            state: self.state.clone(),
            key,
            id,
        };
        match done.wait_for(Option::is_some).await {
            Ok(outcome) => outcome.clone().expect("finished"),
            Err(_) => Err("片源已释放".into()),
        }
    }

    /// Forget a released source: cancel its loads and drop its fragments.
    pub fn release(&self, source: &str) {
        let tasks: Vec<AbortHandle> = {
            let mut state = self.state.lock().unwrap();
            while let Some(index) = state.entries.iter().position(|(k, _, _)| k.0 == source) {
                state.remove(index);
            }
            state
                .jobs
                .iter()
                .filter(|(k, _)| k.0 == source)
                .map(|(_, job)| job.task.clone())
                .collect()
        };
        for task in tasks {
            task.abort();
        }
    }

    pub fn stats(&self) -> Stats {
        let state = self.state.lock().unwrap();
        Stats {
            bytes: state.bytes,
            reserved: state.reserved,
            entries: state.entries.len(),
            inflight: state.jobs.values().filter(|job| job.done.borrow().is_none()).count(),
            hits: state.hits,
            coalesced: state.coalesced,
            loads: state.loads,
            skips: state.skips,
        }
    }
}

async fn load<F>(state: Arc<Mutex<State>>, key: Key, loader: F, sender: watch::Sender<Option<Outcome>>)
where
    F: Future<Output = Result<Option<FragmentData>, String>>,
{
    let reservation = Reservation(state.clone());
    let outcome = loader.await.map(|data| data.map(Arc::new));
    {
        let mut state = state.lock().unwrap();
        match &outcome {
            Ok(Some(data)) => {
                state.sweep();
                if let Some(index) = state.entries.iter().position(|(k, _, _)| *k == key) {
                    state.remove(index);
                }
                while state.entries.len() >= MAX_ENTRIES {
                    state.remove(0);
                }
                state.bytes += data.body.len();
                state.entries.push((key, data.clone(), Instant::now() + TTL));
            }
            Ok(None) => state.skips += 1,
            Err(_) => {}
        }
    }
    drop(reservation);
    let _ = sender.send(Some(outcome));
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    fn key(name: &str) -> Key {
        ("one".into(), sha(name), None)
    }

    fn sha(name: &str) -> [u8; 32] {
        use sha2::{Digest, Sha256};
        Sha256::digest(name.as_bytes()).into()
    }

    fn data(size: usize) -> FragmentData {
        FragmentData {
            status: StatusCode::OK,
            headers: vec![],
            body: Bytes::from(vec![7u8; size]),
        }
    }

    async fn ready(size: usize) -> Result<Option<FragmentData>, String> {
        Ok(Some(data(size)))
    }

    #[tokio::test]
    async fn concurrent_viewers_share_one_load_and_later_ones_hit() {
        let fragments = Arc::new(Fragments::default());
        let calls = Arc::new(AtomicUsize::new(0));
        let (release, wait) = tokio::sync::oneshot::channel::<()>();
        let counted = calls.clone();
        let first = {
            let fragments = fragments.clone();
            tokio::spawn(async move {
                fragments
                    .obtain(key("a"), async move {
                        counted.fetch_add(1, Ordering::SeqCst);
                        wait.await.unwrap();
                        Ok(Some(data(10)))
                    })
                    .await
            })
        };
        while fragments.stats().inflight == 0 {
            tokio::task::yield_now().await;
        }
        let second = {
            let fragments = fragments.clone();
            tokio::spawn(async move { fragments.obtain(key("a"), async { panic!("not loaded twice") }).await })
        };
        while fragments.stats().coalesced == 0 {
            tokio::task::yield_now().await;
        }
        release.send(()).unwrap();
        let (a, b) = (
            first.await.unwrap().unwrap().unwrap(),
            second.await.unwrap().unwrap().unwrap(),
        );
        assert!(Arc::ptr_eq(&a, &b));
        assert_eq!(calls.load(Ordering::SeqCst), 1);
        assert!(fragments.obtain(key("a"), ready(10)).await.unwrap().is_some());
        let stats = fragments.stats();
        assert_eq!(
            (stats.loads, stats.coalesced, stats.hits, stats.bytes, stats.reserved),
            (1, 1, 1, 10, 0)
        );
    }

    #[tokio::test]
    async fn bytes_and_reservations_never_exceed_the_limit() {
        let fragments = Fragments::default();
        for i in 0..40 {
            fragments
                .obtain(key(&i.to_string()), ready(FRAGMENT_LIMIT))
                .await
                .unwrap()
                .unwrap();
            let stats = fragments.stats();
            assert!(stats.bytes + stats.reserved <= LIMIT, "{stats:?}");
        }
        let stats = fragments.stats();
        // A load starts with at most 12 MiB kept beside its 4 MiB reservation, then adds its 2 MiB.
        assert_eq!((stats.entries, stats.bytes), (7, 7 * FRAGMENT_LIMIT));
    }

    #[tokio::test]
    async fn at_most_128_entries() {
        let fragments = Fragments::default();
        for i in 0..200 {
            fragments.obtain(key(&i.to_string()), ready(1)).await.unwrap();
        }
        assert_eq!(fragments.stats().entries, MAX_ENTRIES);
        // The oldest went first.
        assert!(
            fragments
                .obtain(key("199"), async { panic!("cached") })
                .await
                .unwrap()
                .is_some()
        );
        assert_eq!(fragments.stats().loads, 200);
    }

    #[tokio::test(start_paused = true)]
    async fn fragments_expire_after_45_seconds() {
        let fragments = Fragments::default();
        fragments.obtain(key("a"), ready(10)).await.unwrap();
        tokio::time::advance(TTL - Duration::from_secs(1)).await;
        fragments.obtain(key("a"), async { panic!("cached") }).await.unwrap();
        tokio::time::advance(TTL).await;
        fragments.obtain(key("b"), ready(1)).await.unwrap();
        assert_eq!((fragments.stats().entries, fragments.stats().bytes), (1, 1));
    }

    #[tokio::test]
    async fn uncacheable_fragments_and_errors_are_not_kept() {
        let fragments = Fragments::default();
        assert!(
            fragments
                .obtain(key("big"), async { Ok(None) })
                .await
                .unwrap()
                .is_none()
        );
        assert_eq!(
            fragments
                .obtain(key("bad"), async { Err("原站拒绝请求 HTTP 403".into()) })
                .await
                .err(),
            Some("原站拒绝请求 HTTP 403".into())
        );
        let stats = fragments.stats();
        assert_eq!((stats.entries, stats.bytes, stats.reserved, stats.skips), (0, 0, 0, 1));
    }

    #[tokio::test]
    async fn the_last_viewer_leaving_cancels_the_load() {
        let fragments = Fragments::default();
        let (dropped, gone) = tokio::sync::oneshot::channel::<()>();
        struct Signal(Option<tokio::sync::oneshot::Sender<()>>);
        impl Drop for Signal {
            fn drop(&mut self) {
                let _ = self.0.take().unwrap().send(());
            }
        }
        let signal = Signal(Some(dropped));
        let waiting = fragments.obtain(key("slow"), async move {
            let _signal = signal;
            std::future::pending::<()>().await;
            Ok(None)
        });
        assert!(tokio::time::timeout(Duration::from_millis(50), waiting).await.is_err());
        gone.await.unwrap();
        tokio::task::yield_now().await;
        let stats = fragments.stats();
        assert_eq!((stats.inflight, stats.reserved, stats.entries), (0, 0, 0));
    }

    #[tokio::test]
    async fn releasing_a_source_drops_its_fragments() {
        let fragments = Fragments::default();
        fragments.obtain(key("a"), ready(10)).await.unwrap();
        fragments
            .obtain(("two".into(), sha("a"), None), ready(5))
            .await
            .unwrap();
        fragments.release("one");
        assert_eq!((fragments.stats().entries, fragments.stats().bytes), (1, 5));
    }
}
