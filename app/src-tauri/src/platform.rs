//! What the shell does differently per operating system, as plain functions of an `Os` value, so each
//! branch is tested on whatever machine runs `cargo test`. Ending a program with everything it
//! started needs system calls and lives in `family`.

use std::ffi::OsString;
use std::path::{Path, PathBuf};

use crate::recorder::Feature;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Os {
    Windows,
    Mac,
    Linux,
}

impl Os {
    pub const CURRENT: Os = if cfg!(windows) {
        Os::Windows
    } else if cfg!(target_os = "macos") {
        Os::Mac
    } else {
        Os::Linux
    };

    /// The backend's program inside the resource folder.
    pub fn packaged_backend(self) -> &'static Path {
        Path::new(match self {
            Os::Windows => "backend/backend.exe",
            Os::Mac | Os::Linux => "backend/backend",
        })
    }

    /// The interpreter of a repository's virtual environment, relative to the repository.
    pub fn venv_python(self) -> &'static Path {
        Path::new(match self {
            Os::Windows => ".venv/Scripts/python.exe",
            Os::Mac | Os::Linux => ".venv/bin/python",
        })
    }

    /// The folder that holds the data folders of the person's programs.
    pub fn data_base(self, local_app_data: Option<OsString>, home: &Path) -> PathBuf {
        match self {
            Os::Windows => local_app_data
                .filter(|dir| !dir.is_empty())
                .map_or_else(|| home.join("AppData").join("Local"), PathBuf::from),
            Os::Mac => home.join("Library").join("Application Support"),
            Os::Linux => home.join(".local").join("share"),
        }
    }

    /// Whether an update swaps the app's files under the running app, so the shell stops the backend
    /// first and starts the app again itself. The Windows installer ends and starts the app.
    pub fn replaces_itself(self) -> bool {
        self != Os::Windows
    }

    /// A copy of the Mac app that cannot be replaced where it runs: macOS runs a downloaded app that
    /// was never moved from a random read-only path (App Translocation), and a disk image is
    /// read-only too.
    pub fn must_move_to_applications(self, exe: &Path, read_only: bool) -> bool {
        self == Os::Mac
            && (read_only
                || exe
                    .components()
                    .any(|part| part.as_os_str() == "AppTranslocation"))
    }

    /// Whether quitting from the system's own menu skips the window's close request, so the app
    /// needs a menu whose quit item asks the window.
    pub fn quits_from_a_menu(self) -> bool {
        self == Os::Mac
    }

    /// How to install a release by hand.
    pub fn install_by_hand(self) -> &'static str {
        match self {
            Os::Windows => "請到專案頁面下載安裝檔，重新安裝。",
            Os::Mac => {
                "請到專案頁面下載磁碟映像檔（.dmg），把 App 拖進「應用程式」資料夾，取代舊的那一個。"
            }
            Os::Linux => "請到專案頁面下載新的 AppImage 或 .deb，取代現在這一個。",
        }
    }

    /// Where the person allows `feature` after refusing it.
    pub fn allow_in_settings(self, feature: Feature) -> &'static str {
        match (self, feature) {
            (Os::Windows, Feature::Microphone) => {
                "請打開「設定 > 隱私權與安全性 > 麥克風」，允許桌面應用程式使用麥克風。"
            }
            (Os::Mac, Feature::Microphone) => {
                "請打開「系統設定 > 隱私權與安全性 > 麥克風」，允許這個 App，然後重新打開 App。"
            }
            (Os::Mac, Feature::SystemSound | Feature::AppSound) => {
                "請打開「系統設定 > 隱私權與安全性 > 螢幕與系統錄音」，允許這個 App，然後重新打開 App。"
            }
            (Os::Windows, Feature::SystemSound | Feature::AppSound) | (Os::Linux, _) => {
                "請在系統的隱私權或聲音設定允許這個 App。"
            }
        }
    }
}

/// Whether `path` is on a file system mounted read-only. A folder this account may merely not write
/// is not: the updater asks for an administrator there.
#[cfg(unix)]
fn on_read_only_volume(path: &Path) -> bool {
    use std::os::unix::ffi::OsStrExt;
    let Ok(path) = std::ffi::CString::new(path.as_os_str().as_bytes()) else {
        return false;
    };
    // SAFETY: a valid NUL-terminated string that outlives the call, which only reads it.
    let refused = unsafe { libc::access(path.as_ptr(), libc::W_OK) } != 0;
    refused && std::io::Error::last_os_error().raw_os_error() == Some(libc::EROFS)
}

#[cfg(not(unix))]
fn on_read_only_volume(_path: &Path) -> bool {
    false
}

/// The app's data folder. `MMA_USER_DATA` names another one, which the test drivers do.
pub fn user_data() -> PathBuf {
    if let Some(dir) = own_data_folder() {
        return dir;
    }
    let home = std::env::home_dir().unwrap_or_else(|| PathBuf::from("/"));
    Os::CURRENT
        .data_base(std::env::var_os("LOCALAPPDATA"), &home)
        .join(env!("CARGO_PKG_NAME"))
}

pub fn own_data_folder() -> Option<PathBuf> {
    std::env::var_os(USER_DATA)
        .filter(|dir| !dir.is_empty())
        .map(PathBuf::from)
}

pub const USER_DATA: &str = "MMA_USER_DATA";

pub fn must_move_to_applications() -> bool {
    std::env::current_exe()
        .is_ok_and(|exe| Os::CURRENT.must_move_to_applications(&exe, on_read_only_volume(&exe)))
}

#[cfg(test)]
mod tests {
    use super::*;

    const EVERY: [Os; 3] = [Os::Windows, Os::Mac, Os::Linux];

    #[test]
    fn the_data_folder_is_where_each_system_keeps_them() {
        let home = Path::new("/home/me");
        let local = || Some(OsString::from(r"D:\Local"));
        assert_eq!(Os::Windows.data_base(local(), home), Path::new(r"D:\Local"));
        assert_eq!(
            Os::Windows.data_base(None, home),
            home.join("AppData").join("Local")
        );
        assert_eq!(
            Os::Mac.data_base(local(), home),
            home.join("Library").join("Application Support")
        );
        assert_eq!(
            Os::Linux.data_base(local(), home),
            home.join(".local").join("share")
        );
    }

    #[test]
    fn only_windows_programs_have_an_exe_suffix() {
        for os in EVERY {
            for program in [os.packaged_backend(), os.venv_python()] {
                assert_eq!(
                    program.extension().is_some_and(|e| e == "exe"),
                    os == Os::Windows
                );
            }
        }
    }

    #[test]
    fn a_translocated_or_read_only_mac_app_has_to_be_moved() {
        let translocated =
            Path::new("/private/var/a/T/AppTranslocation/1F2E/d/A.app/Contents/MacOS/a");
        let installed = Path::new("/Applications/A.app/Contents/MacOS/a");
        let on_the_image = Path::new("/Volumes/A/A.app/Contents/MacOS/a");
        assert!(Os::Mac.must_move_to_applications(translocated, false));
        assert!(Os::Mac.must_move_to_applications(on_the_image, true));
        assert!(!Os::Mac.must_move_to_applications(installed, false));
        assert!(!Os::Windows.must_move_to_applications(translocated, true));
        assert!(!Os::Linux.must_move_to_applications(translocated, true));
    }

    #[test]
    fn a_folder_that_can_be_written_is_not_a_read_only_volume() {
        assert!(!on_read_only_volume(&std::env::temp_dir()));
        assert!(!on_read_only_volume(Path::new("/no/such/folder")));
    }

    #[test]
    fn a_person_is_sent_only_to_files_and_settings_their_system_has() {
        assert!(Os::Mac.install_by_hand().contains(".dmg"));
        assert!(Os::Linux.install_by_hand().contains("AppImage"));
        assert!(Os::Windows.install_by_hand().contains("安裝檔"));
        assert_ne!(
            Os::Mac.allow_in_settings(Feature::Microphone),
            Os::Mac.allow_in_settings(Feature::SystemSound)
        );
        assert!(!Os::Linux
            .allow_in_settings(Feature::Microphone)
            .contains("系統設定 >"));
    }
}
