//! What the computer or one app plays, through a Core Audio process tap. A tap only delivers sound
//! as part of an aggregate device, so each stream makes a private one that holds nothing else.

use std::{
    ffi::CStr,
    path::Path,
    ptr::NonNull,
    sync::{
        OnceLock,
        atomic::{AtomicU32, Ordering},
    },
};

use libc::RTLD_DEFAULT;
use objc2::{AnyThread, rc::Retained, runtime::AnyClass};
use objc2_core_audio::{
    AudioHardwareCreateAggregateDevice, AudioHardwareDestroyAggregateDevice, AudioObjectID,
    CATapDescription, kAudioAggregateDeviceIsPrivateKey, kAudioAggregateDeviceNameKey,
    kAudioAggregateDeviceTapAutoStartKey, kAudioAggregateDeviceTapListKey,
    kAudioAggregateDeviceUIDKey, kAudioDevicePropertyDeviceIsAlive,
    kAudioDevicePropertyNominalSampleRate, kAudioHardwarePropertyDefaultOutputDevice,
    kAudioSubTapDriftCompensationKey, kAudioSubTapUIDKey, kAudioTapPropertyDescription,
};
use objc2_core_foundation::{CFArray, CFBoolean, CFDictionary, CFRetained, CFString, CFType};
use objc2_foundation::{NSArray, NSNumber, NSString};

use super::{
    access, apps,
    hal::{self, NO_OBJECT, Plain, SYSTEM},
    io::Io,
    symbol,
};
use crate::{
    CaptureError,
    platform::{Feed, Health, Stream},
};

pub(super) const WHOLE_COMPUTER: &str = "整台電腦的聲音";
/// How the ids of this program's own aggregate devices begin.
pub(super) const OWN_DEVICE: &str = "meeting-minutes-ai.tap.";

pub(super) fn supported() -> bool {
    TapFunctions::get().is_some()
}

/// The fields drop in this order: the device stops before its parts go.
pub(super) struct TapStream {
    _io: Io,
    device: AggregateDevice,
    tap: Tap,
    tapped: Tapped,
    rate: f64,
    output: AudioObjectID,
}

enum Tapped {
    WholeComputer,
    App {
        id: String,
        /// Every process with sound when the app's own were last looked up.
        seen: Vec<AudioObjectID>,
        processes: Vec<AudioObjectID>,
    },
}

impl TapStream {
    pub fn whole_computer(feed: Feed) -> Result<Self, CaptureError> {
        Self::open(Tapped::WholeComputer, feed)
    }

    pub fn app(id: &str, feed: Feed) -> Result<Self, CaptureError> {
        let seen = apps::objects()?;
        let processes = apps::of_app(&seen, id);
        if processes.is_empty() {
            return Err(CaptureError::SourceMissing);
        }
        Self::open(
            Tapped::App {
                id: id.to_owned(),
                seen,
                processes,
            },
            feed,
        )
    }

    fn open(tapped: Tapped, feed: Feed) -> Result<Self, CaptureError> {
        let functions = TapFunctions::get().ok_or(CaptureError::Unsupported)?;
        access::ask_for_computer_sound()?;
        let output = default_output()?;
        let tap = Tap::create(functions, &tapped)?;
        let device = AggregateDevice::around(&tap)?;
        let rate = device.rate()?;
        let io = Io::start(device.0, rate as u32, feed)?;
        // Without permission everything up to here succeeds and the sound is silence. Only
        // changing the tap fails.
        tap.update().map_err(|_| CaptureError::PermissionRefused)?;
        Ok(Self {
            _io: io,
            device,
            tap,
            tapped,
            rate,
            output,
        })
    }
}

impl Stream for TapStream {
    fn name(&self) -> String {
        match &self.tapped {
            Tapped::WholeComputer => WHOLE_COMPUTER.into(),
            Tapped::App { id, .. } => apps::name(Path::new(id)),
        }
    }

    fn health(&mut self) -> Health {
        if !matches!(
            hal::get(self.device.0, kAudioDevicePropertyDeviceIsAlive),
            Ok(1u32..)
        ) {
            return Health::Lost;
        }
        if self.device.rate().ok() != Some(self.rate) || default_output().ok() != Some(self.output)
        {
            return Health::Moved;
        }
        let Tapped::App {
            id,
            seen,
            processes,
        } = &mut self.tapped
        else {
            return Health::Live;
        };
        let Ok(objects) = apps::objects() else {
            return Health::Lost;
        };
        if objects == *seen {
            return Health::Live;
        }
        let now = apps::of_app(&objects, id);
        *seen = objects;
        if now.is_empty() {
            return Health::Lost;
        }
        if now != *processes {
            self.tap.include(&now);
            *processes = now;
            if self.tap.update().is_err() {
                return Health::Moved;
            }
        }
        Health::Live
    }
}

fn default_output() -> Result<AudioObjectID, CaptureError> {
    hal::get(SYSTEM, kAudioHardwarePropertyDefaultOutputDevice)
}

unsafe impl Plain for *const CATapDescription {}

struct Tap {
    functions: &'static TapFunctions,
    object: AudioObjectID,
    description: Retained<CATapDescription>,
}

impl Tap {
    fn create(functions: &'static TapFunctions, tapped: &Tapped) -> Result<Self, CaptureError> {
        let description = CATapDescription::alloc();
        // Core Audio averages over all channels of the output device, in stereo taps too. On an
        // interface with 16 outputs a call on the front pair is therefore eight times quieter.
        let description = unsafe {
            match tapped {
                Tapped::WholeComputer => CATapDescription::initMonoGlobalTapButExcludeProcesses(
                    description,
                    &NSArray::new(),
                ),
                Tapped::App { processes, .. } => {
                    CATapDescription::initMonoMixdownOfProcesses(description, &numbers(processes))
                }
            }
        };
        unsafe {
            description.setName(&NSString::from_str("meeting-minutes-ai"));
            description.setPrivate(true);
        }
        let mut object = NO_OBJECT;
        hal::check(unsafe { (functions.create)(&description, &mut object) })?;
        if object == NO_OBJECT {
            return Err(CaptureError::SourceMissing);
        }
        Ok(Self {
            functions,
            object,
            description,
        })
    }

    fn include(&self, processes: &[AudioObjectID]) {
        unsafe { self.description.setProcesses(&numbers(processes)) };
    }

    /// Applies the description to the running tap.
    fn update(&self) -> Result<(), CaptureError> {
        hal::set(
            self.object,
            kAudioTapPropertyDescription,
            &raw const *self.description,
        )
    }
}

impl Drop for Tap {
    fn drop(&mut self) {
        unsafe { (self.functions.destroy)(self.object) };
    }
}

fn numbers(objects: &[AudioObjectID]) -> Retained<NSArray<NSNumber>> {
    let numbers: Vec<_> = objects
        .iter()
        .map(|object| NSNumber::new_u32(*object))
        .collect();
    NSArray::from_retained_slice(&numbers)
}

struct AggregateDevice(AudioObjectID);

impl AggregateDevice {
    fn around(tap: &Tap) -> Result<Self, CaptureError> {
        static COUNT: AtomicU32 = AtomicU32::new(0);
        let id = format!(
            "{OWN_DEVICE}{}.{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::Relaxed)
        );
        let tap_id = unsafe { tap.description.UUID() }.UUIDString().to_string();
        let taps = CFArray::from_retained_objects(&[dictionary(&[
            (kAudioSubTapUIDKey, &CFString::from_str(&tap_id)),
            (kAudioSubTapDriftCompensationKey, CFBoolean::new(true)),
        ])]);
        let description = dictionary(&[
            (
                kAudioAggregateDeviceNameKey,
                &CFString::from_static_str("meeting-minutes-ai"),
            ),
            (kAudioAggregateDeviceUIDKey, &CFString::from_str(&id)),
            (kAudioAggregateDeviceIsPrivateKey, CFBoolean::new(true)),
            (kAudioAggregateDeviceTapAutoStartKey, CFBoolean::new(false)),
            (kAudioAggregateDeviceTapListKey, &taps),
        ]);
        let mut device = NO_OBJECT;
        hal::check(unsafe {
            AudioHardwareCreateAggregateDevice((*description).as_ref(), NonNull::from(&mut device))
        })?;
        Ok(Self(device))
    }

    fn rate(&self) -> Result<f64, CaptureError> {
        hal::get(self.0, kAudioDevicePropertyNominalSampleRate)
    }
}

impl Drop for AggregateDevice {
    fn drop(&mut self) {
        unsafe { AudioHardwareDestroyAggregateDevice(self.0) };
    }
}

pub(super) fn dictionary(
    entries: &[(&CStr, &CFType)],
) -> CFRetained<CFDictionary<CFString, CFType>> {
    let keys: Vec<_> = entries
        .iter()
        .map(|(key, _)| CFString::from_str(key.to_str().expect("Core Audio's keys are ASCII")))
        .collect();
    let keys: Vec<&CFString> = keys.iter().map(|key| &**key).collect();
    let values: Vec<&CFType> = entries.iter().map(|(_, value)| *value).collect();
    CFDictionary::from_slices(&keys, &values)
}

/// The two functions that came with macOS 14.2. Linking them would keep the whole app from starting
/// on 14.0 and 14.1, so they are looked up.
struct TapFunctions {
    create: unsafe extern "C" fn(&CATapDescription, *mut AudioObjectID) -> i32,
    destroy: unsafe extern "C" fn(AudioObjectID) -> i32,
}

impl TapFunctions {
    fn get() -> Option<&'static Self> {
        static FOUND: OnceLock<Option<TapFunctions>> = OnceLock::new();
        FOUND
            .get_or_init(|| unsafe {
                AnyClass::get(c"CATapDescription")?;
                let create = symbol(RTLD_DEFAULT, c"AudioHardwareCreateProcessTap")?;
                let destroy = symbol(RTLD_DEFAULT, c"AudioHardwareDestroyProcessTap")?;
                Some(Self { create, destroy })
            })
            .as_ref()
    }
}
