//! Records a player that plays a known tone. These tests need the permission for the computer's
//! sound and an output device, and one of them records everything the computer plays. So they only
//! run when asked for:
//!
//! `cargo test --lib tap_test -- --ignored --test-threads=1 --nocapture`
//!
//! On 2026-12-22 they ran on a hosted `macos-15` runner that had been given the permission.

use std::{
    f64::consts::TAU,
    fs,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread::sleep,
    time::Duration,
};

use objc2_core_audio::{
    AudioHardwareCreateAggregateDevice, AudioHardwareDestroyAggregateDevice,
    kAudioAggregateDeviceNameKey, kAudioAggregateDeviceSubDeviceListKey,
    kAudioAggregateDeviceUIDKey, kAudioDevicePropertyDeviceUID,
    kAudioHardwarePropertyDefaultInputDevice, kAudioHardwarePropertyDefaultOutputDevice,
    kAudioHardwarePropertyDevices, kAudioObjectPropertyScopeGlobal, kAudioSubDeviceUIDKey,
};
use objc2_core_foundation::{CFArray, CFString};

use super::{tap::dictionary, *};
use crate::{
    Config, Event, SystemSource, Track,
    platform::{Health, Packet, Source, Timing},
};

const BURST_SECONDS: f64 = 1.5;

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
    for sound in &mut sounds {
        let end = sound.samples.iter().rposition(|sample| sample.abs() > 0.02);
        sound.samples.truncate(end.map_or(0, |end| end + 1));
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
    assert!(app > 0.02);
    assert!(outsider < app / 100.0);
}

/// A virtual device that plays into its own microphone. `brew install --cask blackhole-2ch
/// blackhole-16ch` adds both.
const LOOPBACK: &str = "BlackHole2ch_UID";
const OTHER_LOOPBACK: &str = "BlackHole16ch_UID";

/// Makes a device the default for sound in and out.
fn use_device(uid: &str) {
    let devices = hal::get_objects(
        hal::SYSTEM,
        kAudioHardwarePropertyDevices,
        kAudioObjectPropertyScopeGlobal,
    );
    let device = devices
        .unwrap()
        .into_iter()
        .find(|device| hal::get_text(*device, kAudioDevicePropertyDeviceUID).unwrap() == uid)
        .unwrap();
    for default in [
        kAudioHardwarePropertyDefaultInputDevice,
        kAudioHardwarePropertyDefaultOutputDevice,
    ] {
        hal::set(hal::SYSTEM, default, device).unwrap();
    }
}

fn read(folder: &Path, track: Track) -> Packet {
    let bytes = fs::read(folder.join(track.file_name())).unwrap();
    Packet {
        time: Time(0),
        timing: Timing::Device,
        rate: crate::SAMPLE_RATE,
        samples: bytes
            .as_chunks()
            .0
            .iter()
            .map(|pair| f32::from(i16::from_le_bytes(*pair)) / 32768.0)
            .collect(),
    }
}

fn wait_for_connections(session: &crate::Session, count: usize) {
    let mut names = Vec::new();
    for _ in 0..100 {
        names.extend(session.events().into_iter().map(|event| match event {
            Event::Connected { name, .. } => name,
            other => panic!("{other:?}"),
        }));
        if names.len() == count {
            println!("connected to {names:?}");
            return;
        }
        sleep(Duration::from_millis(50));
    }
    panic!("only {names:?}");
}

#[test]
#[ignore = "needs two BlackHole devices, and changes the default device to them"]
fn both_tracks_line_up_and_follow_the_default_devices() {
    use_device(LOOPBACK);
    let folder = tempfile::tempdir().unwrap();
    let session = crate::start(Config {
        folder: folder.path().into(),
        microphone: Some(DEFAULT_DEVICE.into()),
        system: Some(SystemSource::Output {
            id: DEFAULT_DEVICE.into(),
        }),
    })
    .unwrap();
    wait_for_connections(&session, 2);
    bursts(play(&player(), &["tone", "440", "2"]));
    use_device(OTHER_LOOPBACK);
    wait_for_connections(&session, 2);
    bursts(play(&player(), &["tone", "440", "2"]));
    sleep(Duration::from_millis(300));
    let summary = session.stop();
    println!("{summary:?}");
    assert!(summary.failure.is_none());

    let [mic, system] =
        [Track::Mic, Track::System].map(|track| sounds([read(folder.path(), track)]));
    for (mic, system) in mic.iter().zip(&system) {
        println!(
            "microphone {:.3} for {:.3} s, computer {:.3} for {:.3} s and {:+.2} ms later",
            mic.amplitude(440.0),
            mic.seconds,
            system.amplitude(440.0),
            system.seconds,
            system.start.seconds_since(mic.start) * 1e3,
        );
    }
    assert_eq!((mic.len(), system.len()), (4, 4));
    for (mic, system) in mic.iter().zip(&system) {
        assert!(system.start.seconds_since(mic.start).abs() < 0.05);
        assert!((system.amplitude(440.0) / mic.amplitude(440.0) - 1.0).abs() < 0.05);
    }
}

#[test]
#[ignore = "needs two BlackHole devices, and changes the default device to them"]
fn a_new_default_output_in_the_middle_of_a_sentence_costs_little() {
    use_device(LOOPBACK);
    let folder = tempfile::tempdir().unwrap();
    let session = crate::start(Config {
        folder: folder.path().into(),
        microphone: None,
        system: Some(SystemSource::Output {
            id: DEFAULT_DEVICE.into(),
        }),
    })
    .unwrap();
    wait_for_connections(&session, 1);
    let playing = play(&player(), &["tone", "440", "1"]);
    sleep(Duration::from_millis(800));
    use_device(OTHER_LOOPBACK);
    wait_for_connections(&session, 1);
    bursts(playing);
    session.stop();

    let samples = read(folder.path(), Track::System).samples;
    let first = samples
        .iter()
        .position(|sample| sample.abs() > 0.1)
        .unwrap();
    let last = samples
        .iter()
        .rposition(|sample| sample.abs() > 0.1)
        .unwrap();
    let silent = samples[first..last]
        .split(|sample| sample.abs() > 0.001)
        .map(<[f32]>::len)
        .max()
        .unwrap();
    println!("{} ms were silent", silent / 16);
    assert!(silent / 16 < 500);
}

/// A second name for a loopback device, which can be taken away like a headset.
fn plug_in(uid: &str) -> u32 {
    let part = dictionary(&[(kAudioSubDeviceUIDKey, &CFString::from_static_str(LOOPBACK))]);
    let description = dictionary(&[
        (kAudioAggregateDeviceNameKey, &CFString::from_str(uid)),
        (kAudioAggregateDeviceUIDKey, &CFString::from_str(uid)),
        (
            kAudioAggregateDeviceSubDeviceListKey,
            &CFArray::from_retained_objects(&[part]),
        ),
    ]);
    let mut device = 0;
    hal::check(unsafe {
        AudioHardwareCreateAggregateDevice((*description).as_ref(), (&mut device).into())
    })
    .unwrap();
    sleep(Duration::from_millis(500));
    device
}

#[test]
#[ignore = "needs a BlackHole device, and changes the default device"]
fn a_headset_that_is_unplugged_is_replaced_by_the_default_devices() {
    use_device(LOOPBACK);
    let headset = plug_in("test-headset");
    use_device("test-headset");
    let folder = tempfile::tempdir().unwrap();
    let session = crate::start(Config {
        folder: folder.path().into(),
        microphone: Some("test-headset".into()),
        system: Some(SystemSource::Output {
            id: DEFAULT_DEVICE.into(),
        }),
    })
    .unwrap();
    bursts(play(&player(), &["tone", "440", "1"]));
    println!("{:?}", session.events());
    hal::check(unsafe { AudioHardwareDestroyAggregateDevice(headset) }).unwrap();
    sleep(Duration::from_secs(2));
    println!("unplugged: {:?}", session.events());
    use_device(LOOPBACK);
    sleep(Duration::from_secs(2));
    println!("the other device is the default: {:?}", session.events());
    bursts(play(&player(), &["tone", "440", "1"]));
    let headset = plug_in("test-headset");
    sleep(Duration::from_secs(2));
    println!("plugged in again: {:?}", session.events());
    hal::check(unsafe { AudioHardwareDestroyAggregateDevice(headset) }).unwrap();
    let summary = session.stop();
    println!("{summary:?}");
    assert!(summary.failure.is_none());
    for track in [Track::Mic, Track::System] {
        assert_eq!(sounds([read(folder.path(), track)]).len(), 2, "{track:?}");
    }
}
