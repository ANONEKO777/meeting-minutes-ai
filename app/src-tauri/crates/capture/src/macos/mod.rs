//! macOS 14: Core Audio for microphones, and its process taps for what the computer or one app
//! plays. The taps need macOS 14.2. On 14.0 and 14.1 only the microphone can be recorded.

mod access;
mod apps;
mod hal;
mod io;
mod microphone;
mod tap;
#[cfg(test)]
mod tap_test;

use std::ffi::{CStr, c_void};

use objc2_core_audio::AudioConvertHostTimeToNanos;

use crate::{
    Access, CaptureError, DEFAULT_DEVICE, Device, Sources,
    platform::{Feed, Platform, Source, Stream, Time},
};
use microphone::MicrophoneStream;
use tap::TapStream;

#[derive(Default)]
pub(crate) struct Current {}

impl Platform for Current {
    fn clock(&self) -> fn() -> Time {
        now
    }

    fn sources(&self) -> Result<Sources, CaptureError> {
        let supported = tap::supported();
        let computer_access = if supported {
            access::computer_sound()
        } else {
            Access::Unsupported
        };
        Ok(Sources {
            microphone_access: access::microphone(),
            output_access: computer_access,
            app_access: computer_access,
            microphones: microphone::list()?,
            // A tap hears every output device at once, so there is nothing to choose between.
            outputs: supported
                .then(|| Device {
                    id: DEFAULT_DEVICE.into(),
                    name: tap::WHOLE_COMPUTER.into(),
                })
                .into_iter()
                .collect(),
            apps: if supported { apps::list()? } else { Vec::new() },
        })
    }

    fn open(&self, source: &Source, feed: Feed) -> Result<Box<dyn Stream>, CaptureError> {
        match source {
            Source::Microphone(id) => {
                access::ask_for_microphone()?;
                Ok(Box::new(MicrophoneStream::open(id, feed)?))
            }
            Source::Output(_) => Ok(Box::new(TapStream::whole_computer(feed)?)),
            Source::App(id) => Ok(Box::new(TapStream::app(id, feed)?)),
        }
    }
}

unsafe extern "C" {
    fn mach_absolute_time() -> u64;
    fn mach_continuous_time() -> u64;
}

/// Mach's continuous time, which runs on while the computer sleeps.
fn now() -> Time {
    from_ticks(unsafe { mach_continuous_time() })
}

/// Core Audio's host times stand still during sleep, so the sleep until now is added.
fn from_host_time(ticks: u64) -> Time {
    let slept = unsafe { mach_continuous_time().saturating_sub(mach_absolute_time()) };
    from_ticks(ticks + slept)
}

fn from_ticks(ticks: u64) -> Time {
    Time(unsafe { AudioConvertHostTimeToNanos(ticks) } as i64)
}

/// A function that this version of macOS may not have.
///
/// # Safety
/// `library` must be a handle from `dlopen` or `RTLD_DEFAULT`, and `F` the function's own type.
unsafe fn symbol<F: Copy>(library: *mut c_void, name: &CStr) -> Option<F> {
    const { assert!(size_of::<F>() == size_of::<*mut c_void>()) };
    let symbol = unsafe { libc::dlsym(library, name.as_ptr()) };
    (!symbol.is_null()).then(|| unsafe { std::mem::transmute_copy(&symbol) })
}
