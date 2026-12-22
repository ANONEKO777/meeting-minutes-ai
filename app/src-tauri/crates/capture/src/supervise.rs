//! Keeps one source open for the whole recording. A lost device leaves silence, never an end.

use std::{
    sync::{
        Arc,
        mpsc::{Receiver, RecvTimeoutError, SyncSender},
    },
    time::Duration,
};

use crate::{
    CaptureError, Event, Track,
    platform::{Feed, Health, Platform, Source, Stream},
    session::Events,
};

const CHECK_EVERY: Duration = Duration::from_millis(250);
/// A microphone always delivers, even in a silent room. One that stops has failed without saying so.
const DEAD_MICROPHONE: Duration = Duration::from_secs(3);
/// After sleep a device may look alive and deliver nothing, so it is opened again.
const STOOD_STILL: Duration = Duration::from_secs(5);

enum Connection {
    Open(Box<dyn Stream>),
    Lost,
}

pub(crate) struct Supervisor {
    pub platform: Arc<dyn Platform>,
    pub source: Source,
    pub track: Track,
    pub feed: Feed,
    pub events: Events,
}

impl Supervisor {
    /// Runs until the other end of `stop` is dropped. The first result goes to `opened`, and a
    /// source that cannot be opened at the start ends it.
    pub fn run(self, stop: &Receiver<()>, opened: &SyncSender<Result<(), CaptureError>>) {
        let mut connection = match self.open() {
            Ok(stream) => {
                let _ = opened.send(Ok(()));
                Connection::Open(stream)
            }
            Err(error) => {
                let _ = opened.send(Err(error));
                return;
            }
        };
        let clock = self.platform.clock();
        let mut checked = clock();
        while stop.recv_timeout(CHECK_EVERY) == Err(RecvTimeoutError::Timeout) {
            let stood_still = clock().seconds_since(checked) > STOOD_STILL.as_secs_f64();
            connection = self.check(connection, stood_still);
            checked = clock();
        }
    }

    fn check(&self, connection: Connection, stood_still: bool) -> Connection {
        let reopen = match connection {
            Connection::Open(mut stream) => match stream.health() {
                Health::Live if !stood_still && !self.microphone_died() => {
                    return Connection::Open(stream);
                }
                Health::Live | Health::Moved => {
                    // Two open streams would both write to this track.
                    drop(stream);
                    self.open()
                }
                Health::Lost => {
                    self.events.add(Event::Lost { track: self.track });
                    return Connection::Lost;
                }
            },
            Connection::Lost => match self.open() {
                Ok(stream) => Ok(stream),
                Err(_) => return Connection::Lost,
            },
        };
        match reopen {
            Ok(stream) => {
                self.events.add(Event::Connected {
                    track: self.track,
                    name: stream.name(),
                });
                Connection::Open(stream)
            }
            Err(_) => {
                self.events.add(Event::Lost { track: self.track });
                Connection::Lost
            }
        }
    }

    fn open(&self) -> Result<Box<dyn Stream>, CaptureError> {
        let feed = self.feed.reopened();
        self.platform.open(&self.source, feed)
    }

    fn microphone_died(&self) -> bool {
        matches!(self.source, Source::Microphone(_))
            && self.feed.since_last_push() > DEAD_MICROPHONE
    }
}
