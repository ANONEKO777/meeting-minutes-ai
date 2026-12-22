//! Runs a device and passes on what it hears.

use std::{ptr::NonNull, slice};

use block2::RcBlock;
use dispatch2::DispatchQueue;
use objc2_core_audio::{
    AudioDeviceCreateIOProcIDWithBlock, AudioDeviceDestroyIOProcID, AudioDeviceIOProcID,
    AudioDeviceStart, AudioDeviceStop, AudioObjectID,
};
use objc2_core_audio_types::{AudioBufferList, AudioTimeStamp, AudioTimeStampFlags};

use super::{from_host_time, hal::check};
use crate::{CaptureError, platform::Feed};

/// A running device. Dropping it stops the device and lets go of the feed.
pub(super) struct Io {
    device: AudioObjectID,
    callback: AudioDeviceIOProcID,
}

impl Io {
    pub fn start(device: AudioObjectID, rate: u32, feed: Feed) -> Result<Self, CaptureError> {
        let hear = RcBlock::new(
            move |_now: NonNull<AudioTimeStamp>,
                  input: NonNull<AudioBufferList>,
                  time: NonNull<AudioTimeStamp>,
                  _output: NonNull<AudioBufferList>,
                  _output_time: NonNull<AudioTimeStamp>| {
                let time = unsafe { time.as_ref() };
                let time = time
                    .mFlags
                    .contains(AudioTimeStampFlags::HostTimeValid)
                    .then(|| from_host_time(time.mHostTime));
                feed.push(time, rate, to_mono(&unsafe { channels(input) }));
            },
        );
        // Core Audio runs the block on this queue and not on its real-time thread.
        let queue = DispatchQueue::new("capture", None);
        let mut callback = None;
        check(unsafe {
            AudioDeviceCreateIOProcIDWithBlock(
                NonNull::from(&mut callback),
                device,
                Some(&queue),
                RcBlock::as_ptr(&hear),
            )
        })?;
        let io = Self { device, callback };
        check(unsafe { AudioDeviceStart(device, callback) })?;
        Ok(io)
    }
}

impl Drop for Io {
    fn drop(&mut self) {
        unsafe {
            AudioDeviceStop(self.device, self.callback);
            AudioDeviceDestroyIOProcID(self.device, self.callback);
        }
    }
}

/// Interleaved samples and how many channels they hold.
type Channels<'a> = (&'a [f32], usize);

/// # Safety
/// `list` must be what Core Audio passed to an IOProc, and the result must not outlive that call.
unsafe fn channels<'a>(list: NonNull<AudioBufferList>) -> Vec<Channels<'a>> {
    // The list is longer than its Rust type says, so it is only read through pointers.
    let list = list.as_ptr();
    let buffers = unsafe {
        slice::from_raw_parts(
            (&raw const (*list).mBuffers).cast(),
            (*list).mNumberBuffers as usize,
        )
    };
    buffers
        .iter()
        .map(|buffer: &objc2_core_audio_types::AudioBuffer| {
            let samples = if buffer.mData.is_null() {
                &[][..]
            } else {
                unsafe {
                    slice::from_raw_parts(
                        buffer.mData.cast::<f32>(),
                        buffer.mDataByteSize as usize / size_of::<f32>(),
                    )
                }
            };
            (samples, buffer.mNumberChannels as usize)
        })
        .collect()
}

/// The average of all channels. A device may split them over several streams.
fn to_mono(streams: &[Channels]) -> Vec<f32> {
    let streams: Vec<_> = streams
        .iter()
        .filter(|(samples, channels)| !samples.is_empty() && *channels > 0)
        .collect();
    let gain = 1.0 / streams.iter().map(|(_, channels)| channels).sum::<usize>() as f32;
    let frames = streams
        .iter()
        .map(|(samples, channels)| samples.len() / channels)
        .min()
        .unwrap_or(0);
    (0..frames)
        .map(|frame| {
            let sum: f32 = streams
                .iter()
                .flat_map(|(samples, channels)| &samples[frame * channels..][..*channels])
                .sum();
            sum * gain
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn channels_are_averaged_over_every_stream() {
        assert_eq!(to_mono(&[(&[0.5, 0.25], 1)]), [0.5, 0.25]);
        assert_eq!(to_mono(&[(&[1.0, 0.0, 0.0, 0.5], 2)]), [0.5, 0.25]);
        assert_eq!(to_mono(&[(&[0.75, 0.75], 2), (&[0.0], 1)]), [0.5]);
    }

    #[test]
    fn a_stream_without_data_is_left_out() {
        assert_eq!(to_mono(&[(&[], 2), (&[0.5], 1)]), [0.5]);
        assert_eq!(to_mono(&[(&[], 1)]), [0.0; 0]);
        assert_eq!(to_mono(&[]), [0.0; 0]);
    }
}
