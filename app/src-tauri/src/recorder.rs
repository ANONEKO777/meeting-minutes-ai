//! The recording commands, and the trait a recording engine implements for them.

#[cfg(debug_assertions)]
#[path = "recorder/stand_in.rs"]
mod stand_in;

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, TryLockError};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager};

use crate::failure::Failure;

/// Records the microphone and the computer's sound into a meeting's folder (`docs/SPEC.md` section 2).
/// Both calls may block, for example while the system asks the person for permission.
pub trait Capture: Send + Sync {
    fn sources(&self) -> Result<Sources, Failure>;

    /// `tell` may be called from any thread until the session is stopped.
    fn start(&self, request: Request, tell: Tell) -> Result<Box<dyn Session>, Failure>;
}

/// A recording that is on. Dropping it must leave the files as readable as `stop` does.
pub trait Session: Send {
    fn stop(self: Box<Self>) -> Stopped;
}

pub type Tell = Arc<dyn Fn(News) + Send + Sync>;

#[allow(dead_code, reason = "only a real engine says these")]
pub enum News {
    /// About every 100 ms.
    Levels(Levels),
    Notice(Notice),
    /// The recording cannot go on, such as when the disk is full. `stop` still follows.
    Failed(Failure),
}

/// What the person should know while the recording goes on.
#[allow(dead_code, reason = "only a real engine says these")]
#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Notice {
    /// The track is silent until its source is back.
    Lost { track: Track },
    /// The track now comes from this source.
    Connected { track: Track, name: String },
    /// The computer slept. That stretch is silent on both tracks.
    Interrupted { ms: u64 },
}

#[allow(dead_code, reason = "only a real engine says these")]
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Track {
    Mic,
    System,
}

/// Whether one kind of sound can be recorded. The page words these for the person.
#[allow(dead_code, reason = "only a real engine says all of these")]
#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum Access {
    Granted,
    /// The system asks the person when the recording starts.
    PermissionNeeded,
    /// Only the system's settings can change it.
    PermissionRefused,
    Unsupported,
}

#[derive(Debug, Serialize)]
pub struct Sources {
    pub microphone_access: Access,
    pub output_access: Access,
    pub app_access: Access,
    pub microphones: Vec<Device>,
    pub outputs: Vec<Device>,
    pub apps: Vec<App>,
}

#[derive(Debug, Serialize)]
pub struct Device {
    pub id: String,
    pub name: String,
}

#[derive(Debug, Serialize)]
pub struct App {
    /// A process id, a bundle id or a node id, whichever the system has.
    pub id: String,
    pub name: String,
    pub playing: bool,
}

#[derive(Debug)]
pub struct Request {
    /// A meeting's folder, which exists.
    pub folder: PathBuf,
    pub microphone: Option<String>,
    pub system: Option<System>,
}

#[derive(Debug, Deserialize, PartialEq)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum System {
    Output { id: String },
    App { id: String },
}

#[derive(Debug, PartialEq, Serialize)]
pub struct Stopped {
    pub duration_ms: u64,
    pub dropped_ms: u64,
    /// Why the recording is shorter than it should be. What was written until then is kept.
    pub problem: Option<Failure>,
}

/// From 0 to 1.
#[derive(Clone, Copy, Debug, Serialize)]
pub struct Levels {
    pub mic: f32,
    pub system: f32,
}

/// The engine of a build that has none.
struct NotAvailable;

impl NotAvailable {
    fn problem() -> Failure {
        Failure::new(
            "capture.not_available",
            "這個版本還不能錄音。你可以匯入錄好的音檔。",
        )
    }
}

impl Capture for NotAvailable {
    fn sources(&self) -> Result<Sources, Failure> {
        Err(Self::problem())
    }

    fn start(&self, _: Request, _: Tell) -> Result<Box<dyn Session>, Failure> {
        Err(Self::problem())
    }
}

/// The recording engine of this build. To connect the capture crate, add it in Cargo.toml, declare
/// `mod real` beside `stand_in`, return `real::Engine` at the end and delete `NotAvailable`.
pub fn engine() -> Box<dyn Capture> {
    #[cfg(debug_assertions)]
    if std::env::var_os("MMA_STAND_IN_CAPTURE").is_some() {
        return Box::new(stand_in::Silence);
    }
    Box::new(NotAvailable)
}

/// What the app does with sound. A recording and the installation of an update exclude each other,
/// since the installer ends the app.
enum Slot {
    Idle,
    Recording(On),
    Updating,
}

struct On {
    session: Box<dyn Session>,
    folder: PathBuf,
    since: Instant,
    microphone: bool,
    system: bool,
}

/// The recording that is on, for a page that was loaded again and does not know of it.
#[derive(Debug, PartialEq, Serialize)]
pub struct Status {
    folder: PathBuf,
    elapsed_ms: u64,
    microphone: bool,
    system: bool,
}

/// How long `status` waits for a start or stop to end. A start can wait a minute for the person.
const STATUS_WAITS: Duration = Duration::from_secs(1);

/// Why an update cannot be installed now.
pub fn busy() -> Failure {
    Failure::new(
        "update.busy",
        "正在錄音或安裝更新。請等它結束，再安裝更新。",
    )
}

pub struct Recorder {
    capture: Box<dyn Capture>,
    /// Locked while the engine starts or stops.
    slot: Mutex<Slot>,
}

impl Recorder {
    pub fn new(capture: Box<dyn Capture>) -> Recorder {
        Recorder {
            capture,
            slot: Mutex::new(Slot::Idle),
        }
    }

    fn slot(&self) -> MutexGuard<'_, Slot> {
        self.slot.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn start(&self, request: Request, tell: Tell) -> Result<(), Failure> {
        if request.microphone.is_none() && request.system.is_none() {
            return Err(Failure::new("capture.no_source", "請至少選一個聲音來源。"));
        }
        // The page names the folder, so this is what keeps it from having files written elsewhere.
        if !request.folder.join("meeting.json").is_file() {
            return Err(Failure::new(
                "capture.no_meeting",
                "找不到這場會議的資料夾，所以沒有開始錄音。",
            ));
        }
        let mut slot = self.slot();
        match *slot {
            Slot::Idle => {}
            Slot::Recording(_) => return Err(Failure::new("capture.already_on", "已經在錄音了。")),
            Slot::Updating => {
                return Err(Failure::new(
                    "capture.updating",
                    "正在安裝更新，現在不能開始錄音。",
                ))
            }
        }
        let folder = request.folder.clone();
        let (microphone, system) = (request.microphone.is_some(), request.system.is_some());
        let session = self.capture.start(request, tell)?;
        *slot = Slot::Recording(On {
            session,
            folder,
            since: Instant::now(),
            microphone,
            system,
        });
        Ok(())
    }

    /// Stops the recording that is on, if any.
    pub fn stop(&self) -> Option<Stopped> {
        let mut slot = self.slot();
        match std::mem::replace(&mut *slot, Slot::Idle) {
            Slot::Recording(on) => Some(on.session.stop()),
            other => {
                *slot = other;
                None
            }
        }
    }

    /// Stops the recording that is on when no page is there to hear how it ended.
    pub fn stop_unseen(&self) {
        if let Some(problem) = self.stop().and_then(|stopped| stopped.problem) {
            eprintln!("the recording did not end cleanly: {}", problem.message);
        }
    }

    /// Whether a recording is on, starting or stopping. Never waits, so the window's thread may ask.
    pub fn is_on(&self) -> bool {
        match self.slot.try_lock() {
            Ok(slot) => matches!(*slot, Slot::Recording(_)),
            Err(TryLockError::Poisoned(slot)) => matches!(**slot.get_ref(), Slot::Recording(_)),
            Err(TryLockError::WouldBlock) => true,
        }
    }

    /// The recording that is on. Fails when one is still starting or stopping after `STATUS_WAITS`:
    /// "none" would leave a page without a stop button for a recording that then goes on.
    fn status(&self) -> Result<Option<Status>, Failure> {
        let asked = Instant::now();
        loop {
            let slot = match self.slot.try_lock() {
                Ok(slot) => slot,
                Err(TryLockError::Poisoned(slot)) => slot.into_inner(),
                Err(TryLockError::WouldBlock) if asked.elapsed() < STATUS_WAITS => {
                    std::thread::sleep(Duration::from_millis(20));
                    continue;
                }
                Err(TryLockError::WouldBlock) => {
                    return Err(Failure::new(
                        "capture.changing",
                        "錄音正在開始或停止，請稍候。",
                    ))
                }
            };
            return Ok(match &*slot {
                Slot::Recording(on) => Some(Status {
                    folder: on.folder.clone(),
                    elapsed_ms: on.since.elapsed().as_millis() as u64,
                    microphone: on.microphone,
                    system: on.system,
                }),
                Slot::Idle | Slot::Updating => None,
            });
        }
    }

    /// Keeps a recording from starting until `end_update`.
    pub fn begin_update(&self) -> Result<(), Failure> {
        let mut slot = self.slot();
        if !matches!(*slot, Slot::Idle) {
            return Err(busy());
        }
        *slot = Slot::Updating;
        Ok(())
    }

    pub fn end_update(&self) {
        let mut slot = self.slot();
        if matches!(*slot, Slot::Updating) {
            *slot = Slot::Idle;
        }
    }
}

/// Runs `work` where it may block.
pub async fn blocking<T: Send + 'static>(
    work: impl FnOnce() -> Result<T, Failure> + Send + 'static,
) -> Result<T, Failure> {
    tauri::async_runtime::spawn_blocking(work)
        .await
        .unwrap_or_else(|error| {
            Err(Failure::new(
                "shell.crashed",
                format!("App 發生錯誤：{error}"),
            ))
        })
}

#[tauri::command]
pub async fn list_capture_sources(app: AppHandle) -> Result<Sources, Failure> {
    blocking(move || app.state::<Recorder>().capture.sources()).await
}

#[tauri::command]
pub async fn start_capture(
    app: AppHandle,
    folder: PathBuf,
    microphone: Option<String>,
    system: Option<System>,
) -> Result<(), Failure> {
    let request = Request {
        folder,
        microphone,
        system,
    };
    let window = app.clone();
    let tell: Tell = Arc::new(move |news| {
        let _ = match news {
            News::Levels(levels) => window.emit("capture_levels", levels),
            News::Notice(notice) => window.emit("capture_notice", notice),
            News::Failed(failure) => window.emit("capture_failed", failure),
        };
    });
    blocking(move || app.state::<Recorder>().start(request, tell)).await
}

/// Fails only when nothing is recording, so the page never waits for a recording that is over.
#[tauri::command]
pub async fn stop_capture(app: AppHandle) -> Result<Stopped, Failure> {
    blocking(move || {
        app.state::<Recorder>()
            .stop()
            .ok_or_else(|| Failure::new("capture.not_on", "目前沒有在錄音。"))
    })
    .await
}

#[tauri::command]
pub async fn capture_status(app: AppHandle) -> Result<Option<Status>, Failure> {
    blocking(move || app.state::<Recorder>().status()).await
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::path::Path;
    use std::sync::mpsc::{channel, Receiver, Sender};

    /// An engine whose sessions report when they are stopped, and end with `problem`.
    pub(crate) struct Scripted {
        pub stopped: Sender<()>,
        pub problem: Option<Failure>,
    }

    struct ScriptedSession(Sender<()>, Option<Failure>);

    impl Capture for Scripted {
        fn sources(&self) -> Result<Sources, Failure> {
            unreachable!("no test lists sources")
        }

        fn start(&self, _: Request, _: Tell) -> Result<Box<dyn Session>, Failure> {
            Ok(Box::new(ScriptedSession(
                self.stopped.clone(),
                self.problem.clone(),
            )))
        }
    }

    impl Session for ScriptedSession {
        fn stop(self: Box<Self>) -> Stopped {
            self.0.send(()).unwrap();
            Stopped {
                duration_ms: 1000,
                dropped_ms: 0,
                problem: self.1,
            }
        }
    }

    pub(crate) fn recorder(problem: Option<Failure>) -> (Recorder, Receiver<()>) {
        let (stopped, heard) = channel();
        let engine = Scripted { stopped, problem };
        (Recorder::new(Box::new(engine)), heard)
    }

    fn meeting(name: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("mma-rec-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        std::fs::write(folder.join("meeting.json"), "{}").unwrap();
        folder
    }

    fn start(recorder: &Recorder, folder: &Path) -> Result<(), Failure> {
        let request = Request {
            folder: folder.to_owned(),
            microphone: Some("mic".into()),
            system: None,
        };
        recorder.start(request, Arc::new(|_| {}))
    }

    pub(crate) fn begin(recorder: &Recorder) {
        start(recorder, &meeting("begin")).unwrap();
    }

    fn code<T: std::fmt::Debug>(result: Result<T, Failure>) -> &'static str {
        result.unwrap_err().code
    }

    #[test]
    fn one_recording_is_on_at_a_time_and_stops_once() {
        let (recorder, _heard) = recorder(None);
        assert!(!recorder.is_on());
        begin(&recorder);

        assert!(recorder.is_on());
        assert_eq!(
            code(start(&recorder, &meeting("twice"))),
            "capture.already_on"
        );
        assert_eq!(recorder.stop().unwrap().duration_ms, 1000);
        assert_eq!(recorder.stop(), None);
        assert!(!recorder.is_on());
    }

    #[test]
    fn a_page_that_forgot_the_recording_can_ask_for_it() {
        let (recorder, _heard) = recorder(None);
        assert_eq!(recorder.status(), Ok(None));
        let folder = meeting("status");
        start(&recorder, &folder).unwrap();
        std::thread::sleep(Duration::from_millis(30));

        let status = recorder.status().unwrap().unwrap();

        assert_eq!(status.folder, folder);
        assert!((30..5000).contains(&status.elapsed_ms), "{status:?}");
        assert!(status.microphone && !status.system);
        recorder.stop();
        assert_eq!(recorder.status(), Ok(None));
    }

    #[test]
    fn asking_does_not_wait_for_a_start_that_waits_for_the_person() {
        let (recorder, _heard) = recorder(None);
        let _starting = recorder.slot();

        std::thread::scope(|scope| {
            let asked = Instant::now();
            let answer = scope.spawn(|| recorder.status()).join().unwrap();
            assert_eq!(code(answer), "capture.changing");
            assert!(asked.elapsed() < STATUS_WAITS * 3);
        });
    }

    #[test]
    fn a_recording_that_ended_badly_is_over_and_says_why() {
        let full = Failure::new("capture_disk_full", "滿了");
        let (recorder, _heard) = recorder(Some(full.clone()));
        begin(&recorder);

        assert_eq!(recorder.stop().unwrap().problem, Some(full));

        assert!(!recorder.is_on(), "the window could never be closed");
    }

    #[test]
    fn a_folder_that_is_no_meeting_gets_no_recording() {
        let (recorder, _heard) = recorder(None);

        assert_eq!(
            code(start(&recorder, &std::env::temp_dir())),
            "capture.no_meeting"
        );
        assert!(!recorder.is_on());
    }

    #[test]
    fn a_recording_without_a_source_is_refused() {
        let (recorder, _heard) = recorder(None);
        let request = Request {
            folder: meeting("no-source"),
            microphone: None,
            system: None,
        };

        assert_eq!(
            code(recorder.start(request, Arc::new(|_| {}))),
            "capture.no_source"
        );
    }

    #[test]
    fn a_recording_and_an_update_exclude_each_other() {
        let (recorder, _heard) = recorder(None);
        begin(&recorder);
        assert_eq!(code(recorder.begin_update()), "update.busy");
        recorder.stop().unwrap();

        recorder.begin_update().unwrap();

        assert_eq!(
            code(start(&recorder, &meeting("update"))),
            "capture.updating"
        );
        assert_eq!(recorder.stop(), None);
        recorder.end_update();
        begin(&recorder);
    }

    #[test]
    fn what_the_page_reads_is_written_as_the_contract_says() {
        let write = |value: Notice| serde_json::to_value(value).unwrap();
        assert_eq!(
            write(Notice::Lost { track: Track::Mic }),
            serde_json::json!({ "kind": "lost", "track": "mic" })
        );
        assert_eq!(
            write(Notice::Connected {
                track: Track::System,
                name: "喇叭".into()
            }),
            serde_json::json!({ "kind": "connected", "track": "system", "name": "喇叭" })
        );
        assert_eq!(
            write(Notice::Interrupted { ms: 5 }),
            serde_json::json!({ "kind": "interrupted", "ms": 5 })
        );
        assert_eq!(
            serde_json::to_value(Access::PermissionNeeded).unwrap(),
            "permission_needed"
        );
    }

    #[test]
    fn the_sources_of_the_computer_are_read_as_the_contract_writes_them() {
        let read = |json| serde_json::from_str::<System>(json).unwrap();
        assert_eq!(
            read(r#"{"kind":"output","id":"a"}"#),
            System::Output { id: "a".into() }
        );
        assert_eq!(
            read(r#"{"kind":"app","id":"7"}"#),
            System::App { id: "7".into() }
        );
    }
}
