//! Whether the person allowed recording, and asking when nobody did yet.
//!
//! Apple offers no public way to read or to ask for the permission for the computer's sound. Core
//! Audio asks by itself when a tap is opened, but every call to it then hangs for up to a minute
//! until the person answers. So this asks first, through two functions of the private TCC framework
//! that are looked up at run time. Without them the state stays [`Access::PermissionNeeded`] and
//! Core Audio asks.

use std::{
    ffi::CStr,
    sync::{OnceLock, mpsc},
    time::Duration,
};

use block2::{DynBlock, RcBlock};
use libc::{RTLD_NOW, dlopen};
use objc2::runtime::Bool;
use objc2_av_foundation::{AVAuthorizationStatus, AVCaptureDevice, AVMediaType, AVMediaTypeAudio};
use objc2_core_foundation::{CFDictionary, CFString};

use super::symbol;
use crate::{Access, CaptureError};

/// Shorter than the session waits, so that the person reads why nothing started.
const ANSWER_TIMEOUT: Duration = Duration::from_secs(55);
const TCC: &CStr = c"/System/Library/PrivateFrameworks/TCC.framework/Versions/A/TCC";
const COMPUTER_SOUND: &str = "kTCCServiceAudioCapture";

pub(super) fn microphone() -> Access {
    match unsafe { AVCaptureDevice::authorizationStatusForMediaType(audio()) } {
        AVAuthorizationStatus::Authorized => Access::Granted,
        AVAuthorizationStatus::NotDetermined => Access::PermissionNeeded,
        // `Restricted` is a rule by whoever manages the computer.
        _ => Access::PermissionRefused,
    }
}

pub(super) fn computer_sound() -> Access {
    let Some(tcc) = Tcc::get() else {
        return Access::PermissionNeeded;
    };
    match unsafe { (tcc.preflight)(&CFString::from_static_str(COMPUTER_SOUND), None) } {
        0 => Access::Granted,
        1 => Access::PermissionRefused,
        _ => Access::PermissionNeeded,
    }
}

pub(super) fn ask_for_microphone() -> Result<(), CaptureError> {
    ask(microphone(), |answer| unsafe {
        AVCaptureDevice::requestAccessForMediaType_completionHandler(audio(), answer);
    })
}

pub(super) fn ask_for_computer_sound() -> Result<(), CaptureError> {
    let Some(tcc) = Tcc::get() else {
        return Ok(());
    };
    ask(computer_sound(), |answer| unsafe {
        (tcc.request)(&CFString::from_static_str(COMPUTER_SOUND), None, answer);
    })
}

fn ask(access: Access, request: impl FnOnce(&DynBlock<dyn Fn(Bool)>)) -> Result<(), CaptureError> {
    match access {
        Access::Granted => return Ok(()),
        Access::PermissionNeeded => {}
        Access::PermissionRefused | Access::Unsupported => {
            return Err(CaptureError::PermissionRefused);
        }
    }
    let (answered, answer) = mpsc::sync_channel(1);
    request(&RcBlock::new(move |allowed: Bool| {
        let _ = answered.try_send(allowed.as_bool());
    }));
    match answer.recv_timeout(ANSWER_TIMEOUT) {
        Ok(true) => Ok(()),
        Ok(false) => Err(CaptureError::PermissionRefused),
        Err(_) => Err(CaptureError::PermissionNeeded),
    }
}

fn audio() -> &'static AVMediaType {
    unsafe { AVMediaTypeAudio }.expect("AVFoundation has it since macOS 10.7")
}

struct Tcc {
    preflight: unsafe extern "C" fn(&CFString, Option<&CFDictionary>) -> i32,
    request: unsafe extern "C" fn(&CFString, Option<&CFDictionary>, &DynBlock<dyn Fn(Bool)>),
}

impl Tcc {
    fn get() -> Option<&'static Self> {
        static FOUND: OnceLock<Option<Tcc>> = OnceLock::new();
        FOUND
            .get_or_init(|| unsafe {
                let library = dlopen(TCC.as_ptr(), RTLD_NOW);
                if library.is_null() {
                    return None;
                }
                let preflight = symbol(library, c"TCCAccessPreflight")?;
                let request = symbol(library, c"TCCAccessRequest")?;
                Some(Self { preflight, request })
            })
            .as_ref()
    }
}
