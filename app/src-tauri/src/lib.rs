mod closing;
mod failure;
mod family;
mod files;
mod instance;
mod menu;
mod platform;
mod recorder;
mod sidecar;
mod updater;
#[cfg(windows)]
mod webview_log;

use failure::Failure;
use platform::Os;
use recorder::Recorder;
use sidecar::{Backend, BackendState};
use tauri::{Manager, RunEvent, WindowEvent};

/// Where the backend listens and the token it wants. Waits while the backend starts, and fails with the
/// reason when it cannot. After a restart the window gets the new address as `backend-ready`.
#[tauri::command]
async fn backend_info(backend: tauri::State<'_, BackendState>) -> Result<Backend, Failure> {
    backend.ready().await
}

pub fn run() {
    let mut context = tauri::generate_context!();
    instance::separate(context.config_mut(), platform::own_data_folder());
    let app = tauri::Builder::default()
        // First, so a second launch ends before anything else is set up.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            instance::show_window(app)
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(closing::Asked::default())
        .manage(updater::Found::default())
        .manage(Recorder::new(recorder::engine()))
        .invoke_handler(tauri::generate_handler![
            backend_info,
            closing::stop_and_close,
            files::pick_audio_file,
            files::save_file_as,
            recorder::list_capture_sources,
            recorder::start_capture,
            recorder::stop_capture,
            updater::update_check,
            updater::update_install,
        ])
        .setup(|app| {
            let resources = app.path().resource_dir()?;
            app.manage(BackendState::new(move || sidecar::command(&resources)));
            sidecar::start(app.handle());
            if Os::CURRENT.quits_from_a_menu() {
                app.set_menu(menu::build(app.handle())?)?;
            }
            #[cfg(windows)]
            if let Some(window) = app.get_webview_window("main") {
                webview_log::watch(&window, platform::user_data());
            }
            Ok(())
        })
        .on_menu_event(|app, event| {
            if event.id() == menu::QUIT {
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.close();
                }
            }
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                if let Some(window) = window.get_webview_window(window.label()) {
                    closing::requested(&window, api);
                }
            }
        })
        .build(context)
        .expect("failed to build the app");
    app.run(|app, event| {
        if let RunEvent::Exit = event {
            if let Err(failure) = app.state::<Recorder>().stop() {
                eprintln!("the recording did not end cleanly: {}", failure.message);
            }
            app.state::<BackendState>().stop();
        }
    });
}
