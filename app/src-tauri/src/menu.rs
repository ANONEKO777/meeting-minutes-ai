//! The menu bar of the Mac app. The system's own quit item ends the app without asking the window, so
//! this one asks it. The edit items are there because macOS sends copy and paste through them.

use tauri::menu::{Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::{AppHandle, Runtime};

pub const QUIT: &str = "quit";

pub fn build<R: Runtime>(app: &AppHandle<R>) -> tauri::Result<Menu<R>> {
    let line = PredefinedMenuItem::separator(app)?;
    let name = &app.package_info().name;
    Menu::with_items(
        app,
        &[
            &Submenu::with_items(
                app,
                name,
                true,
                &[
                    &PredefinedMenuItem::hide(app, Some("隱藏"))?,
                    &PredefinedMenuItem::hide_others(app, Some("隱藏其他"))?,
                    &line,
                    &MenuItem::with_id(app, QUIT, "結束", true, Some("Cmd+Q"))?,
                ],
            )?,
            &Submenu::with_items(
                app,
                "編輯",
                true,
                &[
                    &PredefinedMenuItem::undo(app, Some("還原"))?,
                    &PredefinedMenuItem::redo(app, Some("重做"))?,
                    &line,
                    &PredefinedMenuItem::cut(app, Some("剪下"))?,
                    &PredefinedMenuItem::copy(app, Some("拷貝"))?,
                    &PredefinedMenuItem::paste(app, Some("貼上"))?,
                    &PredefinedMenuItem::select_all(app, Some("全選"))?,
                ],
            )?,
            &Submenu::with_items(
                app,
                "視窗",
                true,
                &[
                    &PredefinedMenuItem::minimize(app, Some("縮到最小"))?,
                    &PredefinedMenuItem::fullscreen(app, Some("進入全螢幕"))?,
                    &PredefinedMenuItem::close_window(app, Some("關閉視窗"))?,
                ],
            )?,
        ],
    )
}
