//! Looks for a newer release, downloads it, checks its signature and installs it. The endpoint and the
//! public key come from `plugins.updater` in tauri.conf.json. `MMA_UPDATE_URL` replaces the endpoint
//! for the test drivers; the signature is still checked against the configured key.

use serde::Serialize;
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};
use tauri::{AppHandle, Manager, Runtime};
use tauri_plugin_updater::{Error, Update, UpdaterExt};

use crate::failure::Failure;
use crate::platform::{self, Os};
use crate::recorder::{self, blocking, Recorder};
use crate::sidecar::{self, BackendState};

const CHECK_TIMEOUT: Duration = Duration::from_secs(10);

/// A download is cut off when no data arrives for this long. The whole transfer has no limit, so a
/// slow but moving connection still finishes.
const STALL_LIMIT: Duration = Duration::from_secs(30);

/// The release `update_check` found last.
#[derive(Default)]
pub struct Found(Mutex<Option<Update>>);

impl Found {
    fn slot(&self) -> MutexGuard<'_, Option<Update>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[derive(Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "camelCase")]
pub enum Checked {
    /// This build has no public key, so it cannot tell a real update from another file.
    NotConfigured {
        current: String,
    },
    UpToDate {
        current: String,
    },
    Available {
        current: String,
        version: String,
        notes: Option<String>,
    },
}

fn worded(os: Os, error: &Error) -> Failure {
    let by_hand =
        |code, message: &str| Failure::new(code, format!("{message}{}", os.install_by_hand()));
    match error {
        Error::Reqwest(e) if e.is_timeout() => Failure::new(
            "update.timeout",
            "更新伺服器在 10 秒內沒有回應。請稍後再試。",
        ),
        Error::Reqwest(e) if !e.is_decode() => unreachable_server(),
        Error::Network(_) => unreachable_server(),
        Error::Reqwest(_)
        | Error::ReleaseNotFound
        | Error::Serialization(_)
        | Error::Semver(_)
        | Error::TargetNotFound(_)
        | Error::TargetsNotFound(_) => by_hand(
            "update.not_update_info",
            "更新來源給的內容不是這個系統的更新資訊。請稍後再試，或自己更新：",
        ),
        Error::Minisign(_)
        | Error::Base64(_)
        | Error::SignatureUtf8(_)
        | Error::MissingSignedVersion
        | Error::SignedVersionMismatch { .. } => by_hand(
            "update.bad_signature",
            "下載到的更新簽章不符，已經丟掉，沒有安裝。",
        ),
        Error::AuthenticationFailed | Error::DebInstallFailed | Error::PackageInstallFailed => {
            by_hand(
                "update.not_authorized",
                "系統沒有安裝更新，可能是沒有輸入管理者密碼。請再試一次，或自己更新：",
            )
        }
        _ => by_hand(
            "update.incomplete",
            "更新沒有完成。請稍後再試，或自己更新：",
        ),
    }
}

fn unreachable_server() -> Failure {
    Failure::new(
        "update.unreachable",
        "連不上更新伺服器。請檢查網路，稍後再試。",
    )
}

fn failed(error: Error) -> Failure {
    worded(Os::CURRENT, &error)
}

fn has_public_key<R: Runtime>(app: &AppHandle<R>) -> bool {
    app.config()
        .plugins
        .0
        .get("updater")
        .and_then(|updater| updater["pubkey"].as_str())
        .is_some_and(|key| !key.is_empty())
}

#[tauri::command]
pub async fn update_check<R: Runtime>(app: AppHandle<R>) -> Result<Checked, Failure> {
    let current = app.package_info().version.to_string();
    if !has_public_key(&app) {
        return Ok(Checked::NotConfigured { current });
    }
    if platform::must_move_to_applications() {
        return Err(Failure::new(
            "update.must_move",
            "App 現在的位置不能更新。請結束 App，把它拖進「應用程式」資料夾，從那裡打開，再檢查一次。",
        ));
    }
    let handle = app.clone();
    // The updater runs this once the installer is on disk, just before it asks Windows to start it. It
    // replaces the plugin's own step there, which hides every window although that start can fail.
    let mut builder = app
        .updater_builder()
        .timeout(CHECK_TIMEOUT)
        .on_before_exit(move || handle.state::<BackendState>().stop());
    if let Some(url) = std::env::var_os("MMA_UPDATE_URL") {
        let url = url.to_string_lossy().parse().map_err(Error::UrlParse);
        builder = url
            .and_then(|url| builder.endpoints(vec![url]))
            .map_err(failed)?;
    }
    let update = builder
        .build()
        .map_err(failed)?
        .check()
        .await
        .map_err(failed)?;
    let checked = match &update {
        None => Checked::UpToDate { current },
        Some(update) => Checked::Available {
            current,
            version: update.version.clone(),
            notes: update.body.clone(),
        },
    };
    *app.state::<Found>().slot() = update;
    Ok(checked)
}

/// Downloads the release `update_check` found, checks its signature and installs it. On success the
/// app ends and starts again as the new version, so the page gets no answer. While a recording is on
/// nothing is installed.
#[tauri::command]
pub async fn update_install<R: Runtime>(app: AppHandle<R>) -> Result<(), Failure> {
    let update = app
        .state::<Found>()
        .slot()
        .clone()
        .ok_or_else(|| Failure::new("update.check_first", "請先檢查更新。"))?;
    if app.state::<Recorder>().is_on() {
        return Err(recorder::busy());
    }
    let bytes = download(update.clone()).await?;
    let handle = app.clone();
    blocking(move || {
        handle.state::<Recorder>().begin_update()?;
        let installed = install(&handle, &update, &bytes);
        if installed.is_err() {
            sidecar::revive(&handle);
            handle.state::<Recorder>().end_update();
        }
        installed
    })
    .await?;
    app.request_restart();
    Ok(())
}

/// On Windows this starts the installer and ends the process. Elsewhere it returns with the app's
/// files swapped.
fn install<R: Runtime>(app: &AppHandle<R>, update: &Update, bytes: &[u8]) -> Result<(), Failure> {
    if Os::CURRENT.replaces_itself() {
        app.state::<BackendState>().stop();
    }
    update.install(bytes).map_err(failed)
}

async fn download(mut update: Update) -> Result<Vec<u8>, Failure> {
    update.timeout = None;
    let last_data = Mutex::new(Instant::now());
    let touch = |_, _| *last_data.lock().unwrap_or_else(PoisonError::into_inner) = Instant::now();
    tokio::select! {
        done = update.download(touch, || {}) => done.map_err(failed),
        () = stalled(&last_data, STALL_LIMIT) => Err(Failure::new(
            "update.stalled",
            "下載到一半就收不到資料，所以停止了。請檢查網路，再試一次。",
        )),
    }
}

/// Resolves once `limit` has passed since the time in `last_data` was last refreshed.
async fn stalled(last_data: &Mutex<Instant>, limit: Duration) {
    loop {
        let idle = last_data
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .elapsed();
        if idle >= limit {
            return;
        }
        tokio::time::sleep(limit - idle).await;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::family::tests::long_lived;
    use crate::recorder::tests::{begin, recorder};
    use std::sync::Arc;
    use tauri::test::{mock_builder, mock_context, noop_assets, MockRuntime};

    /// A throwaway key, and its signature of `NOT_A_PROGRAM` as version 9.9.0.
    const TEST_PUBKEY: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IG1pbmlzaWduIHB1YmxpYyBrZXk6IFgKUldRUklqTkVWV1ozaU9wS2JHUGluRklLdnZWUWV4TXV4Zm1WUjNhdXZyNTdra0llNm1rVVJ0SXMK";
    const TEST_SIGNATURE: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVRUklqTkVWV1ozaUJqQjZoKzRKK1JHL3RnTkl5VFpQZUgvOWN6L2hMWjVWQngrSm82Uzk3YVBzQS81bm9XbFg5bTRZS3J2c3d4V3M0RmIyZURXckUzWXpZSW81bElaRXdNPQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxCWZpbGU6eAl2ZXJzaW9uOjkuOS4wCkdrQlg0Sm1ITUl6UnhCZmQ4ZWhkWGpBRFZERlgyN1lrQXdORXNFQzFQNlkyOUNEZkUxSkhTbEc4VUF2ekMvVDZVTzFVdDZ1aFlOejhValdnZXRNVUFBPT0K";
    const NOT_A_PROGRAM: &[u8] = b"signed, but not a program";

    /// The first bytes of an MSI and nothing else of one, signed with the same key. The updater takes
    /// it for an MSI, so it gets as far as asking Windows to start `msiexec`.
    #[cfg(windows)]
    const NOT_AN_INSTALLER: &[u8] =
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1 signed, but not an installer";
    #[cfg(windows)]
    const NOT_AN_INSTALLER_SIGNATURE: &str = "dW50cnVzdGVkIGNvbW1lbnQ6IHNpZ25hdHVyZSBmcm9tIHRhdXJpIHNlY3JldCBrZXkKUlVRUklqTkVWV1ozaU5IbWJqWWoxck5vb2FTQVlNdHZ1SWJLcWYwVWM3c0Z3OHI5UlZxY1FLNER5NGhzdHpOZ1hSUEtHcytWREZzNWtxZlFnL2tnSnpCcVh3V1VEWWtIQXdNPQp0cnVzdGVkIGNvbW1lbnQ6IHRpbWVzdGFtcDoxCWZpbGU6eAl2ZXJzaW9uOjkuOS4wCm5qQkV1NUx6SGl5Mmhac1J4UkNkTXBBSEhwY3VrMDJLb21LZjBkc3JNS3QvSksvcnVEbG50WWRXRmh3Q0FrNHB6ZjJIVTEzNldpSHJuUWhhRVcwOEFRPT0K";

    /// A test program that builds the mock app imports `TaskDialogIndirect`, which only version 6 of
    /// the common controls has. This asks the linker for the manifest line the app itself gets from
    /// tauri-build; without it Windows does not start the test program (0xc0000139).
    #[cfg(all(windows, target_env = "msvc"))]
    #[used]
    #[link_section = ".drectve"]
    static COMMON_CONTROLS: [u8; 168] = *b" /MANIFESTDEPENDENCY:\"type='win32' name='Microsoft.Windows.Common-Controls' version='6.0.0.0' processorArchitecture='*' publicKeyToken='6595b64144ccf1df' language='*'\" ";

    fn target() -> String {
        let os = match Os::CURRENT {
            Os::Windows => "windows",
            Os::Mac => "darwin",
            Os::Linux => "linux",
        };
        format!("{os}-{}", std::env::consts::ARCH)
    }

    /// An update server with one release, 9.9.0, on this machine. Returns its `latest.json`.
    fn serve(installer: &'static [u8], signature: &str) -> String {
        use std::io::{Read, Write};
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://{}", listener.local_addr().unwrap());
        let latest = serde_json::json!({
            "version": "9.9.0",
            "platforms": { target(): { "signature": signature, "url": format!("{base}/setup") } },
        })
        .to_string();
        std::thread::spawn(move || {
            for mut stream in listener.incoming().map_while(Result::ok) {
                let mut request = Vec::new();
                let mut byte = [0u8; 1];
                while !request.ends_with(b"\r\n\r\n") && matches!(stream.read(&mut byte), Ok(1)) {
                    request.push(byte[0]);
                }
                let body = if request.starts_with(b"GET /latest.json ") {
                    latest.as_bytes()
                } else {
                    installer
                };
                let _ = write!(
                    stream,
                    "HTTP/1.1 200 OK\r\ncontent-length: {}\r\nconnection: close\r\n\r\n",
                    body.len()
                );
                let _ = stream.write_all(body);
            }
        });
        format!("{base}/latest.json")
    }

    /// A mock app with a backend that runs, looking for updates at `endpoint`.
    fn app(pubkey: &str, endpoint: &str, recorder: Recorder) -> tauri::App<MockRuntime> {
        let mut context = mock_context(noop_assets());
        context.config_mut().plugins.0.insert(
            "updater".into(),
            serde_json::json!({
                "pubkey": pubkey,
                "endpoints": [endpoint],
                "requireSignedVersion": true,
                "dangerousInsecureTransportProtocol": true,
            }),
        );
        mock_builder()
            .plugin(tauri_plugin_updater::Builder::new().build())
            .manage(Found::default())
            .manage(recorder)
            .manage(BackendState::holding_a_process())
            .build(context)
            .unwrap()
    }

    fn check(app: &tauri::App<MockRuntime>) -> Result<Checked, Failure> {
        tauri::async_runtime::block_on(update_check(app.handle().clone()))
    }

    fn install_found(app: &tauri::App<MockRuntime>) -> Result<(), Failure> {
        tauri::async_runtime::block_on(update_install(app.handle().clone()))
    }

    fn backend_runs(app: &tauri::App<MockRuntime>) -> bool {
        let state = app.state::<BackendState>();
        let deadline = Instant::now() + Duration::from_secs(5);
        while !state.holds_a_process() && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        let runs = state.holds_a_process();
        state.stop();
        runs
    }

    #[test]
    fn a_build_without_a_public_key_says_so_and_installs_nothing() {
        let app = app("", "http://127.0.0.1:1/latest.json", recorder(false).0);

        let checked = check(&app).unwrap();

        assert!(
            matches!(checked, Checked::NotConfigured { .. }),
            "{checked:?}"
        );
        assert_eq!(install_found(&app).unwrap_err().code, "update.check_first");
        assert!(backend_runs(&app));
    }

    #[test]
    fn a_server_that_is_not_there_is_a_network_failure() {
        let app = app(
            TEST_PUBKEY,
            "http://127.0.0.1:1/latest.json",
            recorder(false).0,
        );

        assert_eq!(check(&app).unwrap_err().code, "update.unreachable");
        app.state::<BackendState>().stop();
    }

    /// The updater refuses what it downloaded as it unpacks it, so nothing starts.
    #[test]
    fn a_signed_release_gets_past_the_signature_and_a_failed_install_leaves_a_backend_running() {
        let app = app(
            TEST_PUBKEY,
            &serve(NOT_A_PROGRAM, TEST_SIGNATURE),
            recorder(false).0,
        );
        let checked = check(&app).unwrap();
        assert!(matches!(checked, Checked::Available { version, .. } if version == "9.9.0"));

        assert_eq!(install_found(&app).unwrap_err().code, "update.incomplete");

        assert!(backend_runs(&app));
        begin(&app.state::<Recorder>());
    }

    #[test]
    fn a_file_the_key_did_not_sign_is_never_installed() {
        let app = app(
            TEST_PUBKEY,
            &serve(b"another file", TEST_SIGNATURE),
            recorder(false).0,
        );
        check(&app).unwrap();

        assert_eq!(
            install_found(&app).unwrap_err().code,
            "update.bad_signature"
        );
        assert!(backend_runs(&app));
    }

    #[test]
    fn nothing_is_installed_while_a_recording_is_on() {
        let (recorder, stopped) = recorder(false);
        let app = app(TEST_PUBKEY, &serve(NOT_A_PROGRAM, TEST_SIGNATURE), recorder);
        check(&app).unwrap();
        begin(&app.state::<Recorder>());

        assert_eq!(install_found(&app).unwrap_err().code, "update.busy");

        assert!(app.state::<Recorder>().is_on());
        assert!(stopped.try_recv().is_err());
        assert!(backend_runs(&app));
    }

    #[test]
    fn a_backend_that_was_stopped_for_an_install_is_started_again() {
        let app = app(TEST_PUBKEY, "http://127.0.0.1:1/x", recorder(false).0);
        app.state::<BackendState>().stop();
        assert!(!app.state::<BackendState>().holds_a_process());

        sidecar::revive(app.handle());

        assert!(backend_runs(&app));
        drop(long_lived());
    }

    /// Set for the program of its own that tries the install.
    #[cfg(windows)]
    const ALONE: &str = "MMA_TEST_ALONE";
    #[cfg(windows)]
    const TRIED: &str = "the install was tried alone";

    /// The updater runs its step before the start only for bytes it takes for an installer, so this
    /// serves an MSI's first bytes. Nothing can start: the install is tried in a program of its own,
    /// which Windows lets start no other, and where `msiexec` is looked for there is none.
    #[cfg(windows)]
    #[test]
    fn the_backend_is_stopped_before_windows_is_asked_to_start_the_installer() {
        let temp = std::env::temp_dir().join(format!("mma-installer-{}", std::process::id()));
        std::fs::create_dir_all(&temp).unwrap();
        let run = std::process::Command::new(std::env::current_exe().unwrap())
            .args([
                "updater::tests::an_install_tried_in_a_program_of_its_own",
                "--exact",
                "--ignored",
                "--nocapture",
            ])
            .env(ALONE, "1")
            .env("TMP", &temp)
            .env("TEMP", &temp)
            .output()
            .unwrap();
        let _ = std::fs::remove_dir_all(&temp);
        let said = String::from_utf8_lossy(&run.stdout);
        assert!(
            run.status.success() && said.contains(TRIED),
            "{said}{}",
            String::from_utf8_lossy(&run.stderr)
        );
    }

    #[cfg(windows)]
    #[test]
    #[ignore = "run by the_backend_is_stopped_before_windows_is_asked_to_start_the_installer"]
    fn an_install_tried_in_a_program_of_its_own() {
        if std::env::var_os(ALONE).is_none() {
            return;
        }
        let endpoint = serve(NOT_AN_INSTALLER, NOT_AN_INSTALLER_SIGNATURE);
        let app = app(TEST_PUBKEY, &endpoint, recorder(false).0);
        check(&app).unwrap();
        start_no_other_program();
        assert!(
            long_lived().spawn().is_err(),
            "a program still starts, so an installer could"
        );
        let nowhere = std::env::temp_dir().join("no-windows-here");
        assert!(!nowhere.exists());
        std::env::set_var("SYSTEMROOT", &nowhere);

        let refused = install_found(&app).unwrap_err();

        assert_eq!(refused.code, "update.incomplete");
        assert!(
            !app.state::<BackendState>().holds_a_process(),
            "Windows was asked to start the installer while the backend still ran"
        );
        println!("{TRIED}");
    }

    /// Puts this process in a job that holds one process, for as long as the process lives.
    #[cfg(windows)]
    fn start_no_other_program() {
        use windows_sys::Win32::System::JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectBasicLimitInformation,
            SetInformationJobObject, JOBOBJECT_BASIC_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_ACTIVE_PROCESS,
        };
        use windows_sys::Win32::System::Threading::GetCurrentProcess;
        // SAFETY: plain Win32 calls with a zeroed, correctly sized info struct. The job handle stays
        // open until the process ends.
        unsafe {
            let job = CreateJobObjectW(std::ptr::null(), std::ptr::null());
            assert!(!job.is_null());
            let mut limit: JOBOBJECT_BASIC_LIMIT_INFORMATION = std::mem::zeroed();
            limit.LimitFlags = JOB_OBJECT_LIMIT_ACTIVE_PROCESS;
            limit.ActiveProcessLimit = 1;
            let size = std::mem::size_of_val(&limit) as u32;
            assert!(
                SetInformationJobObject(
                    job,
                    JobObjectBasicLimitInformation,
                    (&raw const limit).cast(),
                    size
                ) != 0
            );
            assert!(AssignProcessToJobObject(job, GetCurrentProcess()) != 0);
        }
    }

    #[test]
    fn each_failure_of_the_updater_has_its_own_code_and_no_library_wording() {
        let html = serde_json::from_str::<serde_json::Value>("<html>").unwrap_err();
        let mismatch = Error::SignedVersionMismatch {
            signed: "0.1.0".into(),
            announced: "0.2.0".into(),
        };
        for (error, code) in [
            (Error::Serialization(html), "update.not_update_info"),
            (Error::ReleaseNotFound, "update.not_update_info"),
            (Error::Network("status: 404".into()), "update.unreachable"),
            (Error::SignatureUtf8("x".into()), "update.bad_signature"),
            (Error::MissingSignedVersion, "update.bad_signature"),
            (mismatch, "update.bad_signature"),
            (Error::PackageInstallFailed, "update.not_authorized"),
            (Error::UnsupportedArch, "update.incomplete"),
        ] {
            let failure = worded(Os::Linux, &error);
            assert_eq!(failure.code, code);
            assert!(!failure.message.contains(&error.to_string()));
        }
    }

    #[test]
    fn a_download_with_no_data_is_cut_off_and_data_keeps_it_alive() {
        tauri::async_runtime::block_on(async {
            let last = Arc::new(Mutex::new(Instant::now()));
            let start = Instant::now();
            let touch = Arc::clone(&last);
            let feeder = tauri::async_runtime::spawn(async move {
                for _ in 0..4 {
                    tokio::time::sleep(Duration::from_millis(100)).await;
                    *touch.lock().unwrap() = Instant::now();
                }
            });
            stalled(&last, Duration::from_millis(200)).await;
            feeder.await.unwrap();
            assert!(start.elapsed() >= Duration::from_millis(550));
        });
    }
}
