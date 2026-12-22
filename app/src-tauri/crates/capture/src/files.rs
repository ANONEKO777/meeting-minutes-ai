//! The files of one recording, as `docs/SPEC.md` section 2 describes them.

use std::{
    fs::{self, File, OpenOptions},
    io::{self, Write},
    path::{Path, PathBuf},
    thread,
    time::Duration,
};

use crate::{CaptureError, SAMPLE_RATE, Track};

const SAMPLE_BYTES: u64 = 2;

pub(crate) struct RecordingFiles {
    folder: PathBuf,
    tracks: [File; 2],
    samples: u64,
    synced: u64,
    saved_dropped_ms: u64,
}

impl RecordingFiles {
    pub fn create(folder: &Path) -> Result<Self, CaptureError> {
        // Not append mode: on Windows a file opened that way cannot be cut back after a failed write.
        let create = |track: Track| {
            OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(folder.join(track.file_name()))
                .map_err(|error| match error.kind() {
                    io::ErrorKind::AlreadyExists => CaptureError::AlreadyRecorded,
                    _ => CaptureError::Storage(error),
                })
        };
        let mut files = Self {
            folder: folder.to_owned(),
            tracks: [create(Track::Mic)?, create(Track::System)?],
            samples: 0,
            synced: 0,
            saved_dropped_ms: 0,
        };
        files
            .save_status("recording", 0)
            .map_err(CaptureError::Storage)?;
        Ok(files)
    }

    pub fn samples(&self) -> u64 {
        self.samples
    }

    /// Adds the same stretch to both tracks. After an error both hold what they held before.
    pub fn append(&mut self, block: [&[f32]; 2]) -> io::Result<()> {
        debug_assert_eq!(block[0].len(), block[1].len());
        let result = self
            .tracks
            .iter_mut()
            .zip(block)
            .try_for_each(|(file, samples)| file.write_all(&to_s16le(samples)));
        if let Err(error) = result {
            for file in &self.tracks {
                file.set_len(self.samples * SAMPLE_BYTES)?;
            }
            return Err(error);
        }
        self.samples += block[0].len() as u64;
        if self.samples - self.synced >= u64::from(SAMPLE_RATE) {
            for file in &self.tracks {
                file.sync_data()?;
            }
            self.synced = self.samples;
        }
        Ok(())
    }

    /// Saves a changed count. A reader may hold the file for a moment, so a failure waits for the
    /// next call.
    pub fn save_dropped(&mut self, dropped_ms: u64) {
        if dropped_ms != self.saved_dropped_ms {
            let _ = self.save_status("recording", dropped_ms);
        }
    }

    pub fn finish(mut self, dropped_ms: u64) -> io::Result<()> {
        let synced = self.tracks.iter().try_for_each(File::sync_data);
        let mut saved = self.save_status("stopped", dropped_ms);
        for _ in 0..20 {
            if saved.is_ok() {
                break;
            }
            thread::sleep(Duration::from_millis(50));
            saved = self.save_status("stopped", dropped_ms);
        }
        saved.and(synced)
    }

    fn save_status(&mut self, state: &str, dropped_ms: u64) -> io::Result<()> {
        let temporary = self.folder.join("recording.json.tmp");
        fs::write(
            &temporary,
            format!(r#"{{"schema_version":1,"state":"{state}","dropped_ms":{dropped_ms}}}"#),
        )?;
        fs::rename(&temporary, self.folder.join("recording.json"))?;
        self.saved_dropped_ms = dropped_ms;
        Ok(())
    }
}

fn to_s16le(samples: &[f32]) -> Vec<u8> {
    samples
        .iter()
        .flat_map(|sample| ((sample * 32768.0).round() as i16).to_le_bytes())
        .collect()
}
