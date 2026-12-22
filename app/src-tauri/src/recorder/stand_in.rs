//! Records silence. With `MMA_STAND_IN_CAPTURE` set, a debug build uses this instead of the real
//! engine, so the window can be tried without opening a microphone.

use std::fs::{self, File};
use std::io::Write;
use std::path::Path;
use std::sync::mpsc::{channel, RecvTimeoutError, Sender};
use std::thread::JoinHandle;
use std::time::Duration;

use super::{
    App, Capture, Device, Levels, News, Problem, Request, Session, Sources, Stopped, Tell,
};
use crate::failure::Failure;

const STEP_MS: u64 = 100;
const STEP: [u8; 16 * 2 * STEP_MS as usize] = [0; 16 * 2 * STEP_MS as usize];

pub struct Silence;

struct Recording {
    end: Sender<()>,
    thread: JoinHandle<std::io::Result<u64>>,
}

impl Capture for Silence {
    fn sources(&self) -> Result<Sources, Problem> {
        let device = |id: &str, name: &str| Device {
            id: id.into(),
            name: name.into(),
        };
        Ok(Sources {
            microphones: vec![device("mic", "測試麥克風（無聲）")],
            outputs: vec![device("output", "測試喇叭（無聲）")],
            apps: vec![App {
                pid: 1,
                name: "測試 App（無聲）".into(),
            }],
            problems: Vec::new(),
        })
    }

    fn start(&self, request: &Request, tell: Tell) -> Result<Box<dyn Session>, Problem> {
        let folder = request.folder.clone();
        let mut tracks = Vec::new();
        for (name, on) in [
            ("mic.pcm", request.microphone.is_some()),
            ("system.pcm", request.system.is_some()),
        ] {
            if on {
                tracks.push(File::create(folder.join(name)).map_err(failed)?);
            }
        }
        state(&folder, "recording").map_err(failed)?;
        let (end, ended) = channel();
        let thread = std::thread::spawn(move || {
            let mut ms = 0;
            while ended.recv_timeout(Duration::from_millis(STEP_MS))
                == Err(RecvTimeoutError::Timeout)
            {
                for track in &mut tracks {
                    track.write_all(&STEP)?;
                }
                ms += STEP_MS;
                tell(News::Levels(Levels {
                    mic: 0.0,
                    system: 0.0,
                }));
            }
            state(&folder, "stopped")?;
            Ok(ms)
        });
        Ok(Box::new(Recording { end, thread }))
    }
}

impl Session for Recording {
    fn stop(self: Box<Self>) -> Result<Stopped, Problem> {
        drop(self.end);
        let duration_ms = self
            .thread
            .join()
            .expect("the stand-in does not panic")
            .map_err(failed)?;
        Ok(Stopped {
            duration_ms,
            dropped_ms: 0,
        })
    }
}

fn failed(error: std::io::Error) -> Problem {
    Problem::Other(Failure::new(
        "capture.failed",
        format!("無法寫入錄音：{error}"),
    ))
}

fn state(folder: &Path, state: &str) -> std::io::Result<()> {
    let json = serde_json::json!({ "schema_version": 1, "state": state, "dropped_ms": 0 });
    fs::write(folder.join("recording.json.tmp"), json.to_string())?;
    fs::rename(
        folder.join("recording.json.tmp"),
        folder.join("recording.json"),
    )
}
