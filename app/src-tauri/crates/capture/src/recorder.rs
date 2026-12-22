//! Joins two tracks on one time line and writes them. It has no thread and no clock of its own.

use std::{path::Path, sync::Arc, time::Duration};

use crate::{
    CaptureError, Levels, SAMPLE_RATE, Summary, Track,
    align::Aligner,
    files::RecordingFiles,
    platform::{Lost, Packet, Time},
};

/// A track with no packet for this many calls of `advance` is taken to be silent. It counts calls
/// and not time, so that after the whole program stood still the packets get in first.
const QUIET_CALLS: u32 = 5;
/// How far behind the present a silent track is filled.
const QUIET_DELAY: Duration = Duration::from_millis(500);
/// No track holds the other one back longer than this.
const MAX_DELAY: Duration = Duration::from_secs(2);
const BLOCK: u64 = SAMPLE_RATE as u64;

pub(crate) struct Recorder {
    origin: Time,
    files: RecordingFiles,
    tracks: [Input; 2],
    lost: Arc<Lost>,
}

struct Input {
    recorded: bool,
    aligner: Aligner,
    quiet_calls: u32,
}

impl Recorder {
    pub fn create(
        folder: &Path,
        recorded: [bool; 2],
        origin: Time,
        lost: Arc<Lost>,
    ) -> Result<Self, CaptureError> {
        Ok(Self {
            origin,
            files: RecordingFiles::create(folder)?,
            tracks: recorded.map(|recorded| Input {
                recorded,
                aligner: Aligner::new(origin),
                quiet_calls: 0,
            }),
            lost,
        })
    }

    pub fn accept(&mut self, track: Track, packet: &Packet) {
        let input = &mut self.tracks[track as usize];
        input.quiet_calls = 0;
        let late = input.aligner.push(packet);
        self.lost.add(samples_to_duration(late));
    }

    /// Writes everything both tracks are sure about. Call it about ten times a second.
    pub fn advance(&mut self, now: Time) -> Result<Levels, CaptureError> {
        let mut sure = self.sample_at(now);
        for input in self.tracks.iter_mut().filter(|input| input.recorded) {
            input.quiet_calls += 1;
            let silent_until = if input.quiet_calls > QUIET_CALLS {
                sample_at(self.origin, now - QUIET_DELAY)
            } else {
                0
            };
            sure = sure.min(input.aligner.placed().max(silent_until));
        }
        let levels = self.write_until(sure.max(self.sample_at(now - MAX_DELAY)))?;
        self.files.save_dropped(self.lost.ms());
        Ok(levels)
    }

    /// Ends the recording at `end`, or closes it as it is after `failure`.
    pub fn finish(mut self, end: Time, failure: Option<CaptureError>) -> Summary {
        let failure = failure.or_else(|| self.write_until(self.sample_at(end)).err());
        let dropped_ms = self.lost.ms();
        let duration_ms = self.files.samples() * 1000 / u64::from(SAMPLE_RATE);
        let closed = self.files.finish(dropped_ms).map_err(CaptureError::Storage);
        Summary {
            duration_ms,
            dropped_ms,
            failure: failure.or(closed.err()),
        }
    }

    fn write_until(&mut self, end: u64) -> Result<Levels, CaptureError> {
        let mut peaks = [0.0f32; 2];
        while self.files.samples() < end {
            let count = (end - self.files.samples()).min(BLOCK) as usize;
            let [mic, system] = &mut self.tracks;
            let block = [mic.aligner.take(count), system.aligner.take(count)];
            for (peak, samples) in peaks.iter_mut().zip(&block) {
                *peak = samples
                    .iter()
                    .fold(*peak, |peak, sample| peak.max(sample.abs()));
            }
            self.files
                .append([&block[0], &block[1]])
                .map_err(CaptureError::Storage)?;
        }
        Ok(Levels {
            mic: peaks[0].min(1.0),
            system: peaks[1].min(1.0),
        })
    }

    fn sample_at(&self, time: Time) -> u64 {
        sample_at(self.origin, time)
    }
}

fn sample_at(origin: Time, time: Time) -> u64 {
    (time.seconds_since(origin) * f64::from(SAMPLE_RATE)).max(0.0) as u64
}

fn samples_to_duration(samples: u64) -> Duration {
    Duration::from_secs_f64(samples as f64 / f64::from(SAMPLE_RATE))
}

#[cfg(test)]
mod tests {
    use std::{fs, path::Path};

    use super::*;
    use crate::platform::Timing;

    const ORIGIN: Time = Time(7_000_000_000);

    fn after(ms: u64) -> Time {
        ORIGIN + Duration::from_millis(ms)
    }

    fn packet(ms: u64, value: f32) -> Packet {
        Packet {
            time: after(ms),
            timing: Timing::Device,
            rate: 48_000,
            samples: vec![value; 480],
        }
    }

    fn read(folder: &Path, track: Track) -> Vec<i16> {
        let bytes = fs::read(folder.join(track.file_name())).unwrap();
        bytes
            .as_chunks()
            .0
            .iter()
            .map(|pair| i16::from_le_bytes(*pair))
            .collect()
    }

    fn status(folder: &Path) -> serde_json::Value {
        serde_json::from_slice(&fs::read(folder.join("recording.json")).unwrap()).unwrap()
    }

    fn recorder(folder: &Path, recorded: [bool; 2]) -> Recorder {
        Recorder::create(folder, recorded, ORIGIN, Arc::default()).unwrap()
    }

    #[test]
    fn a_silent_track_grows_with_the_other_one() {
        let folder = tempfile::tempdir().unwrap();
        let mut recorder = recorder(folder.path(), [true, true]);
        for tick in 0..50 {
            for part in 0..10 {
                recorder.accept(Track::Mic, &packet(tick * 100 + part * 10, 0.25));
            }
            recorder.advance(after(tick * 100 + 100)).unwrap();
            let [mic, system] =
                [Track::Mic, Track::System].map(|track| read(folder.path(), track).len());
            assert_eq!(mic, system);
            if tick > 5 {
                assert!(
                    mic as u64 >= (tick * 100 - 500) * 16,
                    "{mic} at tick {tick}"
                );
            }
        }
        assert_eq!(status(folder.path())["state"], "recording");

        let summary = recorder.finish(after(5000), None);
        assert_eq!((summary.duration_ms, summary.dropped_ms), (5000, 0));
        assert!(summary.failure.is_none());
        assert!(
            read(folder.path(), Track::Mic)[100..79_900]
                .iter()
                .all(|x| (8191..=8193).contains(x))
        );
        assert!(read(folder.path(), Track::System).iter().all(|x| *x == 0));
        assert_eq!(
            status(folder.path()),
            serde_json::json!({"schema_version": 1, "state": "stopped", "dropped_ms": 0})
        );
    }

    #[test]
    fn audio_held_back_while_the_program_stood_still_is_kept() {
        let folder = tempfile::tempdir().unwrap();
        let mut recorder = recorder(folder.path(), [true, false]);
        for ms in (0..1000).step_by(10) {
            recorder.accept(Track::Mic, &packet(ms, 0.25));
        }
        recorder.advance(after(1000)).unwrap();
        recorder.advance(after(1900)).unwrap();
        for ms in (1000..2000).step_by(10) {
            recorder.accept(Track::Mic, &packet(ms, 0.25));
        }
        let summary = recorder.finish(after(2000), None);
        assert_eq!(summary.dropped_ms, 0);
        assert!(
            read(folder.path(), Track::Mic)[100..31_900]
                .iter()
                .all(|x| *x > 8000)
        );
    }

    #[test]
    fn a_long_sleep_is_silence_on_both_tracks() {
        let folder = tempfile::tempdir().unwrap();
        let mut recorder = recorder(folder.path(), [true, true]);
        recorder.accept(Track::Mic, &packet(0, 0.25));
        recorder.accept(Track::Mic, &packet(600_000, 0.25));
        recorder.advance(after(600_100)).unwrap();
        let summary = recorder.finish(after(600_100), None);
        assert_eq!((summary.duration_ms, summary.dropped_ms), (600_100, 0));
        let mic = read(folder.path(), Track::Mic);
        assert!(mic[200..9_599_900].iter().all(|x| *x == 0));
        assert!(mic[9_600_050] > 8000);
    }

    #[test]
    fn a_recording_is_never_overwritten() {
        let folder = tempfile::tempdir().unwrap();
        fs::write(folder.path().join("system.pcm"), [1, 2]).unwrap();
        let error = Recorder::create(folder.path(), [true, true], ORIGIN, Arc::default())
            .err()
            .unwrap();
        assert_eq!(error.code(), "capture_already_recorded");
        assert_eq!(fs::read(folder.path().join("system.pcm")).unwrap(), [1, 2]);
    }

    #[test]
    #[cfg(windows)]
    fn a_failed_write_keeps_both_tracks_equal() {
        let folder = tempfile::tempdir().unwrap();
        let mut recorder = recorder(folder.path(), [true, true]);
        for ms in (0..2000).step_by(10) {
            recorder.accept(Track::Mic, &packet(ms, 0.25));
            recorder.accept(Track::System, &packet(ms, 0.25));
        }
        recorder.advance(after(1000)).unwrap();
        let written = read(folder.path(), Track::Mic).len();

        // On Windows another program's lock makes the write of this one track fail.
        let system = fs::OpenOptions::new()
            .write(true)
            .open(folder.path().join("system.pcm"))
            .unwrap();
        system.lock().unwrap();
        let failure = recorder.advance(after(2000)).err().unwrap();
        assert_eq!(failure.code(), "capture_storage");
        let summary = recorder.finish(after(2000), Some(failure));
        drop(system);

        assert!(summary.failure.is_some());
        assert_eq!(summary.duration_ms, written as u64 / 16);
        for track in [Track::Mic, Track::System] {
            assert_eq!(read(folder.path(), track).len(), written);
        }
        assert_eq!(status(folder.path())["state"], "stopped");
    }

    #[test]
    #[ignore = "needs CAPTURE_SMALL_DISK, a folder on a disk of about a megabyte"]
    fn a_full_disk_ends_the_recording_and_keeps_it() {
        let folder = std::path::PathBuf::from(std::env::var("CAPTURE_SMALL_DISK").unwrap());
        let mut recorder = recorder(&folder, [true, false]);
        let mut failure = None;
        for ms in (0..60_000).step_by(100) {
            for part in (0..100).step_by(10) {
                recorder.accept(Track::Mic, &packet(ms + part, 0.25));
            }
            failure = recorder.advance(after(ms + 100)).err();
            if failure.is_some() {
                break;
            }
        }
        assert_eq!(failure.as_ref().unwrap().code(), "capture_disk_full");
        let summary = recorder.finish(after(60_000), failure);
        println!("{summary:?}");
        let [mic, system] = [Track::Mic, Track::System].map(|track| read(&folder, track));
        assert_eq!(mic.len(), system.len());
        assert_eq!(mic.len() as u64 / 16, summary.duration_ms);
        assert!(mic[100..].iter().all(|x| *x > 8000));
        assert_eq!(status(&folder)["state"], "stopped");
    }

    /// Two devices hear the same tone through clocks that drift apart, for three hours.
    #[test]
    #[ignore = "writes 700 MB; run with --release"]
    fn three_hours_stay_aligned_in_steady_memory() {
        const HOURS: u64 = 3;
        const TONE: f64 = 440.0;
        let folder = tempfile::tempdir().unwrap();
        let mut recorder = recorder(folder.path(), [true, true]);
        let clocks = [(48_000u32, 1.0 + 100e-6), (44_100u32, 1.0 - 100e-6)];
        let mut sent = [0u64; 2];
        let turn = |seconds: f64| seconds * TONE * std::f64::consts::TAU;
        for tick in 1..=HOURS * 36_000 {
            let now = tick as f64 / 10.0;
            for (track, sent) in [Track::Mic, Track::System].into_iter().zip(&mut sent) {
                let (rate, error) = clocks[track as usize];
                let real_rate = f64::from(rate) * error;
                let length = u64::from(rate / 100);
                while (*sent + length) as f64 / real_rate <= now {
                    let samples = (*sent..*sent + length)
                        .map(|n| 0.5 * turn(n as f64 / real_rate).sin() as f32)
                        .collect();
                    let packet = Packet {
                        time: Time(ORIGIN.0 + (*sent as f64 / real_rate * 1e9) as i64),
                        timing: Timing::Device,
                        rate,
                        samples,
                    };
                    recorder.accept(track, &packet);
                    *sent += length;
                }
            }
            recorder.advance(after(tick * 100)).unwrap();
            if tick == 600 || tick % 36_000 == 0 {
                println!("after {now:.0} s: {} MB in use", memory_mb());
            }
        }
        let summary = recorder.finish(after(HOURS * 3_600_000), None);
        println!("{summary:?}");
        assert_eq!(
            (summary.duration_ms, summary.dropped_ms),
            (HOURS * 3_600_000, 0)
        );

        let mut worst = [0.0f64; 2];
        for (track, worst) in [Track::Mic, Track::System].into_iter().zip(&mut worst) {
            let samples = read(folder.path(), track);
            for (index, stretch) in samples.as_chunks::<1600>().0.iter().enumerate().skip(1) {
                let (mut sine, mut cosine) = (0.0, 0.0);
                for (n, sample) in stretch.iter().enumerate() {
                    let phase = turn((index * 1600 + n) as f64 / 16_000.0);
                    sine += f64::from(*sample) * phase.sin();
                    cosine += f64::from(*sample) * phase.cos();
                }
                *worst = worst.max((cosine.atan2(sine) / turn(1.0)).abs());
            }
        }
        println!(
            "worst time error: {:.3} ms and {:.3} ms",
            worst[0] * 1e3,
            worst[1] * 1e3
        );
        assert!(worst.iter().all(|worst| *worst < 0.001));
    }

    #[cfg(not(windows))]
    fn memory_mb() -> u64 {
        0
    }

    #[cfg(windows)]
    fn memory_mb() -> u64 {
        use windows::Win32::System::{
            ProcessStatus::{GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS},
            Threading::GetCurrentProcess,
        };
        let mut counters = PROCESS_MEMORY_COUNTERS::default();
        let size = size_of_val(&counters) as u32;
        unsafe { GetProcessMemoryInfo(GetCurrentProcess(), &mut counters, size) }.unwrap();
        counters.PagefileUsage as u64 / 1_000_000
    }
}
