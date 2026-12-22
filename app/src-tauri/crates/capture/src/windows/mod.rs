//! Windows: WASAPI for microphones and output devices, and its process loopback for one app.

mod devices;
#[cfg(test)]
mod loopback_test;
mod processes;
mod stream;

use std::{collections::HashMap, sync::Mutex};

use windows::{
    Win32::{
        Foundation::{E_ACCESSDENIED, ERROR_NOT_FOUND, RPC_E_CHANGED_MODE},
        Media::Audio::{
            AUDCLNT_E_DEVICE_IN_USE, AUDCLNT_E_DEVICE_INVALIDATED,
            AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED,
        },
        System::{
            Com::{COINIT_MULTITHREADED, CoInitializeEx, CoUninitialize},
            Performance::{QueryPerformanceCounter, QueryPerformanceFrequency},
            Registry::{HKEY, HKEY_CURRENT_USER, HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RegGetValueW},
        },
    },
    core::{HSTRING, PCWSTR, w},
};

use crate::{
    Access, CaptureError, Sources,
    platform::{Feed, Platform, Source, Stream, Time},
};
use devices::Flow;
use processes::Processes;
use stream::{Target, WasapiStream};

/// The first Windows 10 build with process loopback, version 2004.
const PROCESS_LOOPBACK_BUILD: u32 = 19041;

#[derive(Default)]
pub(crate) struct Current {
    /// The program behind each app id that was opened, to find the app again after a restart.
    programs: Mutex<HashMap<String, String>>,
}

impl Platform for Current {
    fn clock(&self) -> fn() -> Time {
        now
    }

    fn sources(&self) -> Result<Sources, CaptureError> {
        let _com = Com::enter();
        let apps_supported = windows_build().is_none_or(|build| build >= PROCESS_LOOPBACK_BUILD);
        Ok(Sources {
            microphone_access: microphone_access(),
            output_access: Access::Granted,
            app_access: if apps_supported {
                Access::Granted
            } else {
                Access::Unsupported
            },
            microphones: devices::list(Flow::Microphone)?,
            outputs: devices::list(Flow::Output)?,
            apps: if apps_supported {
                devices::apps(&Processes::now()?)?
            } else {
                Vec::new()
            },
        })
    }

    fn open(&self, source: &Source, feed: Feed) -> Result<Box<dyn Stream>, CaptureError> {
        let com = Com::enter();
        let target = match source {
            Source::Microphone(id) => Target::device(Flow::Microphone, id)?,
            Source::Output(id) => Target::device(Flow::Output, id)?,
            Source::App(id) => self.app(id)?,
        };
        Ok(Box::new(WasapiStream::open(com, target, feed)?))
    }
}

impl Current {
    fn app(&self, id: &str) -> Result<Target, CaptureError> {
        let processes = Processes::now()?;
        let mut programs = self
            .programs
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner);
        let pid: u32 = id.parse().map_err(|_| CaptureError::SourceMissing)?;
        let running = processes.program(pid);
        let program = match programs.get(id) {
            Some(program) => program.clone(),
            None => {
                let program = running.ok_or(CaptureError::SourceMissing)?.to_owned();
                programs.insert(id.to_owned(), program.clone());
                program
            }
        };
        if running == Some(&program) {
            return Target::app(processes.root(pid));
        }
        // Only a process that already has an audio session. Guessing among the others could settle
        // on a helper that never plays anything, and the track would stay silent.
        let restarted = devices::apps(&processes)?
            .into_iter()
            .filter_map(|app| app.id.parse().ok())
            .find(|pid| processes.program(*pid) == Some(&program))
            .ok_or(CaptureError::SourceMissing)?;
        Target::app(restarted)
    }
}

/// COM for the current thread, for as long as this lives.
struct Com {
    entered: bool,
}

impl Com {
    fn enter() -> Self {
        let result = unsafe { CoInitializeEx(None, COINIT_MULTITHREADED) };
        // A UI thread already has COM in its own mode, which also works for these calls.
        debug_assert!(result.is_ok() || result == RPC_E_CHANGED_MODE);
        Self {
            entered: result.is_ok(),
        }
    }
}

impl Drop for Com {
    fn drop(&mut self) {
        if self.entered {
            unsafe { CoUninitialize() };
        }
    }
}

/// The performance counter, which WASAPI also uses to say when a packet was heard.
fn now() -> Time {
    let (mut count, mut frequency) = (0, 0);
    unsafe {
        // Both cannot fail since Windows XP.
        let _ = QueryPerformanceCounter(&mut count);
        let _ = QueryPerformanceFrequency(&mut frequency);
    }
    Time((i128::from(count) * 1_000_000_000 / i128::from(frequency)) as i64)
}

impl From<windows::core::Error> for CaptureError {
    fn from(error: windows::core::Error) -> Self {
        let code = error.code();
        if code == E_ACCESSDENIED {
            Self::PermissionRefused
        } else if [
            AUDCLNT_E_DEVICE_IN_USE,
            AUDCLNT_E_EXCLUSIVE_MODE_NOT_ALLOWED,
        ]
        .contains(&code)
        {
            Self::SourceBusy
        } else if [AUDCLNT_E_DEVICE_INVALIDATED, ERROR_NOT_FOUND.to_hresult()].contains(&code) {
            Self::SourceMissing
        } else {
            Self::Device(format!("{} ({code:?})", error.message()))
        }
    }
}

/// The privacy switches for microphones. Windows has no question for desktop programs, so access is
/// either granted or refused.
fn microphone_access() -> Access {
    const SWITCH: PCWSTR = w!(
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"
    );
    const DESKTOP_SWITCH: PCWSTR = w!(
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged"
    );
    let refused = [
        (HKEY_LOCAL_MACHINE, SWITCH),
        (HKEY_CURRENT_USER, SWITCH),
        (HKEY_CURRENT_USER, DESKTOP_SWITCH),
    ]
    .into_iter()
    .any(|(root, key)| registry_text(root, key, w!("Value")).as_deref() == Some("Deny"));
    if refused {
        Access::PermissionRefused
    } else {
        Access::Granted
    }
}

fn windows_build() -> Option<u32> {
    registry_text(
        HKEY_LOCAL_MACHINE,
        w!(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion"),
        w!("CurrentBuildNumber"),
    )?
    .parse()
    .ok()
}

fn registry_text(root: HKEY, key: PCWSTR, value: PCWSTR) -> Option<String> {
    let mut text = [0u16; 64];
    let mut bytes = size_of_val(&text) as u32;
    unsafe {
        RegGetValueW(
            root,
            key,
            value,
            RRF_RT_REG_SZ,
            None,
            Some(text.as_mut_ptr().cast()),
            Some(&mut bytes),
        )
    }
    .ok()
    .ok()?;
    Some(until_zero(&text))
}

fn until_zero(text: &[u16]) -> String {
    let length = text.iter().position(|unit| *unit == 0);
    HSTRING::from_wide(&text[..length.unwrap_or(text.len())]).to_string_lossy()
}
