//! What one operating system has to provide. Everything else in the crate is shared.
//!
//! A platform module implements [`Platform`]: it lists sources and opens one as a [`Stream`] that
//! pushes [`Packet`]s into a [`Feed`] from whatever thread the audio system uses. The shared
//! supervisor asks each stream about its health, reopens it, and tells the person.
//!
//! How the three systems map onto it:
//!
//! | | Windows | macOS | Linux |
//! | --- | --- | --- | --- |
//! | who pushes | a thread that polls WASAPI | an IOProc on a dispatch queue, or the ScreenCaptureKit output queue | the PipeWire loop or PulseAudio mainloop thread |
//! | `Packet::time` | `pu64QPCPosition` | `mHostTime`, or the sample buffer's presentation time | `pw_time.now` less its delay, or arrival less the stream's latency |
//! | app id | process id | path of the app | node id |
//!
//! `Feed::push` allocates, so call it from a normal thread and not from a real-time callback.

use std::{
    ops::{Add, Sub},
    sync::{
        Arc,
        atomic::{AtomicI64, AtomicU64, Ordering},
        mpsc::{SyncSender, TrySendError},
    },
    time::Duration,
};

use crate::{CaptureError, Sources, Track};

/// Nanoseconds on the platform's monotonic clock. Both tracks of a session use the same clock.
/// Whether it runs on while the computer sleeps is up to the platform.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub(crate) struct Time(pub i64);

impl Time {
    pub fn seconds_since(self, earlier: Time) -> f64 {
        (self.0 - earlier.0) as f64 * 1e-9
    }
}

impl Add<Duration> for Time {
    type Output = Time;
    fn add(self, duration: Duration) -> Time {
        Time(self.0 + duration.as_nanos() as i64)
    }
}

impl Sub<Duration> for Time {
    type Output = Time;
    fn sub(self, duration: Duration) -> Time {
        Time(self.0 - duration.as_nanos() as i64)
    }
}

/// One source to open, by the id that [`Platform::sources`] gave it.
#[derive(Clone, Debug, PartialEq, Eq)]
pub(crate) enum Source {
    Microphone(String),
    Output(String),
    App(String),
}

/// Where a packet's time comes from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Timing {
    Device,
    /// From the moment the packet arrived.
    Guessed,
}

/// Consecutive sound at the device's own rate, already mixed to one channel.
pub(crate) struct Packet {
    /// When the first sample was heard or played.
    pub time: Time,
    pub timing: Timing,
    pub rate: u32,
    pub samples: Vec<f32>,
}

impl Packet {
    pub fn duration(&self) -> Duration {
        Duration::from_secs_f64(self.samples.len() as f64 / f64::from(self.rate))
    }
}

#[derive(Debug)]
pub(crate) enum Health {
    Live,
    /// It still runs, but opening the source again would now give a different device: the default
    /// changed, or the chosen one came back.
    Moved,
    Lost,
}

/// An open source. Dropping it closes the device and ends its pushes.
pub(crate) trait Stream {
    /// The device or app it really records, for the person to read.
    fn name(&self) -> String;
    /// Asked about four times a second.
    fn health(&mut self) -> Health;
}

pub(crate) trait Platform: Send + Sync + 'static {
    fn clock(&self) -> fn() -> Time;
    fn sources(&self) -> Result<Sources, CaptureError>;
    /// Called on the thread that keeps and drops the stream. When a chosen device is gone it opens
    /// the default one, and reports `Moved` once the chosen one is back. When the person was never
    /// asked for permission, this is what makes the system ask.
    fn open(&self, source: &Source, feed: Feed) -> Result<Box<dyn Stream>, CaptureError>;
}

/// A packet this much later than the end of the last one follows a hole, and is not just jitter.
/// Audio systems lose sound in periods of about 10 ms, so one lost period has to be seen.
pub(crate) const HOLE: Duration = Duration::from_millis(5);

/// Audio waiting for the writer at most this long before some is dropped, at 10 ms a packet.
pub(crate) const QUEUED_PACKETS: usize = 4096;

/// The longest a device may hold audio back before `push`. A time further off is a broken clock.
const PLAUSIBLE_DELAY: f64 = 1.5;

/// Where a stream puts its audio. It never waits: when the writer is too far behind, the packet is
/// dropped and its length counted.
#[derive(Clone)]
pub(crate) struct Feed {
    track: Track,
    clock: fn() -> Time,
    queue: SyncSender<(Track, Packet)>,
    lost: Arc<Lost>,
    last_push: Arc<AtomicI64>,
}

/// Audio that existed and could not be kept, over both tracks.
#[derive(Default)]
pub(crate) struct Lost(AtomicU64);

impl Lost {
    pub fn add(&self, duration: Duration) {
        self.0
            .fetch_add(duration.as_nanos() as u64, Ordering::Relaxed);
    }

    pub fn clear(&self) {
        self.0.store(0, Ordering::Relaxed);
    }

    pub fn ms(&self) -> u64 {
        self.0.load(Ordering::Relaxed) / 1_000_000
    }
}

impl Feed {
    pub fn new(
        track: Track,
        clock: fn() -> Time,
        queue: SyncSender<(Track, Packet)>,
        lost: Arc<Lost>,
    ) -> Self {
        let last_push = Arc::new(AtomicI64::new(clock().0));
        Self {
            track,
            clock,
            queue,
            lost,
            last_push,
        }
    }

    /// `time` is when the first sample was heard. From one packet to the next it must agree with
    /// the number of samples to well within [`HOLE`], or the sound is torn.
    /// Pass `None` when the device does not know the time that well.
    pub fn push(&self, time: Option<Time>, rate: u32, samples: Vec<f32>) {
        if samples.is_empty() {
            return;
        }
        let now = (self.clock)();
        self.last_push.store(now.0, Ordering::Relaxed);
        let mut packet = Packet {
            time: now,
            timing: Timing::Guessed,
            rate,
            samples,
        };
        let arrived = now - packet.duration();
        packet.time = arrived;
        if let Some(time) = time
            && arrived.seconds_since(time).abs() < PLAUSIBLE_DELAY
        {
            packet.time = time;
            packet.timing = Timing::Device;
        }
        if let Err(TrySendError::Full((_, packet))) = self.queue.try_send((self.track, packet)) {
            self.lost.add(packet.duration());
        }
    }

    /// Audio went missing before it reached us. Only the platform can tell this from a pause.
    pub fn report_lost(&self, duration: Duration) {
        self.lost.add(duration);
    }

    /// The same feed for a source that is opened again, with its silence counted from now.
    pub fn reopened(&self) -> Self {
        self.last_push.store((self.clock)().0, Ordering::Relaxed);
        self.clone()
    }

    pub fn since_last_push(&self) -> Duration {
        let elapsed = (self.clock)().0 - self.last_push.load(Ordering::Relaxed);
        Duration::from_nanos(elapsed.max(0) as u64)
    }
}
