//! Microphones, straight from the hardware layer of Core Audio.

use objc2_core_audio::{
    AudioObjectID, kAudioDevicePropertyDeviceIsAlive, kAudioDevicePropertyDeviceUID,
    kAudioDevicePropertyNominalSampleRate, kAudioDevicePropertyStreams,
    kAudioHardwarePropertyDefaultInputDevice, kAudioHardwarePropertyDevices,
    kAudioObjectPropertyName, kAudioObjectPropertyScopeGlobal, kAudioObjectPropertyScopeInput,
};

use super::{
    hal::{self, NO_OBJECT, SYSTEM},
    io::Io,
    tap::OWN_DEVICE,
};
use crate::{
    CaptureError, DEFAULT_DEVICE, Device,
    platform::{Feed, Health, Stream},
};

pub(super) struct MicrophoneStream {
    _io: Io,
    chosen: String,
    device: AudioObjectID,
    rate: f64,
}

impl MicrophoneStream {
    pub fn open(chosen: &str, feed: Feed) -> Result<Self, CaptureError> {
        let device = find(chosen)?;
        let rate = rate(device)?;
        Ok(Self {
            _io: Io::start(device, rate as u32, feed)?,
            chosen: chosen.to_owned(),
            device,
            rate,
        })
    }
}

impl Stream for MicrophoneStream {
    fn name(&self) -> String {
        name(self.device).unwrap_or_default()
    }

    fn health(&mut self) -> Health {
        let alive = hal::get::<u32>(self.device, kAudioDevicePropertyDeviceIsAlive);
        if !matches!(alive, Ok(1..)) {
            return Health::Lost;
        }
        // A Bluetooth headset changes its rate when a call starts or ends.
        match (find(&self.chosen), rate(self.device)) {
            (Ok(device), Ok(rate)) if device == self.device && rate == self.rate => Health::Live,
            (Ok(_), Ok(_)) => Health::Moved,
            _ => Health::Lost,
        }
    }
}

pub(super) fn list() -> Result<Vec<Device>, CaptureError> {
    let mut devices: Vec<Device> = present()?
        .into_iter()
        .filter_map(|(device, id)| {
            Some(Device {
                name: name(device).ok()?,
                id,
            })
        })
        .collect();
    if let Ok(name) = find(DEFAULT_DEVICE).and_then(name) {
        devices.insert(
            0,
            Device {
                id: DEFAULT_DEVICE.into(),
                name: format!("系統預設（{name}）"),
            },
        );
    }
    Ok(devices)
}

/// The device chosen as `id`, or the default one while the chosen one is not connected.
fn find(id: &str) -> Result<AudioObjectID, CaptureError> {
    if id != DEFAULT_DEVICE
        && let Some((device, _)) = present()?.into_iter().find(|(_, uid)| uid == id)
    {
        return Ok(device);
    }
    match hal::get(SYSTEM, kAudioHardwarePropertyDefaultInputDevice)? {
        NO_OBJECT => Err(CaptureError::SourceMissing),
        device => Ok(device),
    }
}

/// Every connected microphone with its lasting id.
fn present() -> Result<Vec<(AudioObjectID, String)>, CaptureError> {
    let devices = hal::get_objects(
        SYSTEM,
        kAudioHardwarePropertyDevices,
        kAudioObjectPropertyScopeGlobal,
    )?;
    Ok(devices
        .into_iter()
        .filter(|device| {
            hal::get_objects(
                *device,
                kAudioDevicePropertyStreams,
                kAudioObjectPropertyScopeInput,
            )
            .is_ok_and(|streams| !streams.is_empty())
        })
        .filter_map(|device| {
            Some((
                device,
                hal::get_text(device, kAudioDevicePropertyDeviceUID).ok()?,
            ))
        })
        .filter(|(_, uid)| !uid.starts_with(OWN_DEVICE))
        .collect())
}

fn name(device: AudioObjectID) -> Result<String, CaptureError> {
    hal::get_text(device, kAudioObjectPropertyName)
}

fn rate(device: AudioObjectID) -> Result<f64, CaptureError> {
    hal::get(device, kAudioDevicePropertyNominalSampleRate)
}
