//! One window per data folder. A second launch brings the first window forward and ends, so two
//! windows never start two backends on the same meetings.

use std::path::{Path, PathBuf};
use tauri::utils::config::{AppDirectoriesOverride, AppDirectoryOverrides};
use tauri::{AppHandle, Config, Manager, Runtime};

/// Gives a run on a data folder of its own (`MMA_USER_DATA`) an identifier and a webview profile of
/// its own, so it never hands over to the person's installed app nor shares its profile.
pub fn separate(config: &mut Config, own_folder: Option<PathBuf>) {
    let Some(folder) = own_folder else { return };
    let folder = full(&folder);
    let mut name = folder.to_string_lossy().into_owned();
    if cfg!(windows) {
        name = name.to_lowercase();
    }
    config.identifier = format!("{}.data-{:016x}", config.identifier, fnv1a(name.as_bytes()));
    config.app.app_directories_override =
        Some(AppDirectoriesOverride::Directories(AppDirectoryOverrides {
            local_data: Some(folder.join("webview")),
            ..Default::default()
        }));
}

/// Not `canonicalize`: the folder may not exist at the first launch and exist at the second.
fn full(folder: &Path) -> PathBuf {
    std::path::absolute(folder)
        .unwrap_or_else(|_| folder.to_path_buf())
        .components()
        .collect()
}

/// 64-bit FNV-1a. A window of an older build and one of a newer build must name a folder alike, and
/// the standard library's hasher may change between Rust releases.
fn fnv1a(bytes: &[u8]) -> u64 {
    bytes.iter().fold(0xcbf2_9ce4_8422_2325, |hash, byte| {
        (hash ^ u64::from(*byte)).wrapping_mul(0x0100_0000_01b3)
    })
}

/// Brings the window of this process forward, as a second launch asks.
pub fn show_window<R: Runtime>(app: &AppHandle<R>) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tauri::test::{mock_builder, mock_context, noop_assets};

    const BASE: &str = "app.example";

    /// The identifier and the webview profile of a run.
    fn of(folder: Option<&str>) -> (String, PathBuf) {
        let mut context = mock_context(noop_assets());
        context.config_mut().identifier = BASE.into();
        separate(context.config_mut(), folder.map(PathBuf::from));
        let app = mock_builder().build(context).unwrap();
        let identifier = app.config().identifier.clone();
        (identifier, app.path().app_local_data_dir().unwrap())
    }

    #[test]
    fn a_run_on_its_own_folder_shares_nothing_with_the_app_or_another_folder() {
        let (app, one, two) = (of(None), of(Some("/work/one")), of(Some("/work/two")));

        assert_eq!(app.0, BASE);
        assert!(app.0 != one.0 && one.0 != two.0);
        assert!(app.1 != one.1 && one.1 != two.1);
    }

    #[test]
    fn the_same_folder_written_another_way_is_the_same_window() {
        assert_eq!(of(Some("/work/one")).0, of(Some("/work/./one/")).0);
        if cfg!(windows) {
            assert_eq!(of(Some(r"C:\Work\One")).0, of(Some("c:/work/one")).0);
        }
    }
}
