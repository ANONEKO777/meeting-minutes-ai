//! Plays bursts of a tone for the tests in `src/macos/tap_test.rs`, and prints when each was heard.
//!
//! `mac_player tone <hertz> <bursts>` plays. `mac_player helper <program>` starts another player
//! from inside an app, as a browser does.

#[cfg(target_os = "macos")]
fn main() -> Result<(), Box<dyn std::error::Error>> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    match arguments.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["tone", hertz, bursts] => player::play(hertz.parse()?, bursts.parse()?),
        ["helper", program, hertz, bursts] => {
            std::process::Command::new(program)
                .args(["tone", hertz, bursts])
                .status()?;
            Ok(())
        }
        _ => Err("mac_player tone <hertz> <bursts>".into()),
    }
}

#[cfg(not(target_os = "macos"))]
fn main() {}

#[cfg(target_os = "macos")]
mod player {
    use std::{
        cell::Cell,
        error::Error,
        f64::consts::TAU,
        ptr::{NonNull, null},
        slice,
        sync::mpsc,
        thread::sleep,
        time::Duration,
    };

    use block2::RcBlock;
    use dispatch2::DispatchQueue;
    use objc2_core_audio::{
        AudioConvertHostTimeToNanos, AudioDeviceCreateIOProcIDWithBlock,
        AudioDeviceDestroyIOProcID, AudioDeviceStart, AudioDeviceStop, AudioObjectGetPropertyData,
        AudioObjectID, AudioObjectPropertyAddress, kAudioDevicePropertyNominalSampleRate,
        kAudioHardwarePropertyDefaultOutputDevice, kAudioObjectPropertyElementMain,
        kAudioObjectPropertyScopeGlobal, kAudioObjectSystemObject,
    };
    use objc2_core_audio_types::{AudioBufferList, AudioTimeStamp};

    const BURST: Duration = Duration::from_millis(1500);
    const PAUSE: Duration = Duration::from_millis(1000);
    const AMPLITUDE: f64 = 0.25;

    unsafe extern "C" {
        fn mach_absolute_time() -> u64;
        fn mach_continuous_time() -> u64;
    }

    pub fn play(hertz: f64, bursts: u32) -> Result<(), Box<dyn Error>> {
        let device: AudioObjectID = get(
            kAudioObjectSystemObject as AudioObjectID,
            kAudioHardwarePropertyDefaultOutputDevice,
        )?;
        let rate: f64 = get(device, kAudioDevicePropertyNominalSampleRate)?;
        for burst in 0..bursts {
            if burst > 0 {
                sleep(PAUSE);
            }
            let ns = play_once(device, rate, hertz)?;
            println!("heard {ns}");
        }
        Ok(())
    }

    fn play_once(device: AudioObjectID, rate: f64, hertz: f64) -> Result<u64, Box<dyn Error>> {
        let (first, heard) = mpsc::channel();
        let played = Cell::new(0u32);
        let total = (BURST.as_secs_f64() * rate) as u32;
        let write = RcBlock::new(
            move |_: NonNull<AudioTimeStamp>,
                  _: NonNull<AudioBufferList>,
                  _: NonNull<AudioTimeStamp>,
                  output: NonNull<AudioBufferList>,
                  time: NonNull<AudioTimeStamp>| unsafe {
                if played.get() == 0 {
                    let _ = first.send(time.as_ref().mHostTime);
                }
                let buffer = output.as_ref().mBuffers[0];
                let channels = buffer.mNumberChannels as usize;
                let samples = slice::from_raw_parts_mut(
                    buffer.mData.cast::<f32>(),
                    buffer.mDataByteSize as usize / 4,
                );
                for frame in samples.chunks_exact_mut(channels) {
                    let phase = TAU * hertz * f64::from(played.get()) / rate;
                    // A cosine begins loud, so that its start is one exact sample.
                    let value = if played.get() < total {
                        AMPLITUDE * phase.cos()
                    } else {
                        0.0
                    };
                    frame[..channels.min(2)].fill(value as f32);
                    played.set(played.get() + 1);
                }
            },
        );
        let queue = DispatchQueue::new("player", None);
        let mut callback = None;
        unsafe {
            check(AudioDeviceCreateIOProcIDWithBlock(
                NonNull::from(&mut callback),
                device,
                Some(&queue),
                RcBlock::as_ptr(&write),
            ))?;
            check(AudioDeviceStart(device, callback))?;
            let heard = heard.recv_timeout(Duration::from_secs(10))?;
            sleep(BURST + Duration::from_millis(100));
            check(AudioDeviceStop(device, callback))?;
            check(AudioDeviceDestroyIOProcID(device, callback))?;
            let slept = mach_continuous_time().saturating_sub(mach_absolute_time());
            Ok(AudioConvertHostTimeToNanos(heard + slept))
        }
    }

    fn get<T: Default>(object: AudioObjectID, selector: u32) -> Result<T, Box<dyn Error>> {
        let mut address = AudioObjectPropertyAddress {
            mSelector: selector,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain,
        };
        let mut value = T::default();
        let mut size = size_of::<T>() as u32;
        check(unsafe {
            AudioObjectGetPropertyData(
                object,
                NonNull::from(&mut address),
                0,
                null(),
                NonNull::from(&mut size),
                NonNull::from(&mut value).cast(),
            )
        })?;
        Ok(value)
    }

    fn check(status: i32) -> Result<(), Box<dyn Error>> {
        match status {
            0 => Ok(()),
            _ => Err(format!("Core Audio {status}").into()),
        }
    }
}
