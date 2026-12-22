//! The native file dialogs and the data folder. They run here, not in the page, so a page script
//! cannot forge a choice.

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use tauri::{AppHandle, WebviewWindow};
use tauri_plugin_dialog::DialogExt;

use crate::failure::Failure;
use crate::platform::{self, Os};
use crate::recorder::blocking;

const MEDIA: [&str; 12] = [
    "mp3", "m4a", "wav", "aac", "flac", "ogg", "opus", "wma", "mp4", "mkv", "mov", "webm",
];

fn unreadable(error: impl std::fmt::Display) -> Failure {
    Failure::new("file.bad_choice", format!("無法使用選取的檔案：{error}"))
}

/// The path of the file the person chose, or null when they cancelled.
#[tauri::command]
pub async fn pick_audio_file(
    app: AppHandle,
    window: WebviewWindow,
) -> Result<Option<PathBuf>, Failure> {
    app.dialog()
        .file()
        .set_parent(&window)
        .set_title("選擇會議的錄音或錄影")
        .add_filter("錄音或錄影", &MEDIA)
        .blocking_pick_file()
        .map(|file| file.into_path().map_err(unreadable))
        .transpose()
}

/// Writes `bytes` where the person chose and returns that path, or null when they cancelled.
#[tauri::command(rename_all = "snake_case")]
pub async fn save_file_as(
    app: AppHandle,
    window: WebviewWindow,
    suggested_name: String,
    bytes: Vec<u8>,
) -> Result<Option<PathBuf>, Failure> {
    let name = plain_name(&suggested_name)?;
    let chosen = match test_folder() {
        Some(folder) => Some(folder.join(name)),
        None => {
            let extension = Path::new(name)
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("txt");
            app.dialog()
                .file()
                .set_parent(&window)
                .set_title("儲存檔案")
                .set_file_name(name)
                .add_filter(extension.to_uppercase(), &[extension])
                .blocking_save_file()
                .map(|file| file.into_path().map_err(unreadable))
                .transpose()?
        }
    };
    let Some(path) = chosen else { return Ok(None) };
    write_whole(&path, &bytes).map_err(|error| {
        Failure::new(
            "file.not_written",
            format!("無法寫入 {}：{error}", path.display()),
        )
    })?;
    Ok(Some(path))
}

/// Shows the app's data folder in the system's file manager.
#[tauri::command]
pub async fn open_data_folder() -> Result<(), Failure> {
    blocking(|| show_folder(Os::CURRENT.folder_opener(), &platform::user_data())).await
}

fn show_folder(opener: &str, folder: &Path) -> Result<(), Failure> {
    let failed = |error: std::io::Error| {
        Failure::new(
            "file.folder_not_opened",
            format!("無法打開資料夾 {}：{error}", folder.display()),
        )
    };
    // Explorer shows another folder instead of a missing one, or of a path with "/" in it.
    fs::create_dir_all(folder).map_err(failed)?;
    let folder: PathBuf = folder.components().collect();
    let mut opened = Command::new(opener).arg(folder).spawn().map_err(failed)?;
    // Explorer's exit code says nothing, and some file managers run until their window closes.
    std::thread::spawn(move || opened.wait());
    Ok(())
}

/// `MMA_EXPORT_DIR`, where a debug build saves without a dialog, since the test drivers cannot use one.
#[cfg(debug_assertions)]
fn test_folder() -> Option<PathBuf> {
    std::env::var_os("MMA_EXPORT_DIR").map(PathBuf::from)
}

#[cfg(not(debug_assertions))]
fn test_folder() -> Option<PathBuf> {
    None
}

/// The last part of `name`, so the page cannot suggest a folder.
fn plain_name(name: &str) -> Result<&str, Failure> {
    name.rsplit(['/', '\\'])
        .next()
        .filter(|name| !matches!(*name, "" | "." | ".."))
        .ok_or_else(|| Failure::new("file.bad_name", format!("「{name}」不是檔案名稱。")))
}

/// Writes beside `path` and renames over it, so a cut leaves the old file or the new one.
fn write_whole(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let beside = path.with_file_name(format!(".mma-{}.tmp", std::process::id()));
    let written = fs::File::create(&beside)
        .and_then(|mut file| {
            file.write_all(bytes)?;
            file.sync_all()
        })
        .and_then(|()| fs::rename(&beside, path));
    if written.is_err() {
        let _ = fs::remove_file(&beside);
    }
    written
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_suggested_name_has_no_folder_in_it() {
        assert_eq!(plain_name("週會.docx"), Ok("週會.docx"));
        assert_eq!(plain_name(r"..\..\a/b\週會.md"), Ok("週會.md"));
        for bad in ["", "a/", ".."] {
            assert_eq!(plain_name(bad).unwrap_err().code, "file.bad_name", "{bad}");
        }
    }

    #[test]
    fn a_system_without_a_file_manager_says_so_and_a_missing_folder_is_made() {
        let dir = std::env::temp_dir().join(format!("mma-show-{}", std::process::id()));

        let refused = show_folder("mma-no-such-program", &dir).unwrap_err();

        assert_eq!(refused.code, "file.folder_not_opened");
        assert!(refused.message.contains(&*dir.to_string_lossy()));
        fs::remove_dir(&dir).unwrap();
    }

    #[test]
    fn a_file_is_replaced_whole_and_a_failed_write_leaves_nothing_behind() {
        let dir = std::env::temp_dir().join(format!("mma-files-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("taken").join("inside")).unwrap();
        let file = dir.join("out.md");
        fs::write(&file, "a longer old text").unwrap();

        write_whole(&file, b"new").unwrap();
        let refused = write_whole(&dir.join("taken"), b"x");

        let text = fs::read(&file).unwrap();
        let names = fs::read_dir(&dir).unwrap().count();
        fs::remove_dir_all(&dir).unwrap();
        assert_eq!(text, b"new");
        assert!(refused.is_err());
        assert_eq!(names, 2, "a temporary file stayed behind");
    }
}
