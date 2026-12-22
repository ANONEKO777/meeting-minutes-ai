//! Records silence, or a sound file. With `MMA_STAND_IN_CAPTURE` set, a debug build uses this
//! instead of the real engine, so the window can be tried without opening a microphone. When it
//! names a file of 16 kHz mono 16-bit samples, that is what both tracks hear first.

use std::fs::{self, File};
use std::io::Write;
use std::path::Path;
use std::sync::mpsc::{channel, RecvTimeoutError, Sender};
use std::thread::JoinHandle;
use std::time::Duration;

use super::{Access, App, Capture, Device, Levels, News, Request, Session, Sources, Stopped, Tell};
use crate::failure::Failure;

const STEP_MS: u64 = 100;
const STEP: [u8; 16 * 2 * STEP_MS as usize] = [0; 16 * 2 * STEP_MS as usize];

pub struct StandIn;

struct Recording {
    end: Sender<()>,
    thread: JoinHandle<std::io::Result<u64>>,
}

impl Capture for StandIn {
    fn sources(&self) -> Result<Sources, Failure> {
        let device = |id: &str, name: &str| Device {
            id: id.into(),
            name: name.into(),
        };
        Ok(Sources {
            microphone_access: Access::Granted,
            output_access: Access::Granted,
            app_access: Access::Granted,
            microphones: vec![device("mic", "測試麥克風（無聲）")],
            outputs: vec![device("output", "測試喇叭（無聲）")],
            apps: vec![App {
                id: "1".into(),
                name: "測試 App（無聲）".into(),
                playing: false,
            }],
        })
    }

    fn start(&self, request: Request, tell: Tell) -> Result<Box<dyn Session>, Failure> {
        let folder = request.folder;
        let mut tracks = Vec::new();
        for (name, on) in [
            ("mic.pcm", request.microphone.is_some()),
            ("system.pcm", request.system.is_some()),
        ] {
            if on {
                tracks.push(File::create(folder.join(name)).map_err(failed)?);
            }
        }
        let sound = std::env::var_os("MMA_STAND_IN_CAPTURE")
            .and_then(|path| fs::read(path).ok())
            .unwrap_or_default();
        state(&folder, "recording").map_err(failed)?;
        let (end, ended) = channel();
        let thread = std::thread::spawn(move || {
            let mut ms = 0;
            let mut heard = sound.as_chunks::<{ STEP.len() }>().0.iter();
            while ended.recv_timeout(Duration::from_millis(STEP_MS))
                == Err(RecvTimeoutError::Timeout)
            {
                let step = heard.next().unwrap_or(&STEP);
                for track in &mut tracks {
                    track.write_all(step)?;
                }
                ms += STEP_MS;
                let level = step
                    .as_chunks()
                    .0
                    .iter()
                    .map(|sample| i16::from_le_bytes(*sample).unsigned_abs())
                    .max()
                    .map_or(0.0, |peak| f32::from(peak) / 32768.0);
                tell(News::Levels(Levels {
                    mic: level,
                    system: level,
                }));
            }
            state(&folder, "stopped")?;
            Ok(ms)
        });
        Ok(Box::new(Recording { end, thread }))
    }
}

impl Session for Recording {
    fn stop(self: Box<Self>) -> Stopped {
        drop(self.end);
        let written = self.thread.join().expect("the stand-in does not panic");
        let (duration_ms, problem) = match written {
            Ok(ms) => (ms, None),
            Err(error) => (0, Some(failed(error))),
        };
        Stopped {
            duration_ms,
            dropped_ms: 0,
            problem,
        }
    }
}

fn failed(error: std::io::Error) -> Failure {
    Failure::new("capture.failed", format!("無法寫入錄音：{error}"))
}

fn state(folder: &Path, state: &str) -> std::io::Result<()> {
    let json = serde_json::json!({ "schema_version": 1, "state": state, "dropped_ms": 0 });
    fs::write(folder.join("recording.json.tmp"), json.to_string())?;
    fs::rename(
        folder.join("recording.json.tmp"),
        folder.join("recording.json"),
    )
}
