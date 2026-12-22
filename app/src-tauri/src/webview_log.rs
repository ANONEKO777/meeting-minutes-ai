//! Writes down that a process of WebView2 failed, so that a report of a window that went blank or
//! closed has something to read.

use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use webview2_com::Microsoft::Web::WebView2::Win32::{
    ICoreWebView2ProcessFailedEventArgs, ICoreWebView2ProcessFailedEventArgs2,
    COREWEBVIEW2_PROCESS_FAILED_KIND,
};
use webview2_com::ProcessFailedEventHandler;
use windows::core::Interface;

const LOG: &str = "webview-failures.log";

/// The names of `COREWEBVIEW2_PROCESS_FAILED_KIND`, in the order of its values.
const KINDS: [&str; 10] = [
    "browser exited",
    "renderer exited",
    "renderer unresponsive",
    "frame renderer exited",
    "utility exited",
    "sandbox helper exited",
    "gpu exited",
    "plugin exited",
    "plugin broker exited",
    "unknown process exited",
];

/// Adds a line to the log in `user_data` each time a process of the window's WebView2 fails.
pub fn watch(window: &tauri::WebviewWindow, user_data: PathBuf) {
    let hooked = window.with_webview(move |webview| {
        let handler = ProcessFailedEventHandler::create(Box::new(move |_, args| {
            let Some(args) = args else { return Ok(()) };
            let at = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(0, |since| since.as_secs());
            if let Err(error) = append(&user_data, &described(at, &args)) {
                eprintln!("could not record that a WebView2 process failed: {error}");
            }
            Ok(())
        }));
        let mut token = 0;
        // SAFETY: both are calls into WebView2 on the thread that owns it, which `with_webview` runs on.
        let added = unsafe {
            webview
                .controller()
                .CoreWebView2()
                .and_then(|core| core.add_ProcessFailed(&handler, &mut token))
        };
        if let Err(error) = added {
            eprintln!("could not watch the WebView2 processes: {error}");
        }
    });
    if let Err(error) = hooked {
        eprintln!("could not watch the WebView2 processes: {error}");
    }
}

fn described(at: u64, args: &ICoreWebView2ProcessFailedEventArgs) -> String {
    let mut kind = COREWEBVIEW2_PROCESS_FAILED_KIND(-1);
    // SAFETY: plain getters that write into a local of the type they ask for.
    let _ = unsafe { args.ProcessFailedKind(&mut kind) };
    let exit_code = args
        .cast::<ICoreWebView2ProcessFailedEventArgs2>()
        .ok()
        .and_then(|more| {
            let mut code = 0;
            // SAFETY: as above.
            unsafe { more.ExitCode(&mut code) }.ok().map(|()| code)
        });
    line(at, kind.0, exit_code)
}

fn line(at: u64, kind: i32, exit_code: Option<i32>) -> String {
    let name = usize::try_from(kind)
        .ok()
        .and_then(|k| KINDS.get(k))
        .copied()
        .unwrap_or("unnamed");
    let code = exit_code.map_or_else(|| "unknown".to_owned(), |c| format!("{c} (0x{c:08X})"));
    format!("unix_time={at} kind={kind} ({name}) exit_code={code}")
}

fn append(user_data: &Path, line: &str) -> std::io::Result<()> {
    std::fs::create_dir_all(user_data)?;
    let mut file = std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(user_data.join(LOG))?;
    writeln!(file, "{line}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_line_names_the_process_kind_and_the_exit_code() {
        assert_eq!(
            line(7, 1, Some(-1073741819)),
            "unix_time=7 kind=1 (renderer exited) exit_code=-1073741819 (0xC0000005)"
        );
        assert_eq!(
            line(7, 42, None),
            "unix_time=7 kind=42 (unnamed) exit_code=unknown"
        );
    }

    #[test]
    fn each_failure_adds_a_line_and_keeps_the_earlier_ones() {
        let dir = std::env::temp_dir().join(format!("mma-webview-log-{}", std::process::id()));
        append(&dir, "first").unwrap();
        append(&dir, "second").unwrap();
        let text = std::fs::read_to_string(dir.join(LOG)).unwrap();
        std::fs::remove_dir_all(dir).unwrap();
        assert_eq!(text, "first\nsecond\n");
    }
}
