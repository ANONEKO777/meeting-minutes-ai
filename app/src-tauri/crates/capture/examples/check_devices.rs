//! 檢查麥克風與輸出裝置能不能錄音。自動測試不會碰這兩種裝置，要由人來跑。
//!
//! ```sh
//! cargo run --example check_devices                      # 只列出來源，不錄音
//! cargo run --example check_devices -- mic               # 錄預設麥克風 10 秒
//! cargo run --example check_devices -- mic+output        # 再加上電腦播放的所有聲音
//! cargo run --example check_devices -- mic+output 60     # 錄 60 秒，期間可以拔插耳機
//! ```

use std::{fs, path::Path, thread::sleep, time::Duration};

use capture::{Config, DEFAULT_DEVICE, SystemSource};

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let with_output = match arguments.first().map(String::as_str) {
        None => return list(),
        Some("mic") => false,
        Some("mic+output") => true,
        Some(other) => return Err(format!("不認得「{other}」，請用 mic 或 mic+output").into()),
    };
    let seconds: u64 = arguments.get(1).map_or(Ok(10), |text| text.parse())?;

    let folder = std::env::temp_dir().join(format!("capture-check-{}", std::process::id()));
    fs::create_dir(&folder)?;
    let session = capture::start(Config {
        folder: folder.clone(),
        microphone: Some(DEFAULT_DEVICE.into()),
        system: with_output.then(|| SystemSource::Output {
            id: DEFAULT_DEVICE.into(),
        }),
    })?;
    println!("錄音 {seconds} 秒，請說話。");
    for _ in 0..seconds * 5 {
        sleep(Duration::from_millis(200));
        for event in session.events() {
            println!("{event:?}");
        }
        let levels = session.levels();
        println!("麥克風 {}  電腦 {}", bar(levels.mic), bar(levels.system));
    }
    let summary = session.stop();
    println!("{summary:?}");
    for name in ["mic", "system"] {
        let wav = folder.join(format!("{name}.wav"));
        save_wav(&folder.join(format!("{name}.pcm")), &wav)?;
        println!("請播放確認：{}", wav.display());
    }
    println!("聽完請刪除資料夾：{}", folder.display());
    Ok(())
}

fn list() -> Result<(), Box<dyn std::error::Error>> {
    let sources = capture::list_sources()?;
    println!("麥克風（{:?}）", sources.microphone_access);
    for device in &sources.microphones {
        println!("  {}", device.name);
    }
    println!("輸出裝置（{:?}）", sources.output_access);
    for device in &sources.outputs {
        println!("  {}", device.name);
    }
    println!("App（{:?}）", sources.app_access);
    for app in &sources.apps {
        println!(
            "  {} {}",
            app.name,
            if app.playing { "正在播放" } else { "" }
        );
    }
    Ok(())
}

/// From -60 dB to 0 dB.
fn bar(level: f32) -> String {
    let length = ((20.0 * level.max(1e-6).log10() + 60.0) / 3.0).max(0.0) as usize;
    format!("{:<20}", "#".repeat(length))
}

fn save_wav(pcm: &Path, wav: &Path) -> std::io::Result<()> {
    let samples = fs::read(pcm)?;
    let length = samples.len() as u32;
    let rate = capture::SAMPLE_RATE;
    let mut file = Vec::with_capacity(samples.len() + 44);
    file.extend(b"RIFF");
    file.extend((36 + length).to_le_bytes());
    file.extend(b"WAVEfmt ");
    file.extend(16u32.to_le_bytes());
    file.extend([1, 0, 1, 0]);
    file.extend(rate.to_le_bytes());
    file.extend((rate * 2).to_le_bytes());
    file.extend([2, 0, 16, 0]);
    file.extend(b"data");
    file.extend(length.to_le_bytes());
    file.extend(samples);
    fs::write(wav, file)
}
