//! Records a program of our own through the real process loopback. It plays a quiet tone on the
//! speakers. Windows drops up to a quarter of a second when the recorded app opens a stream, so
//! sound is only compared from the second part on. It opens no microphone and does not hear any other program.
//!
//! ```sh
//! cargo build --release --examples
//! cargo test --release --lib process_loopback -- --ignored --nocapture --test-threads 1
//! ```

use std::{
    fs,
    io::{BufRead, BufReader},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::Arc,
    thread,
    time::{Duration, Instant},
};

use super::Current;
use crate::{
    Event, SAMPLE_RATE, Session, Track,
    platform::{Source, Time},
    session::start_tracks,
};

#[path = "../../tests/support/signal.rs"]
mod signal;

struct Player(Child);

impl Player {
    fn start(arguments: &[&str]) -> Self {
        let mut target: PathBuf = std::env::current_exe().unwrap();
        target.pop();
        target.pop();
        let child = Command::new(target.join("examples/test_player.exe"))
            .args(arguments)
            .stdout(Stdio::piped())
            .spawn()
            .expect("build the examples first");
        Self(child)
    }

    fn source(&self) -> Option<Source> {
        Some(Source::App(self.0.id().to_string()))
    }

    /// When each part was heard, by the clock of the output device.
    fn heard(&mut self) -> Vec<Time> {
        BufReader::new(self.0.stdout.take().unwrap())
            .lines()
            .map(|line| {
                let line = line.unwrap();
                let (start, spread) = line.split_once(' ').unwrap();
                println!(
                    "  player clock spread: {} us",
                    spread.parse::<i64>().unwrap() / 1000
                );
                Time(start.parse().unwrap())
            })
            .collect()
    }
}

impl Drop for Player {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

fn record(folder: &Path, sources: [Option<Source>; 2]) -> Session {
    start_tracks(Arc::new(Current::default()), folder.to_owned(), sources).unwrap()
}

fn read(folder: &Path, track: Track) -> Vec<f64> {
    let bytes = fs::read(folder.join(track.file_name())).unwrap();
    bytes
        .as_chunks()
        .0
        .iter()
        .map(|pair| f64::from(i16::from_le_bytes(*pair)) / 32768.0)
        .collect()
}

struct Match {
    /// How much later the part is in the file than expected.
    late_ms: f64,
    level_db: f64,
    /// What is left after the expected sound is taken away, against the sound itself.
    residue_db: f64,
}

/// Finds one part near `expected` seconds.
fn find(samples: &[f64], expected: f64) -> Match {
    let rate = f64::from(SAMPLE_RATE);
    let from = ((expected - 0.3).max(0.0) * rate) as usize;
    let to = (((expected + signal::PART_SECONDS + 0.3) * rate) as usize).min(samples.len());
    let near = &samples[from..to];
    let model = |late: f64| -> Vec<f64> {
        (from..to)
            .map(|n| signal::at(n as f64 / rate - expected - late))
            .collect()
    };
    let dot = |a: &[f64], b: &[f64]| a.iter().zip(b).map(|(a, b)| a * b).sum::<f64>();
    let best = |center: f64, step: f64| -> f64 {
        (-100..=100)
            .map(|n| center + f64::from(n) * step)
            .max_by(|a, b| dot(near, &model(*a)).total_cmp(&dot(near, &model(*b))))
            .unwrap()
    };
    // The coarse step is short against one wave of the lowest tone.
    let coarse = (-3..=3)
        .map(|n| best(f64::from(n) * 0.04, 0.0002))
        .max_by(|a, b| dot(near, &model(*a)).total_cmp(&dot(near, &model(*b))))
        .unwrap();
    let late = best(best(coarse, 0.000_005), 0.000_000_1);
    let model = model(late);
    let gain = dot(near, &model) / dot(&model, &model);
    let rest: f64 = near
        .iter()
        .zip(&model)
        .map(|(x, m)| (x - gain * m).powi(2))
        .sum();
    Match {
        late_ms: late * 1e3,
        level_db: 20.0 * gain.log10(),
        residue_db: 10.0 * (rest / (gain * gain * dot(&model, &model))).log10(),
    }
}

fn check(label: &str, samples: &[f64], expected: f64) -> Match {
    let found = find(samples, expected);
    println!(
        "  {label}: {:+.3} ms late, level {:+.3} dB, residue {:.1} dB",
        found.late_ms, found.level_db, found.residue_db
    );
    assert!(found.late_ms.abs() < 20.0);
    assert!(found.level_db.abs() < 0.5);
    assert!(found.residue_db < -30.0);
    found
}

#[test]
#[ignore = "plays a quiet tone"]
fn process_loopback_puts_a_known_sound_where_it_was_heard_on_both_tracks() {
    let folder = tempfile::tempdir().unwrap();
    let mut player = Player::start(&["3"]);
    let session = record(folder.path(), [player.source(), player.source()]);
    let heard = player.heard();
    thread::sleep(Duration::from_millis(300));
    let origin = session.origin;
    let summary = session.stop();
    println!("  {summary:?}");
    assert!(summary.failure.is_none());

    let tracks = [Track::Mic, Track::System].map(|track| read(folder.path(), track));
    assert_eq!(tracks[0].len(), tracks[1].len());
    for (part, start) in heard.iter().enumerate().skip(1) {
        let expected = start.seconds_since(origin);
        let [mic, system] = [0, 1].map(|n| check(&format!("part {part}"), &tracks[n], expected));
        println!(
            "  between the tracks: {:.3} ms",
            mic.late_ms - system.late_ms
        );
        // Windows stamps each stream from its own start, somewhere inside one 10 ms period.
        assert!((mic.late_ms - system.late_ms).abs() < 10.0);

        let quiet = ((expected - signal::PAUSE_SECONDS + 0.1) * 16_000.0) as usize;
        let peak = tracks[0][quiet..quiet + 12_800]
            .iter()
            .fold(0.0f64, |peak, x| peak.max(x.abs()));
        println!("  loudest sample in the pause: {peak}");
        assert_eq!(peak, 0.0);
    }
}

#[test]
#[ignore = "plays a quiet tone"]
fn process_loopback_hears_a_child_that_starts_later() {
    let folder = tempfile::tempdir().unwrap();
    let mut player = Player::start(&["child", "2"]);
    let session = record(folder.path(), [None, player.source()]);
    let heard = player.heard();
    thread::sleep(Duration::from_millis(300));
    let origin = session.origin;
    session.stop();
    check(
        "child",
        &read(folder.path(), Track::System),
        heard[1].seconds_since(origin),
    );
}

#[test]
#[ignore = "plays a quiet tone"]
fn process_loopback_does_not_hear_another_program() {
    let folder = tempfile::tempdir().unwrap();
    let mut recorded = Player::start(&["4"]);
    let session = record(folder.path(), [None, recorded.source()]);
    let id = recorded.0.id().to_string();
    let playing = || {
        let apps = crate::list_sources().unwrap().apps;
        apps.into_iter()
            .find(|app| app.id == id)
            .map(|app| app.playing)
    };
    thread::sleep(Duration::from_millis(1500));
    assert_eq!(playing(), Some(true));
    thread::sleep(Duration::from_millis(1500));
    assert_eq!(playing(), Some(false), "listed also during its pause");

    let mut other = Player::start(&["2"]);
    let (heard, _) = (recorded.heard(), other.heard());
    let origin = session.origin;
    println!("  {:?}", session.stop());

    let system = read(folder.path(), Track::System);
    for start in &heard[1..] {
        check("alone", &system, start.seconds_since(origin));
    }
}

#[test]
#[ignore = "plays a quiet tone"]
fn process_loopback_finds_the_app_again_after_a_restart() {
    let folder = tempfile::tempdir().unwrap();
    let mut first = Player::start(&["1"]);
    let session = record(folder.path(), [None, first.source()]);
    first.heard();
    first.0.wait().unwrap();
    let wait_for = |wanted: fn(&Event) -> bool| {
        let deadline = Instant::now() + Duration::from_secs(5);
        while !session.events().iter().any(wanted) {
            assert!(Instant::now() < deadline);
            thread::sleep(Duration::from_millis(20));
        }
    };
    wait_for(|event| matches!(event, Event::Lost { .. }));

    let mut second = Player::start(&["2"]);
    wait_for(|event| matches!(event, Event::Connected { .. }));
    let heard = second.heard();
    thread::sleep(Duration::from_millis(300));
    let origin = session.origin;
    let summary = session.stop();
    assert!(summary.failure.is_none());
    check(
        "after the restart",
        &read(folder.path(), Track::System),
        heard[1].seconds_since(origin),
    );
}

#[test]
#[ignore = "takes ten minutes of real time, and is silent"]
fn process_loopback_soak_of_a_silent_program_loses_nothing() {
    const SECONDS: u64 = 600;
    let folder = tempfile::tempdir().unwrap();
    let own = Source::App(std::process::id().to_string());
    let session = record(folder.path(), [None, Some(own)]);
    thread::sleep(Duration::from_secs(SECONDS));
    let events = session.events();
    let summary = session.stop();
    println!("  {summary:?} {events:?}");
    assert_eq!(summary.dropped_ms, 0);
    assert_eq!(events.len(), 1);
    assert!(summary.duration_ms.abs_diff(SECONDS * 1000) < 200);
}
