//! The open source of one track. A thread of its own reads the connection.

use std::{
    net::Shutdown,
    os::unix::net::UnixStream,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

use super::{
    catalog::{Catalog, Endpoints},
    connection::{Connection, Message},
    now,
    tap::{Recorded, Tap},
};
use crate::{
    CaptureError, SAMPLE_RATE,
    align::Aligner,
    platform::{Feed, Health, Packet, Source, Stream, Time, Timing},
};

/// The streams of an app are added up this long after they were heard, so that all have arrived.
const MIX_AFTER: Duration = Duration::from_millis(300);
const MIX_EVERY: Duration = Duration::from_millis(50);
/// An app that only starts its next video may leave the server for a moment.
const APP_GONE_AFTER: Duration = Duration::from_secs(3);

pub(super) struct LinuxStream {
    name: String,
    moved: Arc<AtomicBool>,
    connection: UnixStream,
    /// It ends when the source is lost.
    thread: Option<JoinHandle<()>>,
}

impl Stream for LinuxStream {
    fn name(&self) -> String {
        self.name.clone()
    }

    fn health(&mut self) -> Health {
        if self.thread.as_ref().is_none_or(JoinHandle::is_finished) {
            Health::Lost
        } else if self.moved.load(Ordering::Relaxed) {
            Health::Moved
        } else {
            Health::Live
        }
    }
}

impl Drop for LinuxStream {
    fn drop(&mut self) {
        let _ = self.connection.shutdown(Shutdown::Both);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

/// What a track records.
enum Target {
    Device {
        chosen: Source,
        /// The one that is recorded, which is the default one while the chosen one is gone.
        id: String,
        tap: Tap,
    },
    App {
        app: String,
        mix: Mix,
        gone_since: Option<Instant>,
    },
}

pub(super) fn open(source: &Source, feed: Feed) -> Result<LinuxStream, CaptureError> {
    let mut connection = Connection::open()?;
    // Watching first, so that no change after the catalog was read goes unseen.
    connection.watch()?;
    let catalog = Catalog::load(&mut connection)?;
    let (name, target) = Target::open(source, &catalog, &mut connection)?;
    let moved = Arc::new(AtomicBool::new(false));
    let handle = connection.handle()?;
    let recording = Recording {
        connection,
        target,
        feed,
        moved: moved.clone(),
    };
    let thread = thread::Builder::new()
        .name("capture-pulse".into())
        .spawn(move || recording.record())
        .map_err(|error| CaptureError::Device(error.to_string()))?;
    Ok(LinuxStream {
        name,
        moved,
        connection: handle,
        thread: Some(thread),
    })
}

impl Target {
    fn open(
        source: &Source,
        catalog: &Catalog,
        connection: &mut Connection,
    ) -> Result<(String, Self), CaptureError> {
        if let Source::App(app) = source {
            if !catalog.is_running(app) {
                return Err(CaptureError::SourceMissing);
            }
            let mut mix = Mix::new(now());
            let opened = mix.follow(&catalog.of_app(app), connection);
            if mix.voices.is_empty() {
                opened?;
            }
            let target = Self::App {
                app: app.clone(),
                mix,
                gone_since: None,
            };
            return Ok((catalog.app_name(app), target));
        }
        let (endpoints, chosen) = endpoints(catalog, source).ok_or(CaptureError::SourceMissing)?;
        let endpoint = endpoints.find(chosen).ok_or(CaptureError::SourceMissing)?;
        let recorded = Recorded::Source {
            name: &endpoint.source,
            playback: matches!(source, Source::Output(_)),
        };
        let target = Self::Device {
            chosen: source.clone(),
            id: endpoint.id.clone(),
            tap: Tap::open(connection, &recorded)?,
        };
        Ok((endpoint.name.clone(), target))
    }

    fn taps(&mut self) -> impl Iterator<Item = &mut Tap> {
        let (device, voices) = match self {
            Self::Device { tap, .. } => (Some(tap), None),
            Self::App { mix, .. } => (None, Some(mix.voices.iter_mut().map(|v| &mut v.tap))),
        };
        device.into_iter().chain(voices.into_iter().flatten())
    }
}

fn endpoints<'a>(catalog: &'a Catalog, source: &'a Source) -> Option<(&'a Endpoints, &'a str)> {
    match source {
        Source::Microphone(id) => Some((&catalog.microphones, id)),
        Source::Output(id) => Some((&catalog.outputs, id)),
        Source::App(_) => None,
    }
}

struct Recording {
    connection: Connection,
    target: Target,
    feed: Feed,
    moved: Arc<AtomicBool>,
}

impl Recording {
    fn record(mut self) {
        // The error only says how the source was lost, and the person is told that it was.
        let _ = self.run();
        if let Target::App { mix, .. } = &mut self.target
            && let Some(rest) = mix.take_until(now())
        {
            self.feed.push(Some(rest.time), rest.rate, rest.samples);
        }
    }

    /// Returns when the source is lost, and fails when the connection is.
    fn run(&mut self) -> Result<(), CaptureError> {
        loop {
            match self.connection.next(Instant::now() + MIX_EVERY)? {
                Some(Message::Sound { channel, bytes }) => {
                    if let Some(tap) = self.target.taps().find(|tap| tap.channel == channel) {
                        tap.hear(&bytes, &mut self.connection)?;
                    }
                }
                Some(Message::Answer {
                    sequence,
                    body: Ok(body),
                    at,
                }) => self.place(sequence, &body, at)?,
                Some(Message::Ended { channel }) => {
                    let Target::App { mix, .. } = &mut self.target else {
                        return Ok(());
                    };
                    mix.end(|voice| voice.tap.channel == channel);
                    // PulseAudio also ends the recording when the app's stream changes its device.
                    self.follow()?;
                }
                Some(Message::Changed) => {
                    if !self.follow()? {
                        return Ok(());
                    }
                }
                Some(Message::Answer { body: Err(_), .. }) | None => {}
            }
            if let Target::App {
                mix, gone_since, ..
            } = &mut self.target
            {
                if gone_since.is_some_and(|since| since.elapsed() > APP_GONE_AFTER) {
                    return Ok(());
                }
                if let Some(packet) = mix.take_until(now() - MIX_AFTER) {
                    self.feed
                        .push(Some(packet.time), packet.rate, packet.samples);
                }
            }
        }
    }

    /// Uses the answer to a tap's question to say when its sound was heard.
    fn place(&mut self, sequence: u32, body: &[u8], at: Time) -> Result<(), CaptureError> {
        match &mut self.target {
            Target::Device { tap, .. } if tap.waits_for(sequence) => {
                if let Some(packet) = tap.timed(&self.connection.read(body)?, at) {
                    self.feed
                        .push(Some(packet.time), packet.rate, packet.samples);
                }
            }
            Target::App { mix, .. } => {
                let asked = |voice: &&mut Voice| voice.tap.waits_for(sequence);
                if let Some(voice) = mix.voices.iter_mut().find(asked)
                    && let Some(packet) = voice.tap.timed(&self.connection.read(body)?, at)
                {
                    let late = voice.sound.push(&packet) as f64 / f64::from(SAMPLE_RATE);
                    self.feed.report_lost(Duration::from_secs_f64(late));
                }
            }
            Target::Device { .. } => {}
        }
        Ok(())
    }

    /// Compares with what the server has now. `false` when the recorded device is gone.
    fn follow(&mut self) -> Result<bool, CaptureError> {
        let catalog = Catalog::load(&mut self.connection)?;
        match &mut self.target {
            Target::Device { chosen, id, .. } => {
                let Some((endpoints, chosen)) = endpoints(&catalog, chosen) else {
                    return Ok(false);
                };
                let now_best = endpoints.find(chosen).map(|endpoint| &endpoint.id);
                self.moved
                    .store(now_best.is_some_and(|best| best != id), Ordering::Relaxed);
                Ok(endpoints.all.iter().any(|endpoint| endpoint.id == *id))
            }
            Target::App {
                app,
                mix,
                gone_since,
            } => {
                *gone_since = match catalog.is_running(app) {
                    true => None,
                    false => gone_since.or_else(|| Some(Instant::now())),
                };
                // A stream that ends or changes its device right now cannot be opened. If it goes
                // on, the server reports another change.
                let _ = mix.follow(&catalog.of_app(app), &mut self.connection);
                Ok(true)
            }
        }
    }
}

/// The streams of one app, added up on a time line of their own.
struct Mix {
    origin: Time,
    taken: u64,
    voices: Vec<Voice>,
}

struct Voice {
    input: u32,
    tap: Tap,
    sound: Aligner,
    /// Where on the mix's time line sample 0 of `sound` lies.
    first: u64,
    ended: bool,
}

impl Mix {
    fn new(origin: Time) -> Self {
        Self {
            origin,
            taken: 0,
            voices: Vec::new(),
        }
    }

    /// Records exactly the streams in `inputs`. Tries all and then returns the last failure.
    fn follow(&mut self, inputs: &[u32], connection: &mut Connection) -> Result<(), CaptureError> {
        self.end(|voice| !inputs.contains(&voice.input));
        let mut result = Ok(());
        for &input in inputs {
            if self.voices.iter().any(|v| v.input == input && !v.ended) {
                continue;
            }
            match Tap::open(connection, &Recorded::Input(input)) {
                Ok(tap) => self.voices.push(Voice {
                    input,
                    tap,
                    sound: Aligner::new(self.time_of(self.taken)),
                    first: self.taken,
                    ended: false,
                }),
                Err(error) => result = Err(error),
            }
        }
        result
    }

    fn end(&mut self, which: impl Fn(&Voice) -> bool) {
        for voice in self.voices.iter_mut().filter(|voice| which(voice)) {
            voice.ended = true;
        }
    }

    fn take_until(&mut self, end: Time) -> Option<Packet> {
        let ready = end.seconds_since(self.time_of(self.taken));
        if ready < MIX_EVERY.as_secs_f64() {
            return None;
        }
        let time = self.time_of(self.taken);
        let count = (ready * f64::from(SAMPLE_RATE)) as usize;
        let mut samples = vec![0.0; count];
        for voice in &mut self.voices {
            for (sum, sample) in samples.iter_mut().zip(voice.sound.take(count)) {
                *sum += sample;
            }
        }
        self.taken += count as u64;
        let taken = self.taken;
        self.voices
            .retain(|voice| !voice.ended || voice.first + voice.sound.placed() > taken);
        Some(Packet {
            time,
            timing: Timing::Device,
            rate: SAMPLE_RATE,
            samples,
        })
    }

    fn time_of(&self, sample: u64) -> Time {
        self.origin + Duration::from_secs_f64(sample as f64 / f64::from(SAMPLE_RATE))
    }
}
