//! Which app each process with sound belongs to. A browser or a meeting app plays from a helper
//! process, and the person only knows the app.

use std::{
    ffi::c_int,
    os::unix::ffi::OsStringExt,
    path::{Component, Path, PathBuf},
    sync::OnceLock,
};

use libc::{PROC_PIDPATHINFO_MAXSIZE, RTLD_DEFAULT, proc_pidpath};
use objc2::rc::Retained;
use objc2_core_audio::{
    AudioObjectID, kAudioHardwarePropertyProcessObjectList, kAudioObjectPropertyScopeGlobal,
    kAudioProcessPropertyIsRunningOutput, kAudioProcessPropertyPID,
};
use objc2_foundation::{NSBundle, NSNumber, NSString};

use super::{
    hal::{self, SYSTEM},
    symbol,
};
use crate::{App, CaptureError};

/// The apps that opened the audio system, playing ones first. An app keeps its place in Core
/// Audio's list while it is silent, so a call can be chosen before anybody speaks.
pub(super) fn list() -> Result<Vec<App>, CaptureError> {
    let own = owner(std::process::id() as c_int);
    let mut apps: Vec<App> = Vec::new();
    for object in objects()? {
        let Some(path) = owner_of_object(object).filter(|path| Some(path) != own.as_ref()) else {
            continue;
        };
        let playing = matches!(
            hal::get(object, kAudioProcessPropertyIsRunningOutput),
            Ok(1u32)
        );
        let id = path.to_string_lossy().into_owned();
        if let Some(app) = apps.iter_mut().find(|app| app.id == id) {
            app.playing |= playing;
        } else if is_for_people(&path, playing) {
            apps.push(App {
                name: name(&path),
                id,
                playing,
            });
        }
    }
    apps.sort_by_key(|app| (!app.playing, app.name.to_lowercase()));
    Ok(apps)
}

/// Every process with sound, of any program.
pub(super) fn objects() -> Result<Vec<AudioObjectID>, CaptureError> {
    hal::get_objects(
        SYSTEM,
        kAudioHardwarePropertyProcessObjectList,
        kAudioObjectPropertyScopeGlobal,
    )
}

/// Those of `objects` that belong to the app with this id.
pub(super) fn of_app(objects: &[AudioObjectID], id: &str) -> Vec<AudioObjectID> {
    objects
        .iter()
        .copied()
        .filter(|object| owner_of_object(*object).is_some_and(|path| path == Path::new(id)))
        .collect()
}

pub(super) fn name(app: &Path) -> String {
    ["CFBundleDisplayName", "CFBundleName"]
        .iter()
        .find_map(|key| info(app, key)?.downcast::<NSString>().ok())
        .map(|name| name.to_string())
        .filter(|name| !name.is_empty())
        .or_else(|| Some(app.file_stem()?.to_string_lossy().into_owned()))
        .unwrap_or_default()
}

fn owner_of_object(object: AudioObjectID) -> Option<PathBuf> {
    owner(hal::get(object, kAudioProcessPropertyPID).ok()?)
}

/// The app bundle around a process, else the one around the process that macOS holds responsible
/// for it, as with Safari's audio, else the program itself.
fn owner(pid: c_int) -> Option<PathBuf> {
    let program = program(pid)?;
    outermost_bundle(&program)
        .or_else(|| outermost_bundle(&self::program(responsible(pid)?)?))
        .or(Some(program))
}

fn outermost_bundle(program: &Path) -> Option<PathBuf> {
    let mut bundle = PathBuf::new();
    for component in program.parent()?.components() {
        bundle.push(component);
        if matches!(component, Component::Normal(name) if Path::new(name).extension().is_some_and(|end| end == "app"))
        {
            return Some(bundle);
        }
    }
    None
}

/// Background agents and system services hide until they play something.
fn is_for_people(path: &Path, playing: bool) -> bool {
    if path.extension().is_some_and(|end| end == "app") {
        playing
            || !["LSUIElement", "LSBackgroundOnly"]
                .iter()
                .any(|key| is_set(path, key))
    } else {
        playing
            && !["/System", "/usr/libexec", "/usr/sbin"]
                .iter()
                .any(|root| path.starts_with(root))
    }
}

fn is_set(app: &Path, key: &str) -> bool {
    info(app, key).is_some_and(|value| match value.downcast::<NSNumber>() {
        Ok(number) => number.as_bool(),
        Err(value) => value
            .downcast::<NSString>()
            .is_ok_and(|text| ["1", "YES", "true"].contains(&text.to_string().as_str())),
    })
}

fn info(app: &Path, key: &str) -> Option<Retained<objc2::runtime::AnyObject>> {
    NSBundle::bundleWithPath(&NSString::from_str(app.to_str()?))?
        .objectForInfoDictionaryKey(&NSString::from_str(key))
}

fn program(pid: c_int) -> Option<PathBuf> {
    let mut path = vec![0u8; PROC_PIDPATHINFO_MAXSIZE as usize];
    let length = unsafe { proc_pidpath(pid, path.as_mut_ptr().cast(), path.len() as u32) };
    path.truncate(usize::try_from(length).ok().filter(|length| *length > 0)?);
    Some(std::ffi::OsString::from_vec(path).into())
}

/// The process whose permissions and whose name macOS uses for `pid`. The function is private, and
/// Chromium and Firefox use it too.
fn responsible(pid: c_int) -> Option<c_int> {
    static FOUND: OnceLock<Option<unsafe extern "C" fn(c_int) -> c_int>> = OnceLock::new();
    let find = FOUND.get_or_init(|| unsafe {
        symbol(RTLD_DEFAULT, c"responsibility_get_pid_responsible_for_pid")
    });
    Some(unsafe { find.as_ref()?(pid) }).filter(|owner| *owner > 0)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn bundle(program: &str) -> Option<PathBuf> {
        outermost_bundle(Path::new(program))
    }

    #[test]
    fn a_helper_belongs_to_the_app_around_it() {
        assert_eq!(
            bundle(
                "/Applications/Discord.app/Contents/Frameworks/Discord Helper (Renderer).app/Contents/MacOS/Discord Helper (Renderer)"
            ),
            Some("/Applications/Discord.app".into())
        );
        assert_eq!(bundle("/usr/local/bin/mpv"), None);
        assert_eq!(bundle("/opt/odd.app"), None);
    }

    #[test]
    fn a_running_program_is_found() {
        let own = owner(std::process::id() as c_int).unwrap();
        assert!(own.is_absolute(), "{own:?}");
        assert!(responsible(std::process::id() as c_int).is_some());
    }

    #[test]
    fn a_system_app_has_its_name() {
        assert_eq!(name(Path::new("/System/Applications/Music.app")), "Music");
        assert_eq!(name(Path::new("/opt/some-player")), "some-player");
    }
}
