//! What there is to record. Nothing here opens an audio stream.

use windows::{
    Win32::{
        Devices::FunctionDiscovery::PKEY_Device_FriendlyName,
        Media::Audio::{
            AudioSessionStateActive, AudioSessionStateExpired, DEVICE_STATE_ACTIVE, EDataFlow,
            IAudioSessionControl2, IAudioSessionManager2, IMMDevice, IMMDeviceEnumerator,
            MMDeviceEnumerator, eCapture, eCommunications, eRender,
        },
        System::Com::{
            CLSCTX_ALL, CoCreateInstance, CoTaskMemFree, STGM_READ,
            StructuredStorage::PropVariantToStringAlloc,
        },
    },
    core::{HSTRING, Interface, PWSTR},
};

use super::processes::Processes;
use crate::{App, CaptureError, DEFAULT_DEVICE, Device};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Flow {
    Microphone,
    Output,
}

impl From<Flow> for EDataFlow {
    fn from(flow: Flow) -> Self {
        match flow {
            Flow::Microphone => eCapture,
            Flow::Output => eRender,
        }
    }
}

fn enumerator() -> windows::core::Result<IMMDeviceEnumerator> {
    unsafe { CoCreateInstance(&MMDeviceEnumerator, None, CLSCTX_ALL) }
}

/// The device chosen as `id`, or the default one while the chosen one is not connected.
pub(super) fn find(flow: Flow, id: &str) -> Result<(IMMDevice, String), CaptureError> {
    let enumerator = enumerator()?;
    let chosen = (id != DEFAULT_DEVICE)
        .then(|| unsafe { enumerator.GetDevice(&HSTRING::from(id)) }.ok())
        .flatten()
        .filter(|device| unsafe { device.GetState() } == Ok(DEVICE_STATE_ACTIVE));
    let device = match chosen {
        Some(device) => device,
        None => unsafe { enumerator.GetDefaultAudioEndpoint(flow.into(), eCommunications)? },
    };
    let id = id_of(&device)?;
    Ok((device, id))
}

pub(super) fn list(flow: Flow) -> Result<Vec<Device>, CaptureError> {
    let mut devices = active(flow)?
        .iter()
        .map(|device| {
            Ok(Device {
                id: id_of(device)?,
                name: name_of(device)?,
            })
        })
        .collect::<windows::core::Result<Vec<_>>>()?;
    if let Ok((default, _)) = find(flow, DEFAULT_DEVICE) {
        let name = format!("系統預設（{}）", name_of(&default)?);
        devices.insert(
            0,
            Device {
                id: DEFAULT_DEVICE.into(),
                name,
            },
        );
    }
    Ok(devices)
}

/// The apps with an audio session on any output device, playing ones first. An app that is silent
/// now keeps its session, so a call can be chosen before anybody speaks.
pub(super) fn apps(processes: &Processes) -> Result<Vec<App>, CaptureError> {
    let own = processes.root(std::process::id());
    let mut apps: Vec<App> = Vec::new();
    for device in active(Flow::Output)? {
        // One device that fails must not hide the apps on the others.
        let Ok(sessions) = sessions(&device) else {
            continue;
        };
        for (pid, playing) in sessions {
            let root = processes.root(pid);
            if root == own || processes.program(root).is_none() {
                continue;
            }
            let id = root.to_string();
            match apps.iter_mut().find(|app| app.id == id) {
                Some(app) => app.playing |= playing,
                None => apps.push(App {
                    id,
                    name: processes.name(root),
                    playing,
                }),
            }
        }
    }
    apps.sort_by(|a, b| (!a.playing, &a.name).cmp(&(!b.playing, &b.name)));
    Ok(apps)
}

fn sessions(device: &IMMDevice) -> windows::core::Result<Vec<(u32, bool)>> {
    let mut found = Vec::new();
    unsafe {
        let manager: IAudioSessionManager2 = device.Activate(CLSCTX_ALL, None)?;
        let sessions = manager.GetSessionEnumerator()?;
        for index in 0..sessions.GetCount()? {
            let session: IAudioSessionControl2 = sessions.GetSession(index)?.cast()?;
            let state = session.GetState()?;
            // S_OK means yes and S_FALSE means no.
            let system_sounds = session.IsSystemSoundsSession().0 == 0;
            if state == AudioSessionStateExpired || system_sounds {
                continue;
            }
            if let Ok(pid) = session.GetProcessId() {
                found.push((pid, state == AudioSessionStateActive));
            }
        }
    }
    Ok(found)
}

fn active(flow: Flow) -> windows::core::Result<Vec<IMMDevice>> {
    unsafe {
        let devices = enumerator()?.EnumAudioEndpoints(flow.into(), DEVICE_STATE_ACTIVE)?;
        (0..devices.GetCount()?)
            .map(|index| devices.Item(index))
            .collect()
    }
}

fn id_of(device: &IMMDevice) -> windows::core::Result<String> {
    unsafe { device.GetId() }.map(owned)
}

pub(super) fn name_of(device: &IMMDevice) -> windows::core::Result<String> {
    unsafe {
        let value = device
            .OpenPropertyStore(STGM_READ)?
            .GetValue(&PKEY_Device_FriendlyName)?;
        PropVariantToStringAlloc(&value).map(owned)
    }
}

/// Copies a string that COM allocated for us, and frees it.
fn owned(text: PWSTR) -> String {
    unsafe {
        let copy = String::from_utf16_lossy(text.as_wide());
        CoTaskMemFree(Some(text.0.cast()));
        copy
    }
}
