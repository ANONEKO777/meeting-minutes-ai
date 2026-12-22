//! Plays a quiet, known sound for the process loopback test, and prints when each part was heard.
//!
//! `test_player [parts]` plays by itself. `test_player child [parts]` starts a second process that
//! plays, as a browser does.

#[cfg(windows)]
#[path = "../tests/support/signal.rs"]
mod signal;

#[cfg(windows)]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    if arguments
        .first()
        .is_some_and(|argument| argument == "child")
    {
        std::thread::sleep(std::time::Duration::from_secs(1));
        std::process::Command::new(std::env::current_exe()?)
            .args(&arguments[1..])
            .status()?;
        return Ok(());
    }
    let parts = arguments.first().map_or(Ok(2), |parts| parts.parse())?;
    player::play(parts)?;
    Ok(())
}

#[cfg(not(windows))]
fn main() {}

#[cfg(windows)]
mod player {
    use std::{thread::sleep, time::Duration};

    use windows::Win32::{
        Media::{
            Audio::{
                AUDCLNT_SHAREMODE_SHARED, AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM,
                AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY, IAudioClient, IAudioClock,
                IAudioRenderClient, IMMDeviceEnumerator, MMDeviceEnumerator, WAVEFORMATEX,
                eConsole, eRender,
            },
            Multimedia::WAVE_FORMAT_IEEE_FLOAT,
        },
        System::Com::{CLSCTX_ALL, COINIT_MULTITHREADED, CoCreateInstance, CoInitializeEx},
    };

    use crate::signal;

    const RATE: u32 = 48_000;

    pub fn play(parts: u32) -> windows::core::Result<()> {
        let format = WAVEFORMATEX {
            wFormatTag: WAVE_FORMAT_IEEE_FLOAT as u16,
            nChannels: 2,
            nSamplesPerSec: RATE,
            nAvgBytesPerSec: RATE * 8,
            nBlockAlign: 8,
            wBitsPerSample: 32,
            cbSize: 0,
        };
        unsafe {
            CoInitializeEx(None, COINIT_MULTITHREADED).ok()?;
            let devices: IMMDeviceEnumerator =
                CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL)?;
            let client: IAudioClient = devices
                .GetDefaultAudioEndpoint(eRender, eConsole)?
                .Activate(CLSCTX_ALL, None)?;
            client.Initialize(
                AUDCLNT_SHAREMODE_SHARED,
                AUDCLNT_STREAMFLAGS_AUTOCONVERTPCM | AUDCLNT_STREAMFLAGS_SRC_DEFAULT_QUALITY,
                2_000_000,
                0,
                &format,
                None,
            )?;
            let render: IAudioRenderClient = client.GetService()?;
            let clock: IAudioClock = client.GetService()?;
            for part in 0..parts {
                if part > 0 {
                    client.Stop()?;
                    client.Reset()?;
                    sleep(Duration::from_secs_f64(signal::PAUSE_SECONDS));
                }
                play_part(&client, &render, &clock)?;
            }
            client.Stop()?;
        }
        Ok(())
    }

    unsafe fn play_part(
        client: &IAudioClient,
        render: &IAudioRenderClient,
        clock: &IAudioClock,
    ) -> windows::core::Result<()> {
        unsafe {
            let size = client.GetBufferSize()?;
            let end = (signal::PART_SECONDS * f64::from(RATE)) as u32;
            // Half a second more keeps the end of the sound from being cut off.
            let stop = end + RATE / 2;
            let mut written = 0;
            let mut starts = Vec::new();
            let mut running = false;
            while written < stop {
                let frames = (size - client.GetCurrentPadding()?).min(stop - written);
                if frames > 0 {
                    let buffer = render.GetBuffer(frames)?.cast::<[f32; 2]>();
                    for n in 0..frames {
                        let sample = signal::at(f64::from(written + n) / f64::from(RATE)) as f32;
                        buffer.add(n as usize).write([sample; 2]);
                    }
                    render.ReleaseBuffer(frames, 0)?;
                    written += frames;
                }
                if !running {
                    client.Start()?;
                    running = true;
                }
                sleep(Duration::from_millis(20));
                let (mut position, mut time) = (0, 0);
                clock.GetPosition(&mut position, Some(&mut time))?;
                if position > 0 {
                    let played = position as f64 / clock.GetFrequency()? as f64;
                    starts.push(time as i64 * 100 - (played * 1e9) as i64);
                }
            }
            starts.sort_unstable();
            println!(
                "{} {}",
                starts[starts.len() / 2],
                starts[starts.len() - 1] - starts[0]
            );
        }
        Ok(())
    }
}
