/// What the resources of a bundle configuration name when the build carries its backend.
const SHIPPED_BACKEND: &str = "installer/build/backend";

fn main() {
    // `tauri build --config` hands its overlays to this script here.
    println!("cargo:rerun-if-env-changed=TAURI_CONFIG");
    println!("cargo:rustc-check-cfg=cfg(ships_backend)");
    if std::env::var("TAURI_CONFIG").is_ok_and(|config| config.contains(SHIPPED_BACKEND)) {
        println!("cargo:rustc-cfg=ships_backend");
    }
    tauri_build::build()
}
