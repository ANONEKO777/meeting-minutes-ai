//! Closing the window while a recording is on. The window asks first, in a dialog this file puts in
//! the page, so the question comes whatever the page itself does. A page that does not answer cannot
//! keep the window open for good: the recording is then stopped and saved, and the window closes.

use std::sync::{Mutex, PoisonError};
use std::time::{Duration, Instant};
use tauri::{AppHandle, CloseRequestApi, Manager, Runtime, WebviewWindow};

use crate::failure::Failure;
use crate::recorder::{blocking, Recorder};

const ASK: &str = include_str!("closing.js");

/// How long the page gets to show the question before it counts as hung. A second click on the close
/// button within this time does nothing.
const ANSWERS_WITHIN: Duration = Duration::from_secs(3);

/// When the question was sent to a page that has not shown it yet.
#[derive(Default)]
pub struct Asked(Mutex<Option<Instant>>);

impl Asked {
    fn since(&self) -> std::sync::MutexGuard<'_, Option<Instant>> {
        self.0.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

#[derive(Debug, PartialEq)]
enum Next {
    Close,
    Ask,
    Wait,
    SaveAndClose,
}

fn next(recording: bool, unanswered_for: Option<Duration>) -> Next {
    match unanswered_for {
        _ if !recording => Next::Close,
        None => Next::Ask,
        Some(waited) if waited < ANSWERS_WITHIN => Next::Wait,
        Some(_) => Next::SaveAndClose,
    }
}

pub fn requested<R: Runtime>(window: &WebviewWindow<R>, api: &CloseRequestApi) {
    let app = window.app_handle();
    let asked = app.state::<Asked>();
    let unanswered_for = asked.since().map(|at| at.elapsed());
    let next = next(app.state::<Recorder>().is_on(), unanswered_for);
    if next == Next::Close {
        return;
    }
    api.prevent_close();
    match next {
        Next::Close | Next::Wait => {}
        Next::Ask => {
            *asked.since() = Some(Instant::now());
            let app = app.clone();
            let sent = window.eval_with_callback(ASK, move |shown| {
                if shown == r#""asked""# {
                    *app.state::<Asked>().since() = None;
                }
            });
            if let Err(error) = sent {
                eprintln!("could not ask before closing: {error}");
            }
        }
        Next::SaveAndClose => {
            let window = window.clone();
            std::thread::spawn(move || {
                window.state::<Recorder>().stop_unseen();
                let _ = window.destroy();
            });
        }
    }
}

/// The dialog's answer. When the recording does not end cleanly the window stays, to say so, and a
/// second call closes it.
#[tauri::command]
pub async fn stop_and_close(app: AppHandle, window: WebviewWindow) -> Result<(), Failure> {
    let stopped = blocking(move || Ok(app.state::<Recorder>().stop())).await?;
    if let Some(problem) = stopped.and_then(|stopped| stopped.problem) {
        return Err(problem);
    }
    window
        .destroy()
        .map_err(|error| Failure::new("shell.not_closed", format!("無法關閉視窗：{error}")))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_window_that_records_asks_before_it_closes_and_any_other_closes_at_once() {
        assert_eq!(next(false, None), Next::Close);
        assert_eq!(next(true, None), Next::Ask);
        assert_eq!(next(false, Some(Duration::from_secs(9))), Next::Close);
    }

    #[test]
    fn a_page_that_never_shows_the_question_cannot_keep_the_window_open() {
        assert_eq!(next(true, Some(Duration::from_millis(200))), Next::Wait);
        assert_eq!(next(true, Some(ANSWERS_WITHIN)), Next::SaveAndClose);
    }
}
