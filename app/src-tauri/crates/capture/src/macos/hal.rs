//! The properties of Core Audio's objects, as plain values.

use std::{
    mem::MaybeUninit,
    ptr::{NonNull, null},
};

use objc2_core_audio::{
    AudioObjectGetPropertyData, AudioObjectGetPropertyDataSize, AudioObjectID,
    AudioObjectPropertyAddress, AudioObjectPropertyScope, AudioObjectPropertySelector,
    AudioObjectSetPropertyData, kAudioDevicePermissionsError, kAudioHardwareBadDeviceError,
    kAudioHardwareBadObjectError, kAudioHardwareBadStreamError, kAudioObjectPropertyElementMain,
    kAudioObjectPropertyScopeGlobal, kAudioObjectSystemObject,
};
use objc2_core_foundation::{CFRetained, CFString};

use crate::CaptureError;

pub(super) const SYSTEM: AudioObjectID = kAudioObjectSystemObject as AudioObjectID;
pub(super) const NO_OBJECT: AudioObjectID = 0;

pub(super) fn check(status: i32) -> Result<(), CaptureError> {
    #[allow(non_upper_case_globals)]
    match status {
        0 => Ok(()),
        kAudioHardwareBadDeviceError
        | kAudioHardwareBadObjectError
        | kAudioHardwareBadStreamError => Err(CaptureError::SourceMissing),
        // Another program holds the device in hog mode.
        kAudioDevicePermissionsError => Err(CaptureError::SourceBusy),
        _ => Err(CaptureError::Device(describe(status))),
    }
}

/// Core Audio's codes are mostly four letters in one number.
fn describe(status: i32) -> String {
    let letters = status.to_be_bytes();
    if letters.iter().all(u8::is_ascii_graphic) {
        format!(
            "Core Audio '{}'",
            letters.map(char::from).iter().collect::<String>()
        )
    } else {
        format!("Core Audio {status}")
    }
}

/// Values that Core Audio copies as they are.
///
/// # Safety
/// Every bit pattern of the type's size must be a valid value.
pub(super) unsafe trait Plain: Copy {}
unsafe impl Plain for u32 {}
unsafe impl Plain for i32 {}
unsafe impl Plain for f64 {}
unsafe impl Plain for *const CFString {}

fn address(
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope,
) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress {
        mSelector: selector,
        mScope: scope,
        mElement: kAudioObjectPropertyElementMain,
    }
}

pub(super) fn get<T: Plain>(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
) -> Result<T, CaptureError> {
    let mut address = address(selector, kAudioObjectPropertyScopeGlobal);
    let mut size = size_of::<T>() as u32;
    let mut value = MaybeUninit::<T>::uninit();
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
    if size as usize != size_of::<T>() {
        return Err(CaptureError::Device(format!(
            "property {selector:#x} has {size} bytes"
        )));
    }
    Ok(unsafe { value.assume_init() })
}

pub(super) fn set<T: Plain>(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
    mut value: T,
) -> Result<(), CaptureError> {
    let mut address = address(selector, kAudioObjectPropertyScopeGlobal);
    check(unsafe {
        AudioObjectSetPropertyData(
            object,
            NonNull::from(&mut address),
            0,
            null(),
            size_of::<T>() as u32,
            NonNull::from(&mut value).cast(),
        )
    })
}

pub(super) fn get_text(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
) -> Result<String, CaptureError> {
    let text: *const CFString = get(object, selector)?;
    // The caller owns the string that Core Audio returns.
    Ok(NonNull::new(text.cast_mut())
        .map(|text| unsafe { CFRetained::from_raw(text) }.to_string())
        .unwrap_or_default())
}

pub(super) fn get_objects(
    object: AudioObjectID,
    selector: AudioObjectPropertySelector,
    scope: AudioObjectPropertyScope,
) -> Result<Vec<AudioObjectID>, CaptureError> {
    let mut address = address(selector, scope);
    let mut size = 0;
    check(unsafe {
        AudioObjectGetPropertyDataSize(
            object,
            NonNull::from(&mut address),
            0,
            null(),
            NonNull::from(&mut size),
        )
    })?;
    let mut objects = vec![NO_OBJECT; size as usize / size_of::<AudioObjectID>()];
    if objects.is_empty() {
        return Ok(objects);
    }
    check(unsafe {
        AudioObjectGetPropertyData(
            object,
            NonNull::from(&mut address),
            0,
            null(),
            NonNull::from(&mut size),
            NonNull::from(&mut objects[..]).cast(),
        )
    })?;
    objects.truncate(size as usize / size_of::<AudioObjectID>());
    Ok(objects)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failure_names_core_audios_code() {
        let error = check(i32::from_be_bytes(*b"nope")).unwrap_err();
        assert!(error.to_string().contains("'nope'"));
        assert!(check(-50).unwrap_err().to_string().contains("-50"));
        assert_eq!(
            check(i32::from_be_bytes(*b"!dev")).unwrap_err().code(),
            "capture_source_missing"
        );
    }
}
