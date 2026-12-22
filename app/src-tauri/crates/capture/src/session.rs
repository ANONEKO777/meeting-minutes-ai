//! The life of one recording: open the sources, write until told to stop, close the files.

use std::{
    path::PathBuf,
    sync::{
        Arc, Mutex, OnceLock,
        atomic::{AtomicU32, Ordering},
        mpsc::{self, Receiver, RecvTimeoutError, Sender},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};

use crate::{
    CaptureError, Track,
    platform::{Feed, Lost, Packet, Platform, QUEUED_PACKETS, Source, Time},
    recorder::Recorder,
    supervise::Supervisor,
};

/// Long enough for the person to answer a permission question.
const OPEN_TIMEOUT: Duration = Duration::from_secs(60);
/// A driver that hangs while closing must not keep the recording open.
const CLOSE_TIMEOUT: Duration = Duration::from_secs(2);
const WRITE_EVERY: Duration = Duration::from_millis(100);
const INTERRUPTED: Duration = Duration::from_secs(5);

/// What to record, and where. The JSON form is the argument of the shell's `start_capture`.
#[derive(Clone, Debug, Deserialize)]
pub struct Config {
    /// An existing folder without a recording in it.
    pub folder: PathBuf,
    /// An id from [`Sources::microphones`](crate::Sources::microphones), or `None` to write silence.
    pub microphone: Option<String>,
    pub system: Option<SystemSource>,
}

/// Where the others' voices come from.
#[derive(Clone, Debug, Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum SystemSource {
    /// Everything one output device plays.
    Output { id: String },
    /// Only what one app plays, with all its processes.
    App { id: String },
}

/// The loudest sample of each track in the newest tenth of a second, from 0 to 1, linear.
#[derive(Clone, Copy, Debug, Default, PartialEq, Serialize)]
pub struct Levels {
    pub mic: f32,
    pub system: f32,
}

/// Something the person should know while the recording goes on.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Event {
    /// The source is gone. Its track is silent until it is back.
    Lost { track: Track },
    /// The recording started with this device or app, moved to it, or has it back. The chosen
    /// device is not always the one: while it is unplugged the default one is used.
    Connected { track: Track, name: String },
    /// The computer slept or stood still. That stretch is silent on both tracks.
    Interrupted { ms: u64 },
    /// The recording ended by itself. [`Session::stop`] says why.
    Stopped,
}

#[derive(Debug)]
pub struct Summary {
    pub duration_ms: u64,
    /// Audio that existed and was lost, added up over both tracks. The time a device was gone is
    /// not in it, because nothing is known about that time; [`Event::Lost`] reports it.
    pub dropped_ms: u64,
    /// Why the recording ended before `stop`. What was written until then is kept.
    pub failure: Option<CaptureError>,
}

/// A recording that is going on. Dropping it stops it as [`Session::stop`] does.
pub struct Session {
    clock: fn() -> Time,
    stop: Arc<OnceLock<Time>>,
    levels: Arc<[AtomicU32; 2]>,
    events: Events,
    writer: Option<JoinHandle<Summary>>,
    #[cfg(all(test, windows))]
    pub(crate) origin: Time,
}

#[derive(Clone, Default)]
pub(crate) struct Events(Arc<Mutex<Vec<Event>>>);

impl Events {
    pub fn add(&self, event: Event) {
        self.lock().push(event);
    }

    fn take(&self) -> Vec<Event> {
        std::mem::take(&mut *self.lock())
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Vec<Event>> {
        self.0
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
    }
}

impl Session {
    pub fn levels(&self) -> Levels {
        let [mic, system] = &*self.levels;
        Levels {
            mic: f32::from_bits(mic.load(Ordering::Relaxed)),
            system: f32::from_bits(system.load(Ordering::Relaxed)),
        }
    }

    /// The events since the last call, oldest first.
    pub fn events(&self) -> Vec<Event> {
        self.events.take()
    }

    /// Releases the devices, writes what is left and closes the files. Takes up to about two
    /// seconds.
    pub fn stop(mut self) -> Summary {
        self.finish().expect("the writer runs until the first stop")
    }

    fn finish(&mut self) -> Option<Summary> {
        let writer = self.writer.take()?;
        let _ = self.stop.set((self.clock)());
        Some(writer.join().unwrap_or_else(|_| Summary {
            duration_ms: 0,
            dropped_ms: 0,
            failure: Some(CaptureError::Device("the writer panicked".into())),
        }))
    }
}

impl Drop for Session {
    fn drop(&mut self) {
        self.finish();
    }
}

pub(crate) fn start(platform: Arc<dyn Platform>, config: Config) -> Result<Session, CaptureError> {
    let microphone = config.microphone.map(Source::Microphone);
    let system = config.system.map(|system| match system {
        SystemSource::Output { id } => Source::Output(id),
        SystemSource::App { id } => Source::App(id),
    });
    start_tracks(platform, config.folder, [microphone, system])
}

pub(crate) fn start_tracks(
    platform: Arc<dyn Platform>,
    folder: PathBuf,
    sources: [Option<Source>; 2],
) -> Result<Session, CaptureError> {
    let recorded = [sources[0].is_some(), sources[1].is_some()];
    if recorded == [false, false] {
        return Err(CaptureError::NothingSelected);
    }
    let clock = platform.clock();
    let lost = Arc::new(Lost::default());
    let events = Events::default();
    let (queue, packets) = mpsc::sync_channel(QUEUED_PACKETS);
    let (opened, results) = mpsc::sync_channel(2);
    let mut keep_open = Vec::new();

    for (track, source) in [Track::Mic, Track::System].into_iter().zip(sources) {
        let Some(source) = source else { continue };
        let supervisor = Supervisor {
            platform: platform.clone(),
            source,
            track,
            feed: Feed::new(track, clock, queue.clone(), lost.clone()),
            events: events.clone(),
        };
        let (keep, stop) = mpsc::channel();
        keep_open.push(keep);
        let opened = opened.clone();
        spawn("capture-source", move || supervisor.run(&stop, &opened))?;
    }
    drop((queue, opened));
    let deadline = Instant::now() + OPEN_TIMEOUT;
    for _ in &keep_open {
        results
            .recv_timeout(deadline.saturating_duration_since(Instant::now()))
            .map_err(|_| CaptureError::TimedOut)??;
    }

    // What came in while the last source was still opening lies before the recording.
    packets.try_iter().for_each(drop);
    lost.clear();
    let origin = clock();
    let recorder = Recorder::create(&folder, recorded, origin, lost)?;
    let stop = Arc::new(OnceLock::new());
    let levels = Arc::new([AtomicU32::new(0), AtomicU32::new(0)]);
    let writer = Writer {
        clock,
        recorder,
        packets,
        keep_open,
        stop: stop.clone(),
        levels: levels.clone(),
        events: events.clone(),
    };
    let writer = spawn("capture-writer", move || writer.run())?;
    Ok(Session {
        clock,
        stop,
        levels,
        events,
        writer: Some(writer),
        #[cfg(all(test, windows))]
        origin,
    })
}

fn spawn<T: Send + 'static>(
    name: &str,
    body: impl FnOnce() -> T + Send + 'static,
) -> Result<JoinHandle<T>, CaptureError> {
    thread::Builder::new()
        .name(name.into())
        .spawn(body)
        .map_err(|error| CaptureError::Device(error.to_string()))
}

struct Writer {
    clock: fn() -> Time,
    recorder: Recorder,
    packets: Receiver<(Track, Packet)>,
    /// Dropping these releases the devices.
    keep_open: Vec<Sender<()>>,
    stop: Arc<OnceLock<Time>>,
    levels: Arc<[AtomicU32; 2]>,
    events: Events,
}

impl Writer {
    fn run(mut self) -> Summary {
        let mut last = (self.clock)();
        loop {
            if let Some(&end) = self.stop.get() {
                self.keep_open.clear();
                self.receive(CLOSE_TIMEOUT);
                return self.recorder.finish(end, None);
            }
            self.receive(WRITE_EVERY);
            let now = (self.clock)();
            let elapsed = now.seconds_since(last);
            if elapsed > INTERRUPTED.as_secs_f64() {
                self.events.add(Event::Interrupted {
                    ms: (elapsed * 1000.0) as u64,
                });
            }
            last = now;
            match self.recorder.advance(now) {
                Ok(levels) => self.show(levels),
                Err(failure) => {
                    self.keep_open.clear();
                    self.show(Levels::default());
                    let summary = self.recorder.finish(now, Some(failure));
                    self.events.add(Event::Stopped);
                    return summary;
                }
            }
        }
    }

    /// Takes packets for `duration`, or until every source is closed.
    fn receive(&mut self, duration: Duration) {
        let until = Instant::now() + duration;
        loop {
            match self
                .packets
                .recv_timeout(until.saturating_duration_since(Instant::now()))
            {
                Ok((track, packet)) => self.recorder.accept(track, &packet),
                // Only a stop closes every source, so returning early is not a busy loop.
                Err(RecvTimeoutError::Timeout | RecvTimeoutError::Disconnected) => return,
            }
        }
    }

    fn show(&self, levels: Levels) {
        self.levels[0].store(levels.mic.to_bits(), Ordering::Relaxed);
        self.levels[1].store(levels.system.to_bits(), Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use std::{
        fs,
        path::Path,
        sync::atomic::{AtomicBool, AtomicUsize},
    };

    use super::*;
    use crate::{
        Sources,
        platform::{Health, Stream},
    };

    fn now() -> Time {
        static START: OnceLock<Instant> = OnceLock::new();
        Time(START.get_or_init(Instant::now).elapsed().as_nanos() as i64)
    }

    /// One device that can be unplugged. It plays a constant value from its own thread.
    #[derive(Clone, Default)]
    struct Fake(Arc<FakeState>);

    #[derive(Default)]
    struct FakeState {
        unplugged: AtomicBool,
        moved: AtomicBool,
        mute: AtomicBool,
        opened: AtomicUsize,
        open_now: Arc<AtomicUsize>,
    }

    struct FakeStream {
        device: Fake,
        closed: Arc<AtomicBool>,
        thread: Option<JoinHandle<()>>,
    }

    impl Platform for Fake {
        fn clock(&self) -> fn() -> Time {
            now
        }

        fn sources(&self) -> Result<Sources, CaptureError> {
            Err(CaptureError::Unsupported)
        }

        fn open(&self, _: &Source, feed: Feed) -> Result<Box<dyn Stream>, CaptureError> {
            if self.0.unplugged.load(Ordering::SeqCst) {
                return Err(CaptureError::SourceMissing);
            }
            assert_eq!(self.0.open_now.fetch_add(1, Ordering::SeqCst), 0);
            self.0.opened.fetch_add(1, Ordering::SeqCst);
            self.0.mute.store(false, Ordering::SeqCst);
            let closed = Arc::new(AtomicBool::new(false));
            let (device, thread_closed) = (self.clone(), closed.clone());
            let thread = thread::spawn(move || {
                let mut time = now();
                while !thread_closed.load(Ordering::SeqCst) {
                    while time < now() - Duration::from_millis(10) {
                        let gone = &device.0;
                        if !gone.unplugged.load(Ordering::SeqCst)
                            && !gone.mute.load(Ordering::SeqCst)
                        {
                            feed.push(Some(time), 48_000, vec![0.5; 480]);
                        }
                        time = time + Duration::from_millis(10);
                    }
                    thread::sleep(Duration::from_millis(5));
                }
            });
            Ok(Box::new(FakeStream {
                device: self.clone(),
                closed,
                thread: Some(thread),
            }))
        }
    }

    impl Stream for FakeStream {
        fn name(&self) -> String {
            "fake".into()
        }

        fn health(&mut self) -> Health {
            if self.device.0.unplugged.load(Ordering::SeqCst) {
                Health::Lost
            } else if self.device.0.moved.swap(false, Ordering::SeqCst) {
                Health::Moved
            } else {
                Health::Live
            }
        }
    }

    impl Drop for FakeStream {
        fn drop(&mut self) {
            self.closed.store(true, Ordering::SeqCst);
            self.thread.take().unwrap().join().unwrap();
            self.device.0.open_now.fetch_sub(1, Ordering::SeqCst);
        }
    }

    fn microphone(folder: &Path) -> Config {
        Config {
            folder: folder.to_owned(),
            microphone: Some(crate::DEFAULT_DEVICE.into()),
            system: None,
        }
    }

    fn wait_for(session: &Session, wanted: &Event) {
        let deadline = Instant::now() + Duration::from_secs(10);
        while !session.events().contains(wanted) {
            assert!(Instant::now() < deadline, "no {wanted:?}");
            thread::sleep(Duration::from_millis(20));
        }
    }

    fn connected() -> Event {
        Event::Connected {
            track: Track::Mic,
            name: "fake".into(),
        }
    }

    fn samples(folder: &Path, track: Track) -> Vec<i16> {
        let bytes = fs::read(folder.join(track.file_name())).unwrap();
        bytes
            .as_chunks()
            .0
            .iter()
            .map(|pair| i16::from_le_bytes(*pair))
            .collect()
    }

    #[test]
    fn an_unplugged_device_leaves_silence_and_comes_back() {
        let folder = tempfile::tempdir().unwrap();
        let fake = Fake::default();
        let started = Instant::now();
        let session = start(Arc::new(fake.clone()), microphone(folder.path())).unwrap();
        wait_for(&session, &connected());
        thread::sleep(Duration::from_millis(600));
        assert!((session.levels().mic - 0.5).abs() < 0.05);

        fake.0.unplugged.store(true, Ordering::SeqCst);
        wait_for(&session, &Event::Lost { track: Track::Mic });
        // The recorder writes the last of the sound about 600 ms after it ended.
        thread::sleep(Duration::from_millis(1200));
        assert_eq!(session.levels().mic, 0.0);
        fake.0.unplugged.store(false, Ordering::SeqCst);
        wait_for(&session, &connected());
        thread::sleep(Duration::from_millis(500));

        let summary = session.stop();
        assert!(summary.failure.is_none());
        assert_eq!(fake.0.open_now.load(Ordering::SeqCst), 0);
        assert!(started.elapsed().as_millis() as u64 >= summary.duration_ms);
        let mic = samples(folder.path(), Track::Mic);
        assert_eq!(mic.len(), samples(folder.path(), Track::System).len());
        assert_eq!(mic.len() as u64 / 16, summary.duration_ms);
        let silence = mic.iter().filter(|x| **x == 0).count() / 16;
        assert!((1200..2400).contains(&silence), "{silence} ms");
        assert!(mic[mic.len() - 3200] > 16_000);
    }

    #[test]
    fn a_changed_default_device_is_followed() {
        let folder = tempfile::tempdir().unwrap();
        let fake = Fake::default();
        let session = start(Arc::new(fake.clone()), microphone(folder.path())).unwrap();
        wait_for(&session, &connected());
        fake.0.moved.store(true, Ordering::SeqCst);
        wait_for(&session, &connected());
        session.stop();
        assert_eq!(fake.0.opened.load(Ordering::SeqCst), 2);
    }

    #[test]
    fn a_microphone_that_goes_quiet_without_an_error_is_opened_again() {
        let folder = tempfile::tempdir().unwrap();
        let fake = Fake::default();
        let session = start(Arc::new(fake.clone()), microphone(folder.path())).unwrap();
        wait_for(&session, &connected());
        fake.0.mute.store(true, Ordering::SeqCst);
        wait_for(&session, &Event::Lost { track: Track::Mic });
        wait_for(&session, &connected());
        session.stop();
    }

    #[test]
    fn a_missing_source_fails_the_start_and_leaves_no_files() {
        let folder = tempfile::tempdir().unwrap();
        let fake = Fake::default();
        fake.0.unplugged.store(true, Ordering::SeqCst);
        let error = start(Arc::new(fake), microphone(folder.path()))
            .err()
            .unwrap();
        assert_eq!(error.code(), "capture_source_missing");
        assert_eq!(fs::read_dir(folder.path()).unwrap().count(), 0);
    }

    #[test]
    fn dropping_a_session_closes_the_recording() {
        let folder = tempfile::tempdir().unwrap();
        let fake = Fake::default();
        drop(start(Arc::new(fake.clone()), microphone(folder.path())).unwrap());
        assert_eq!(fake.0.open_now.load(Ordering::SeqCst), 0);
        let status = fs::read_to_string(folder.path().join("recording.json")).unwrap();
        assert!(status.contains(r#""state":"stopped""#));
    }

    #[test]
    fn the_config_reads_the_commands_json() {
        let config: Config = serde_json::from_str(
            r#"{"folder":"f","microphone":null,"system":{"kind":"app","id":"42"}}"#,
        )
        .unwrap();
        assert!(config.microphone.is_none());
        assert!(matches!(config.system, Some(SystemSource::App { id }) if id == "42"));
    }
}
