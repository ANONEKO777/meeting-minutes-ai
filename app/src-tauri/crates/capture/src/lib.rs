//! Records an online meeting as two tracks: the microphone in `mic.pcm`, the others in
//! `system.pcm`. Both are 16 kHz mono s16le, start at the same instant and grow together.
//! `docs/SPEC.md` section 2 describes the folder.
//!
//! Every call blocks and none needs an async runtime. For the shell's commands:
//!
//! - `list_capture_sources` → [`list_sources`].
//! - `start_capture` → [`start`]. It returns once every source is open. Run it off the UI thread:
//!   on macOS it waits for the person to answer the permission question.
//! - `capture_levels` → [`Session::levels`] every 100 ms. Read [`Session::events`] in the same loop.
//! - `stop_capture` → [`Session::stop`].
//!
//! ```no_run
//! # fn main() -> Result<(), capture::CaptureError> {
//! let sources = capture::list_sources()?;
//! let session = capture::start(capture::Config {
//!     folder: "meetings/1".into(),
//!     microphone: Some(capture::DEFAULT_DEVICE.into()),
//!     system: sources.apps.first().map(|app| capture::SystemSource::App { id: app.id.clone() }),
//! })?;
//! let summary = session.stop();
//! # Ok(())
//! # }
//! ```

mod align;
mod error;
mod files;
#[cfg(target_os = "linux")]
mod linux;
#[cfg_attr(not(windows), allow(dead_code))]
mod mono;
#[cfg_attr(not(any(windows, target_os = "linux")), allow(dead_code))]
mod platform;
mod recorder;
mod resample;
mod session;
mod supervise;
#[cfg(not(any(windows, target_os = "linux")))]
mod unsupported;
#[cfg(windows)]
mod windows;

use std::sync::Arc;

use serde::Serialize;

pub use error::CaptureError;
pub use session::{Config, Event, Levels, Session, Summary, SystemSource};

#[cfg(target_os = "linux")]
use linux::Current;
use platform::Platform;
#[cfg(not(any(windows, target_os = "linux")))]
use unsupported::Current;
#[cfg(windows)]
use windows::Current;

/// Samples per second of both tracks.
pub const SAMPLE_RATE: u32 = 16_000;

/// The id of the device the system currently uses for calls. The recording follows it when the
/// person changes the default.
pub const DEFAULT_DEVICE: &str = "default";

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Track {
    Mic,
    System,
}

impl Track {
    fn file_name(self) -> &'static str {
        match self {
            Self::Mic => "mic.pcm",
            Self::System => "system.pcm",
        }
    }
}

/// Whether one kind of source can be recorded on this computer.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Access {
    Granted,
    /// [`start`] makes the system ask the person.
    PermissionNeeded,
    /// Only the person can change it, in the system's settings.
    PermissionRefused,
    Unsupported,
}

#[derive(Clone, Debug, Serialize)]
pub struct Sources {
    pub microphone_access: Access,
    pub output_access: Access,
    pub app_access: Access,
    /// [`DEFAULT_DEVICE`] first, when there is any.
    pub microphones: Vec<Device>,
    pub outputs: Vec<Device>,
    pub apps: Vec<App>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Device {
    pub id: String,
    pub name: String,
}

/// A running app that plays sound or has played some.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct App {
    /// Only valid while the app runs: a process id, a bundle id or a node id.
    pub id: String,
    pub name: String,
    pub playing: bool,
}

/// Lists what can be recorded now. It opens no device.
pub fn list_sources() -> Result<Sources, CaptureError> {
    Current::default().sources()
}

/// Opens the sources and starts to record. Sample 0 of both tracks is the moment all were open.
///
/// Fails when any chosen source cannot be opened, and then leaves no recording behind. After this,
/// a source that disappears leaves silence and is opened again as soon as it is back.
pub fn start(config: Config) -> Result<Session, CaptureError> {
    session::start(Arc::new(Current::default()), config)
}
