//! The recording commands, and the trait a recording engine implements for them.

#[cfg(debug_assertions)]
#[path = "recorder/stand_in.rs"]
mod stand_in;

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError, TryLockError};
use tauri::{AppHandle, Emitter, Manager};

use crate::failure::Failure;
use crate::platform::Os;

/// Records the microphone and the computer's sound into a meeting's folder (`docs/SPEC.md` section 2).
/// Both calls may block, for example while the system asks the person for permission.
pub trait Capture: Send + Sync {
    fn sources(&self) -> Result<Sources, Problem>;

    /// `tell` may be called from any thread until the session is stopped.
    fn start(&self, request: &Request, tell: Tell) -> Result<Box<dyn Session>, Problem>;
}

/// A recording that is on. Dropping it must leave the files as readable as `stop` does.
pub trait Session: Send {
    fn stop(self: Box<Self>) -> Result<Stopped, Problem>;
}

pub type Tell = Arc<dyn Fn(News) + Send + Sync>;

#[allow(dead_code, reason = "only a real engine says these")]
pub enum News {
    /// About every 100 ms.
    Levels(Levels),
    /// The recording cannot go on, such as when the disk is full. `stop` still follows.
    Failed(Problem),
}

#[allow(dead_code, reason = "only a real engine says these")]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Feature {
    Microphone,
    SystemSound,
    AppSound,
}

/// Why recording does not work. The first three are worded here, per system.
#[allow(dead_code, reason = "only a real engine says these")]
#[derive(Debug, PartialEq)]
pub enum Problem {
    NotSupported(Feature),
    /// The system has asked or will ask the person, who then starts the recording again.
    PermissionNeeded(Feature),
    PermissionRefused(Feature),
    Other(Failure),
}

impl Problem {
    fn worded(self, os: Os) -> Failure {
        let name = |feature| match feature {
            Feature::Microphone => "麥克風",
            Feature::SystemSound => "電腦播放的聲音",
            Feature::AppSound => "單一 App 的聲音",
        };
        match self {
            Problem::NotSupported(feature) => Failure::new(
                "capture.not_supported",
                format!("這台電腦的系統不支援錄下{}。", name(feature)),
            ),
            Problem::PermissionNeeded(feature) => Failure::new(
                "capture.permission_needed",
                format!(
                    "錄下{}需要你的允許。請在系統詢問時按「允許」，再重新開始錄音。",
                    name(feature)
                ),
            ),
            Problem::PermissionRefused(feature) => Failure::new(
                "capture.permission_refused",
                format!(
                    "系統不允許這個 App 錄下{}。{}",
                    name(feature),
                    os.allow_in_settings(feature)
                ),
            ),
            Problem::Other(failure) => failure,
        }
    }
}

#[derive(Debug, Default, Serialize)]
pub struct Sources {
    pub microphones: Vec<Device>,
    pub outputs: Vec<Device>,
    pub apps: Vec<App>,
    /// Why a list above is empty or short, when that is not because nothing is there.
    #[serde(skip)]
    pub problems: Vec<Problem>,
}

#[derive(Debug, Serialize)]
pub struct Device {
    pub id: String,
    pub name: String,
}

#[derive(Debug, Serialize)]
pub struct App {
    pub pid: u32,
    pub name: String,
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
    App { pid: u32 },
}

#[derive(Debug, PartialEq, Serialize)]
pub struct Stopped {
    pub duration_ms: u64,
    pub dropped_ms: u64,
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
    fn problem() -> Problem {
        Problem::Other(Failure::new(
            "capture.not_available",
            "這個版本還不能錄音。你可以匯入錄好的音檔。",
        ))
    }
}

impl Capture for NotAvailable {
    fn sources(&self) -> Result<Sources, Problem> {
        Err(Self::problem())
    }

    fn start(&self, _: &Request, _: Tell) -> Result<Box<dyn Session>, Problem> {
        Err(Self::problem())
    }
}

/// The recording engine of this build.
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
    Recording(Box<dyn Session>),
    Updating,
}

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

    fn start(&self, request: &Request, tell: Tell) -> Result<(), Failure> {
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
        let session = self
            .capture
            .start(request, tell)
            .map_err(|problem| problem.worded(Os::CURRENT))?;
        *slot = Slot::Recording(session);
        Ok(())
    }

    /// Stops the recording that is on, if any. A recording whose engine fails here is over too: what
    /// it wrote stays in the meeting's folder.
    pub fn stop(&self) -> Result<Option<Stopped>, Failure> {
        let mut slot = self.slot();
        match std::mem::replace(&mut *slot, Slot::Idle) {
            Slot::Recording(session) => session
                .stop()
                .map(Some)
                .map_err(|problem| problem.worded(Os::CURRENT)),
            other => {
                *slot = other;
                Ok(None)
            }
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

#[derive(Serialize)]
pub struct Listed {
    #[serde(flatten)]
    sources: Sources,
    problems: Vec<Failure>,
}

#[tauri::command]
pub async fn list_capture_sources(app: AppHandle) -> Result<Listed, Failure> {
    blocking(move || {
        let word = |problem: Problem| problem.worded(Os::CURRENT);
        let mut sources = app.state::<Recorder>().capture.sources().map_err(word)?;
        let problems = sources.problems.drain(..).map(word).collect();
        Ok(Listed { sources, problems })
    })
    .await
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
            News::Failed(problem) => window.emit("capture_failed", problem.worded(Os::CURRENT)),
        };
    });
    blocking(move || app.state::<Recorder>().start(&request, tell)).await
}

#[tauri::command]
pub async fn stop_capture(app: AppHandle) -> Result<Stopped, Failure> {
    blocking(move || {
        app.state::<Recorder>()
            .stop()?
            .ok_or_else(|| Failure::new("capture.not_on", "目前沒有在錄音。"))
    })
    .await
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::path::Path;
    use std::sync::mpsc::{channel, Receiver, Sender};

    /// An engine whose sessions report when they are stopped, or fail to stop.
    pub(crate) struct Scripted {
        pub stopped: Sender<()>,
        pub stop_fails: bool,
    }

    struct ScriptedSession(Sender<()>, bool);

    impl Capture for Scripted {
        fn sources(&self) -> Result<Sources, Problem> {
            Ok(Sources::default())
        }

        fn start(&self, _: &Request, _: Tell) -> Result<Box<dyn Session>, Problem> {
            Ok(Box::new(ScriptedSession(
                self.stopped.clone(),
                self.stop_fails,
            )))
        }
    }

    impl Session for ScriptedSession {
        fn stop(self: Box<Self>) -> Result<Stopped, Problem> {
            self.0.send(()).unwrap();
            if self.1 {
                return Err(Problem::Other(Failure::new("capture.disk_full", "滿了")));
            }
            Ok(Stopped {
                duration_ms: 1000,
                dropped_ms: 0,
            })
        }
    }

    pub(crate) fn recorder(stop_fails: bool) -> (Recorder, Receiver<()>) {
        let (stopped, heard) = channel();
        let engine = Scripted {
            stopped,
            stop_fails,
        };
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
        recorder.start(&request, Arc::new(|_| {}))
    }

    pub(crate) fn begin(recorder: &Recorder) {
        start(recorder, &meeting("begin")).unwrap();
    }

    fn code<T: std::fmt::Debug>(result: Result<T, Failure>) -> &'static str {
        result.unwrap_err().code
    }

    #[test]
    fn one_recording_is_on_at_a_time_and_stops_once() {
        let (recorder, _heard) = recorder(false);
        assert!(!recorder.is_on());
        begin(&recorder);

        assert!(recorder.is_on());
        assert_eq!(
            code(start(&recorder, &meeting("twice"))),
            "capture.already_on"
        );
        assert_eq!(recorder.stop().unwrap().unwrap().duration_ms, 1000);
        assert_eq!(recorder.stop(), Ok(None));
        assert!(!recorder.is_on());
    }

    #[test]
    fn a_recording_whose_engine_fails_to_stop_is_over_and_said_so() {
        let (recorder, _heard) = recorder(true);
        begin(&recorder);

        assert_eq!(code(recorder.stop()), "capture.disk_full");

        assert!(!recorder.is_on(), "the window could never be closed");
    }

    #[test]
    fn a_folder_that_is_no_meeting_gets_no_recording() {
        let (recorder, _heard) = recorder(false);

        assert_eq!(
            code(start(&recorder, &std::env::temp_dir())),
            "capture.no_meeting"
        );
        assert!(!recorder.is_on());
    }

    #[test]
    fn a_recording_without_a_source_is_refused() {
        let (recorder, _heard) = recorder(false);
        let request = Request {
            folder: meeting("no-source"),
            microphone: None,
            system: None,
        };

        assert_eq!(
            code(recorder.start(&request, Arc::new(|_| {}))),
            "capture.no_source"
        );
    }

    #[test]
    fn a_recording_and_an_update_exclude_each_other() {
        let (recorder, _heard) = recorder(false);
        begin(&recorder);
        assert_eq!(code(recorder.begin_update()), "update.busy");
        recorder.stop().unwrap();

        recorder.begin_update().unwrap();

        assert_eq!(
            code(start(&recorder, &meeting("update"))),
            "capture.updating"
        );
        assert_eq!(recorder.stop(), Ok(None));
        recorder.end_update();
        begin(&recorder);
    }

    #[test]
    fn each_problem_has_its_own_code_and_a_refusal_says_where_to_allow_it() {
        for feature in [Feature::Microphone, Feature::SystemSound, Feature::AppSound] {
            let refused = Problem::PermissionRefused(feature).worded(Os::Mac);
            assert_eq!(refused.code, "capture.permission_refused");
            assert!(refused.message.contains("系統設定"), "{}", refused.message);
            assert_eq!(
                Problem::PermissionNeeded(feature).worded(Os::Mac).code,
                "capture.permission_needed"
            );
            assert_eq!(
                Problem::NotSupported(feature).worded(Os::Linux).code,
                "capture.not_supported"
            );
        }
    }

    #[test]
    fn the_sources_of_the_computer_are_read_as_the_contract_writes_them() {
        let read = |json| serde_json::from_str::<System>(json).unwrap();
        assert_eq!(
            read(r#"{"kind":"output","id":"a"}"#),
            System::Output { id: "a".into() }
        );
        assert_eq!(read(r#"{"kind":"app","pid":7}"#), System::App { pid: 7 });
    }
}
