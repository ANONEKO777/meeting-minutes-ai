//! Records a player that plays a known tone. These tests need the permission for the computer's
//! sound and an output device, and one of them records everything the computer plays. So they only
//! run when asked for:
//!
//! `cargo test --lib tap_test -- --ignored --test-threads=1 --nocapture`

use std::{
    f64::consts::TAU,
    fs,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread::sleep,
    time::Duration,
};

use super::*;
use crate::{
    Config, SystemSource, Track,
    platform::{Health, Packet, Source, Timing},
};

const BURST_SECONDS: f64 = 1.5;
const AMPLITUDE: f64 = 0.25;

fn player() -> PathBuf {
    let program = std::env::current_exe().unwrap();
    let folder = program.parent().unwrap().parent().unwrap();
    folder.join("examples/mac_player")
}

fn play(program: &Path, arguments: &[&str]) -> Child {
    Command::new(program)
        .args(arguments)
        .stdout(Stdio::piped())
        .spawn()
        .unwrap()
}

/// When each burst was heard, as the player says.
fn bursts(player: Child) -> Vec<Time> {
    let output = player.wait_with_output().unwrap();
    assert!(output.status.success());
    String::from_utf8(output.stdout)
        .unwrap()
        .lines()
        .map(|line| Time(line.strip_prefix("heard ").unwrap().parse().unwrap()))
        .collect()
}

fn feed() -> (Feed, Receiver<(Track, Packet)>) {
    let (queue, packets) = mpsc::sync_channel(100_000);
    (
        Feed::new(Track::System, now, queue, Default::default()),
        packets,
    )
}

struct Sound {
    start: Time,
    seconds: f64,
    samples: Vec<f32>,
    rate: f64,
}

impl Sound {
    /// How loud one pitch is, as the amplitude of a sine.
    fn amplitude(&self, hertz: f64) -> f64 {
        let (mut sine, mut cosine) = (0.0, 0.0);
        for (n, sample) in self.samples.iter().enumerate() {
            let phase = TAU * hertz * n as f64 / self.rate;
            sine += f64::from(*sample) * phase.sin();
            cosine += f64::from(*sample) * phase.cos();
        }
        2.0 * sine.hypot(cosine) / self.samples.len() as f64
    }
}

/// Cuts a recording into the stretches with sound, split where it is quiet for 0.3 seconds.
fn sounds(packets: impl IntoIterator<Item = Packet>) -> Vec<Sound> {
    let mut sounds: Vec<Sound> = Vec::new();
    let mut quiet_since: Option<Time> = None;
    for packet in packets {
        let rate = f64::from(packet.rate);
        for (n, sample) in packet.samples.iter().enumerate() {
            let time = packet.time + Duration::from_secs_f64(n as f64 / rate);
            let loud = sample.abs() > 0.02;
            let new = quiet_since.is_none_or(|since| time.seconds_since(since) > 0.3);
            if loud && new {
                sounds.push(Sound {
                    start: time,
                    seconds: 0.0,
                    samples: Vec::new(),
                    rate,
                });
            }
            if let Some(sound) = sounds.last_mut().filter(|_| loud || !new) {
                sound.samples.push(*sample);
                if loud {
                    sound.seconds = time.seconds_since(sound.start);
                }
            }
            if loud {
                quiet_since = Some(time);
            }
        }
    }
    sounds
}

fn expect(sounds: &[Sound], hertz: f64, heard: &[Time]) {
    for (sound, heard) in sounds.iter().zip(heard) {
        println!(
            "burst of {:.3} s, {:+.2} ms from when it was heard, amplitude {:.3}",
            sound.seconds,
            sound.start.seconds_since(*heard) * 1e3,
            sound.amplitude(hertz),
        );
    }
    assert_eq!(sounds.len(), heard.len());
    for (sound, heard) in sounds.iter().zip(heard) {
        assert!((sound.seconds - BURST_SECONDS).abs() < 0.02);
        assert!(sound.start.seconds_since(*heard).abs() < 0.05);
    }
}

#[test]
#[ignore = "records everything this Mac plays"]
fn the_whole_computer_is_heard_with_its_silences() {
    let (feed, packets) = feed();
    let mut stream = Current::default()
        .open(&Source::Output(DEFAULT_DEVICE.into()), feed)
        .unwrap();
    let heard = bursts(play(&player(), &["tone", "440", "3"]));
    sleep(Duration::from_millis(500));
    assert!(matches!(stream.health(), Health::Live));
    drop(stream);
    expect(
        &sounds(packets.try_iter().map(|(_, packet)| packet)),
        440.0,
        &heard,
    );
}

/// An app that plays from a helper bundle inside it.
fn build_app(folder: &Path) -> (PathBuf, PathBuf, PathBuf) {
    let app = folder.join("Test Meeting.app");
    let main = app.join("Contents/MacOS/Test Meeting");
    let helper = app.join("Contents/Frameworks/Helper.app/Contents/MacOS/Helper");
    for program in [&main, &helper] {
        fs::create_dir_all(program.parent().unwrap()).unwrap();
        fs::copy(player(), program).unwrap();
    }
    (app, main, helper)
}

#[test]
#[ignore = "needs the permission for the computer's sound"]
fn one_app_is_heard_through_its_helpers_and_nothing_else() {
    let folder = tempfile::tempdir().unwrap();
    let (app, main, helper) = build_app(folder.path());
    let app = app.canonicalize().unwrap();
    let id = app.to_str().unwrap();
    let helper = helper.to_str().unwrap();

    let first = play(&main, &["helper", helper, "440", "2"]);
    sleep(Duration::from_millis(700));
    let listed = Current::default().sources().unwrap().apps;
    println!("{listed:#?}");
    let listed = listed.iter().find(|app| app.id == id).unwrap();
    assert_eq!(
        (listed.name.as_str(), listed.playing),
        ("Test Meeting", true)
    );

    let (feed, packets) = feed();
    let mut stream = Current::default()
        .open(&Source::App(id.into()), feed)
        .unwrap();
    assert_eq!(stream.name(), "Test Meeting");
    let late = play(&main, &["helper", helper, "440", "1"]);
    let outsider = play(&player(), &["tone", "1000", "2"]);
    for _ in 0..8 {
        sleep(Duration::from_millis(250));
        assert!(matches!(stream.health(), Health::Live));
    }
    bursts(first);
    bursts(late);
    bursts(outsider);
    sleep(Duration::from_millis(300));
    assert!(matches!(stream.health(), Health::Lost));
    drop(stream);

    let sounds = sounds(packets.try_iter().map(|(_, packet)| packet));
    let app = sounds
        .iter()
        .map(|sound| sound.amplitude(440.0))
        .fold(0.0, f64::max);
    let outsider = sounds
        .iter()
        .map(|sound| sound.amplitude(1000.0))
        .fold(0.0, f64::max);
    println!("app {app:.4}, the other program {outsider:.6}");
    assert!(app > AMPLITUDE / 2.0);
    assert!(outsider < 0.001);
}

#[test]
#[ignore = "needs a virtual device that plays into its own microphone, as the default for both"]
fn both_tracks_of_a_recording_line_up() {
    let folder = tempfile::tempdir().unwrap();
    let session = crate::start(Config {
        folder: folder.path().into(),
        microphone: Some(DEFAULT_DEVICE.into()),
        system: Some(SystemSource::Output {
            id: DEFAULT_DEVICE.into(),
        }),
    })
    .unwrap();
    let heard = bursts(play(&player(), &["tone", "440", "3"]));
    sleep(Duration::from_millis(300));
    let summary = session.stop();
    assert!(summary.failure.is_none(), "{summary:?}");
    println!("{summary:?}");

    let [mic, system] = [Track::Mic, Track::System].map(|track| {
        let bytes = fs::read(folder.path().join(track.file_name())).unwrap();
        sounds([Packet {
            time: Time(0),
            timing: Timing::Device,
            rate: crate::SAMPLE_RATE,
            samples: bytes
                .as_chunks()
                .0
                .iter()
                .map(|pair| f32::from(i16::from_le_bytes(*pair)) / 32768.0)
                .collect(),
        }])
    });
    assert_eq!((mic.len(), system.len()), (heard.len(), heard.len()));
    for (mic, system) in mic.iter().zip(&system) {
        let apart = system.start.seconds_since(mic.start);
        println!(
            "the computer's track is {:+.2} ms from the microphone's",
            apart * 1e3
        );
        assert!(apart.abs() < 0.05);
    }
}
