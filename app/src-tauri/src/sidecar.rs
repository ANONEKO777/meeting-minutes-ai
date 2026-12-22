//! Starts the Python backend, reads its `READY port=<n> token=<t>` line, starts it again when it
//! dies, and ends it with every program it started.
//!
//! A build made with an installer overlay (see `build.rs`) runs the program in its resource folder.
//! Any other build runs `python -m backend.main` in the repository it was made from.

use serde::Serialize;
use std::io::{BufRead, BufReader, Read};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};
use tauri::{AppHandle, Emitter, Manager, Runtime};
use tokio::sync::watch;

use crate::failure::Failure;
use crate::family::{Family, Watch};
use crate::platform::{self, Os};

/// A backend that dies after it was ready is started again this many times.
const MAX_RESTARTS: u32 = 5;

/// A backend that ran this long counts as healthy: its death starts the restart count again, so a few
/// crashes over days do not leave it dead for good.
const HEALTHY_FOR: Duration = Duration::from_secs(10 * 60);

const RESTART_AFTER: Duration = Duration::from_millis(500);

/// How much of the backend's stderr is kept to explain a failed start.
const STDERR_KEEP: usize = 8 * 1024;

#[derive(Clone, PartialEq, Serialize)]
pub struct Backend {
    port: u16,
    token: String,
}

impl std::fmt::Debug for Backend {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "Backend {{ port: {}, token: (hidden) }}", self.port)
    }
}

#[derive(Clone, Debug)]
enum Status {
    Starting,
    Ready(Backend),
    Failed(Failure),
}

/// How one run of the backend ended.
enum Ended {
    /// `stop` ended it.
    Stopped,
    BeforeReady(Failure),
    AfterReady {
        ran_for: Duration,
    },
}

type Launch = dyn Fn() -> Result<Command, Failure> + Send + Sync;

#[derive(Default)]
struct Inner {
    /// Set by `stop`, so a backend that ends then is not started again.
    stopped: bool,
    family: Option<Family>,
    supervisor: Option<JoinHandle<()>>,
}

impl Inner {
    fn end_backend(&mut self) {
        if let Some(family) = self.family.take() {
            family.end();
        }
    }
}

pub struct BackendState {
    launch: Box<Launch>,
    inner: Mutex<Inner>,
    status: watch::Sender<Status>,
}

impl BackendState {
    pub fn new(
        launch: impl Fn() -> Result<Command, Failure> + Send + Sync + 'static,
    ) -> BackendState {
        BackendState {
            launch: Box::new(launch),
            inner: Mutex::default(),
            status: watch::Sender::new(Status::Starting),
        }
    }

    fn held(&self) -> MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// The backend's address, once it is ready. Waits while it starts or is started again.
    pub async fn ready(&self) -> Result<Backend, Failure> {
        let mut status = self.status.subscribe();
        let settled = status
            .wait_for(|status| !matches!(status, Status::Starting))
            .await
            .expect("the sender lives as long as this state");
        match &*settled {
            Status::Ready(backend) => Ok(backend.clone()),
            Status::Failed(failure) => Err(failure.clone()),
            Status::Starting => unreachable!("waited for another status"),
        }
    }

    /// Ends the backend and every program it started. Safe to call more than once.
    pub fn stop(&self) {
        let mut inner = self.held();
        inner.stopped = true;
        inner.end_backend();
    }

    /// Starts the backend and keeps it running until `stop` or until restarting does not help. Each
    /// new status is also given to `tell`.
    fn supervise(&self, mut tell: impl FnMut(&Status)) {
        let mut set = |status: Status| {
            self.status.send_replace(status.clone());
            tell(&status);
        };
        let mut restarts = 0;
        loop {
            match self.run_once(&mut set) {
                Ended::Stopped => return,
                Ended::BeforeReady(failure) => return set(Status::Failed(failure)),
                Ended::AfterReady { ran_for } => {
                    if ran_for >= HEALTHY_FOR {
                        restarts = 0;
                    }
                    if restarts == MAX_RESTARTS {
                        return set(Status::Failed(Failure::new(
                            "backend.stopped",
                            "背景服務停止了，重新啟動幾次都沒有用。請關閉 App 再打開。",
                        )));
                    }
                    restarts += 1;
                    set(Status::Starting);
                    std::thread::sleep(RESTART_AFTER);
                }
            }
        }
    }

    fn run_once(&self, set: &mut impl FnMut(Status)) -> Ended {
        let Watch {
            stdout,
            stderr,
            exit,
        } = match self.spawn() {
            Ok(Some(watch)) => watch,
            Ok(None) => return Ended::Stopped,
            Err(failure) => return Ended::BeforeReady(failure),
        };
        let mut ready_at = None;
        let printed = std::thread::scope(|scope| {
            // A program the backend started can outlive it and hold its output open, so the end of
            // the output does not tell that the backend died.
            scope.spawn(|| {
                exit.wait();
                self.held().end_backend();
            });
            let printed = scope.spawn(|| tail(stderr));
            // Bytes, because a program below the backend may write in the machine's code page.
            for line in BufReader::new(stdout).split(b'\n').map_while(Result::ok) {
                if let Some(backend) = parse_ready(String::from_utf8_lossy(&line).trim_end()) {
                    ready_at.get_or_insert_with(Instant::now);
                    set(Status::Ready(backend));
                }
            }
            self.held().end_backend();
            printed.join().unwrap_or_default()
        });
        if self.held().stopped {
            return Ended::Stopped;
        }
        match ready_at {
            Some(at) => Ended::AfterReady {
                ran_for: at.elapsed(),
            },
            None => Ended::BeforeReady(Failure::new(
                "backend.exited_early",
                format!("背景服務還沒準備好就停止了。\n{printed}"),
            )),
        }
    }

    /// Starts the program and keeps it, or nothing when `stop` came first.
    fn spawn(&self) -> Result<Option<Watch>, Failure> {
        let mut cmd = (self.launch)()?;
        cmd.stdin(Stdio::null());
        // Locked over the start, so `stop` cannot come between it and keeping the program.
        let mut inner = self.held();
        if inner.stopped {
            return Ok(None);
        }
        let (family, watch) = Family::spawn(&mut cmd).map_err(|error| {
            Failure::new("backend.not_started", format!("無法啟動背景服務：{error}"))
        })?;
        inner.family = Some(family);
        Ok(Some(watch))
    }
}

pub fn start<R: Runtime>(app: &AppHandle<R>) {
    let handle = app.clone();
    let supervisor = std::thread::spawn(move || {
        handle
            .state::<BackendState>()
            .supervise(|status| announce(&handle, status));
    });
    app.state::<BackendState>().held().supervisor = Some(supervisor);
}

/// Starts a backend again after `stop`, for an installer that did not start after all. A backend that
/// was not stopped is left as it is.
pub fn revive<R: Runtime>(app: &AppHandle<R>) {
    let state = app.state::<BackendState>();
    let supervisor = {
        let mut inner = state.held();
        if !inner.stopped {
            return;
        }
        inner.supervisor.take()
    };
    if let Some(supervisor) = supervisor {
        let _ = supervisor.join();
    }
    state.held().stopped = false;
    state.status.send_replace(Status::Starting);
    start(app);
}

fn announce<R: Runtime>(app: &AppHandle<R>, status: &Status) {
    let _ = match status {
        Status::Starting => Ok(()),
        Status::Ready(backend) => app.emit("backend-ready", backend),
        Status::Failed(failure) => app.emit("backend-failed", failure),
    };
}

/// Reads to the end and returns the last part.
fn tail(mut stderr: impl Read) -> String {
    let mut kept = Vec::new();
    let mut chunk = [0u8; 4096];
    while let Ok(n @ 1..) = stderr.read(&mut chunk) {
        kept.extend_from_slice(&chunk[..n]);
        kept.drain(..kept.len().saturating_sub(STDERR_KEEP));
    }
    String::from_utf8_lossy(&kept).into_owned()
}

fn parse_ready(line: &str) -> Option<Backend> {
    let (mut port, mut token) = (None, None);
    for part in line.strip_prefix("READY ")?.split_whitespace() {
        match part.split_once('=') {
            Some(("port", value)) => port = value.parse().ok(),
            Some(("token", value)) => token = Some(value.to_owned()),
            _ => {}
        }
    }
    Some(Backend {
        port: port?,
        token: token?,
    })
}

/// The command that starts the backend of this build.
pub fn command(resources: &Path) -> Result<Command, Failure> {
    let mut cmd = match repository() {
        Some(root) => from_repository(Os::CURRENT, &root),
        None => packaged(Os::CURRENT, resources)?,
    };
    cmd.env(platform::USER_DATA, platform::user_data());
    // Python on Windows writes a pipe in the machine's code page otherwise.
    cmd.env("PYTHONUTF8", "1");
    Ok(cmd)
}

/// The repository this build was made from, or the one `MMA_BACKEND_ROOT` names. A build that carries
/// its backend has none, so nothing outside the installed app is ever run.
#[cfg(not(ships_backend))]
fn repository() -> Option<PathBuf> {
    let own = || Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    Some(std::env::var_os("MMA_BACKEND_ROOT").map_or_else(own, PathBuf::from))
}

#[cfg(ships_backend)]
fn repository() -> Option<PathBuf> {
    None
}

fn from_repository(os: Os, root: &Path) -> Command {
    let mut cmd = Command::new(root.join(os.venv_python()));
    cmd.args(["-m", "backend.main"]).current_dir(root);
    cmd
}

/// `MMA_BUNDLE_DIR` tells the backend where the other programs inside the app are, and
/// `MMA_FFMPEG_DIR` where it looks for FFmpeg.
fn packaged(os: Os, resources: &Path) -> Result<Command, Failure> {
    let resources = without_verbatim_prefix(resources);
    // Collected again so that a person reads one kind of slash.
    let exe: PathBuf = resources.join(os.packaged_backend()).components().collect();
    if !exe.is_file() {
        return Err(Failure::new(
            "backend.missing",
            format!(
                "App 缺少背景服務的程式：{}。{}",
                exe.display(),
                os.install_by_hand()
            ),
        ));
    }
    let mut cmd = Command::new(&exe);
    cmd.current_dir(resources)
        .env("MMA_BUNDLE_DIR", resources)
        .env("MMA_FFMPEG_DIR", resources.join("ffmpeg"));
    Ok(cmd)
}

/// Tauri gives the resource folder in the `\\?\` spelling, which some programs cannot open.
fn without_verbatim_prefix(path: &Path) -> &Path {
    path.to_str()
        .and_then(|text| text.strip_prefix(r"\\?\"))
        .filter(|rest| rest.as_bytes().get(1) == Some(&b':'))
        .map_or(path, Path::new)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use crate::family::tests::long_lived;
    use std::sync::Arc;

    impl BackendState {
        /// Whether a backend was started and not ended.
        pub(crate) fn holds_a_process(&self) -> bool {
            self.held().family.is_some()
        }

        /// As `start` leaves it, without an app to tell.
        pub(crate) fn holding_a_process() -> BackendState {
            let state = BackendState::new(|| Ok(long_lived()));
            assert!(state.spawn().unwrap().is_some());
            state
        }
    }

    /// A backend that prints `stdout` and `stderr` and ends, or keeps running when `stays`.
    fn printing(stdout: &str, stderr: &str, stays: bool) -> Command {
        let (stdout, stderr) = (stdout.to_owned(), stderr.to_owned());
        let mut cmd = Command::new(if cfg!(windows) { "powershell" } else { "sh" });
        if cfg!(windows) {
            let wait = if stays { "; Start-Sleep 60" } else { "" };
            cmd.args(["-NoProfile", "-Command"]).arg(format!(
                "[Console]::Error.WriteLine($env:SAYS_ERR); [Console]::Out.WriteLine($env:SAYS){wait}"
            ));
        } else {
            let wait = if stays { "; sleep 60" } else { "" };
            cmd.arg("-c")
                .arg(format!("echo \"$SAYS_ERR\" >&2; echo \"$SAYS\"{wait}"));
        }
        cmd.env("SAYS", stdout).env("SAYS_ERR", stderr);
        cmd
    }

    fn address() -> Backend {
        Backend {
            port: 5,
            token: "secret".into(),
        }
    }

    fn wait(state: &BackendState) -> Result<Backend, Failure> {
        tauri::async_runtime::block_on(state.ready())
    }

    #[test]
    fn a_window_that_asks_early_gets_the_address_once_the_backend_is_ready() {
        let state = Arc::new(BackendState::new(|| {
            Ok(printing("READY port=5 token=secret", "", true))
        }));
        let early = Arc::clone(&state);
        let asked = std::thread::spawn(move || wait(&early));
        let supervised = Arc::clone(&state);
        let supervisor = std::thread::spawn(move || supervised.supervise(|_| {}));

        assert_eq!(asked.join().unwrap(), Ok(address()));

        state.stop();
        supervisor.join().unwrap();
        assert!(!state.holds_a_process());
    }

    #[test]
    fn a_backend_that_ends_before_it_is_ready_is_a_failure_that_says_what_it_printed() {
        let state = BackendState::new(|| Ok(printing("starting", "no module", false)));
        let mut told = 0;

        state.supervise(|_| told += 1);

        let failure = wait(&state).unwrap_err();
        assert_eq!(failure.code, "backend.exited_early");
        assert!(failure.message.contains("no module"), "{}", failure.message);
        assert_eq!(told, 1, "the window hears of it, and no restart is tried");
    }

    #[test]
    fn a_backend_that_cannot_start_is_a_failure() {
        let state = BackendState::new(|| Ok(Command::new("no-such-program-here")));

        state.supervise(|_| {});

        assert_eq!(wait(&state).unwrap_err().code, "backend.not_started");
    }

    #[test]
    fn a_ready_backend_that_keeps_dying_is_restarted_five_times_and_then_given_up() {
        let state = BackendState::new(|| Ok(printing("READY port=5 token=secret", "", false)));
        let mut ready = 0;

        state.supervise(|status| ready += u32::from(matches!(status, Status::Ready(_))));

        assert_eq!(ready, 1 + 5);
        assert_eq!(wait(&state).unwrap_err().code, "backend.stopped");
        assert!(!state.holds_a_process());
    }

    /// As when a model program outlives the backend that started it, and holds its output open.
    #[test]
    fn a_dead_backend_is_restarted_although_a_program_it_started_still_runs() {
        let state = Arc::new(BackendState::new(|| {
            let ready = "echo READY port=5 token=secret";
            let mut cmd = Command::new(if cfg!(windows) { "cmd" } else { "sh" });
            if cfg!(windows) {
                cmd.args(["/d", "/c"])
                    .arg(format!("{ready}&start /b ping -n 60 127.0.0.1"));
            } else {
                cmd.arg("-c").arg(format!("{ready}; sleep 60 &"));
            }
            Ok(cmd)
        }));
        let (heard, ready) = std::sync::mpsc::channel();
        let supervised = Arc::clone(&state);
        let supervisor = std::thread::spawn(move || {
            supervised.supervise(|status| {
                if matches!(status, Status::Ready(_)) {
                    let _ = heard.send(());
                }
            });
        });

        let within = Duration::from_secs(15);
        let times = (0..2)
            .map_while(|_| ready.recv_timeout(within).ok())
            .count();

        state.stop();
        supervisor.join().unwrap();
        assert_eq!(times, 2, "the second backend was never started");
    }

    #[test]
    fn a_backend_that_ends_because_the_app_closes_is_no_failure() {
        let state = Arc::new(BackendState::new(|| {
            Ok(printing("READY port=5 token=secret", "", true))
        }));
        let supervised = Arc::clone(&state);
        let supervisor = std::thread::spawn(move || {
            let mut failed = false;
            supervised.supervise(|status| failed |= matches!(status, Status::Failed(_)));
            failed
        });
        wait(&state).unwrap();

        state.stop();

        assert!(!supervisor.join().unwrap());
    }

    #[test]
    fn a_stopped_app_starts_no_backend() {
        let state = BackendState::new(|| Ok(long_lived()));
        state.stop();

        state.supervise(|_| {});

        assert!(!state.holds_a_process());
    }

    #[test]
    fn the_token_is_not_in_what_a_log_would_show() {
        assert!(!format!("{:?}", Status::Ready(address())).contains("secret"));
    }

    #[test]
    fn a_line_without_a_port_or_a_token_is_not_ready() {
        assert_eq!(parse_ready("READY token=secret port=5"), Some(address()));
        for line in [
            "READY port=5",
            "READY token=secret",
            "READY port=x token=secret",
            "ready",
        ] {
            assert_eq!(parse_ready(line), None, "{line}");
        }
    }

    #[test]
    fn only_the_end_of_a_long_output_is_kept() {
        let long = format!("{}the reason", "x".repeat(100_000));

        let kept = tail(long.as_bytes());

        assert!(kept.ends_with("the reason"));
        assert_eq!(kept.len(), STDERR_KEEP);
    }

    #[test]
    fn an_installed_app_runs_the_program_beside_it_and_names_a_missing_one() {
        let resources = std::env::temp_dir().join(format!("mma-packaged-{}", std::process::id()));
        let exe = resources.join(Os::CURRENT.packaged_backend());

        let missing = packaged(Os::CURRENT, &resources).unwrap_err();
        std::fs::create_dir_all(exe.parent().unwrap()).unwrap();
        std::fs::write(&exe, "x").unwrap();
        let found = packaged(Os::CURRENT, &resources).map(|cmd| PathBuf::from(cmd.get_program()));
        std::fs::remove_dir_all(&resources).unwrap();

        assert_eq!(missing.code, "backend.missing");
        assert_eq!(found, Ok(exe));
    }

    #[test]
    fn a_drive_path_loses_its_verbatim_prefix_and_a_share_keeps_it() {
        let plain = |path| without_verbatim_prefix(Path::new(path));
        assert_eq!(plain(r"\\?\C:\app"), Path::new(r"C:\app"));
        assert_eq!(plain(r"\\?\UNC\nas\app"), Path::new(r"\\?\UNC\nas\app"));
        assert_eq!(plain("/usr/lib/app"), Path::new("/usr/lib/app"));
    }
}
