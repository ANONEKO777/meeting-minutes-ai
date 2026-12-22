//! Connects the `capture` crate to the recording commands. Not declared until that crate is here.

use std::sync::mpsc::{channel, Receiver, RecvTimeoutError, Sender};
use std::thread::JoinHandle;
use std::time::Duration;

use super::{
    Access, App, Capture, Device, Levels, News, Notice, Request, Session, Sources, Stopped, System,
    Tell, Track,
};
use crate::failure::Failure;

const LEVELS_EVERY: Duration = Duration::from_millis(100);

pub struct Engine;

struct Recording {
    end: Sender<()>,
    thread: JoinHandle<Stopped>,
}

impl Capture for Engine {
    fn sources(&self) -> Result<Sources, Failure> {
        let listed = capture::list_sources()?;
        let devices = |list: Vec<capture::Device>| {
            list.into_iter()
                .map(|capture::Device { id, name }| Device { id, name })
                .collect()
        };
        Ok(Sources {
            microphone_access: listed.microphone_access.into(),
            output_access: listed.output_access.into(),
            app_access: listed.app_access.into(),
            microphones: devices(listed.microphones),
            outputs: devices(listed.outputs),
            apps: listed
                .apps
                .into_iter()
                .map(|capture::App { id, name, playing }| App { id, name, playing })
                .collect(),
        })
    }

    fn start(&self, request: Request, tell: Tell) -> Result<Box<dyn Session>, Failure> {
        let session = capture::start(capture::Config {
            folder: request.folder,
            microphone: request.microphone,
            system: request.system.map(|system| match system {
                System::Output { id } => capture::SystemSource::Output { id },
                System::App { id } => capture::SystemSource::App { id },
            }),
        })?;
        let (end, ended) = channel();
        let thread = std::thread::spawn(move || follow(session, &ended, &tell));
        Ok(Box::new(Recording { end, thread }))
    }
}

/// Tells the levels until the recording is stopped or ends by itself. The reason of an early end is
/// told at once, and again with the answer to `stop`.
fn follow(session: capture::Session, ended: &Receiver<()>, tell: &Tell) -> Stopped {
    while ended.recv_timeout(LEVELS_EVERY) == Err(RecvTimeoutError::Timeout) {
        let capture::Levels { mic, system } = session.levels();
        tell(News::Levels(Levels { mic, system }));
        let mut over = false;
        for event in session.events() {
            match event {
                capture::Event::Lost { track } => tell(News::Notice(Notice::Lost {
                    track: track.into(),
                })),
                capture::Event::Connected { track, name } => {
                    tell(News::Notice(Notice::Connected {
                        track: track.into(),
                        name,
                    }))
                }
                capture::Event::Interrupted { ms } => {
                    tell(News::Notice(Notice::Interrupted { ms }))
                }
                capture::Event::Stopped => over = true,
            }
        }
        if over {
            let stopped = Stopped::from(session.stop());
            if let Some(problem) = stopped.problem.clone() {
                tell(News::Failed(problem));
            }
            let _ = ended.recv();
            return stopped;
        }
    }
    session.stop().into()
}

impl Session for Recording {
    fn stop(self: Box<Self>) -> Stopped {
        drop(self.end);
        self.thread.join().unwrap_or_else(|_| Stopped {
            duration_ms: 0,
            dropped_ms: 0,
            problem: Some(Failure::new(
                "shell.crashed",
                "錄音時 App 發生錯誤。已經錄到的內容會保留。",
            )),
        })
    }
}

impl From<capture::Summary> for Stopped {
    fn from(summary: capture::Summary) -> Stopped {
        Stopped {
            duration_ms: summary.duration_ms,
            dropped_ms: summary.dropped_ms,
            problem: summary.failure.map(Failure::from),
        }
    }
}

impl From<capture::CaptureError> for Failure {
    fn from(error: capture::CaptureError) -> Failure {
        Failure::new(error.code(), error.to_string())
    }
}

impl From<capture::Track> for Track {
    fn from(track: capture::Track) -> Track {
        match track {
            capture::Track::Mic => Track::Mic,
            capture::Track::System => Track::System,
        }
    }
}

impl From<capture::Access> for Access {
    fn from(access: capture::Access) -> Access {
        match access {
            capture::Access::Granted => Access::Granted,
            capture::Access::PermissionNeeded => Access::PermissionNeeded,
            capture::Access::PermissionRefused => Access::PermissionRefused,
            capture::Access::Unsupported => Access::Unsupported,
        }
    }
}
