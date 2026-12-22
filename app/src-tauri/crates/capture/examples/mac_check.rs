//! Lets a person with a Mac try the recording. `mac-check.md` in this folder says how.

use std::{
    error::Error,
    fs,
    path::Path,
    thread::sleep,
    time::{Duration, Instant},
};

use capture::{Access, Config, Event, SystemSource, Track};

const SECONDS: u64 = 20;

fn main() -> Result<(), Box<dyn Error>> {
    // `open -W` in mac-check.sh complains about an app that ends before it looks.
    sleep(Duration::from_secs(1));
    let wanted = std::env::args().skip(1).collect::<Vec<_>>().join(" ");
    let sources = capture::list_sources()?;
    println!("麥克風權限：{}", access(sources.microphone_access));
    println!("電腦聲音權限：{}", access(sources.output_access));
    println!("麥克風：");
    for microphone in &sources.microphones {
        println!("  {}", microphone.name);
    }
    println!("可以單獨錄音的 App：");
    for app in &sources.apps {
        println!(
            "  {}{}",
            app.name,
            if app.playing { "（播放中）" } else { "" }
        );
    }
    let system = match wanted.as_str() {
        "" => return Ok(()),
        "整台電腦" => sources.outputs.first().map(|output| SystemSource::Output {
            id: output.id.clone(),
        }),
        name => sources
            .apps
            .iter()
            .find(|app| app.name.to_lowercase().contains(&name.to_lowercase()))
            .map(|app| SystemSource::App { id: app.id.clone() }),
    }
    .ok_or("找不到這個來源。請讓 App 先播放聲音，再試一次。")?;

    let folder = std::env::temp_dir().join(format!("mac-check-{}", std::process::id()));
    fs::create_dir_all(&folder)?;
    println!("\n如果系統詢問權限，請選擇允許。");
    let session = match capture::start(Config {
        folder: folder.clone(),
        microphone: sources
            .microphones
            .first()
            .map(|microphone| microphone.id.clone()),
        system: Some(system),
    }) {
        Ok(session) => session,
        Err(error) => {
            println!("無法開始錄音：{error}（{}）", error.code());
            return Ok(());
        }
    };
    println!("錄音 {SECONDS} 秒，請說幾句話。");
    let (mut mic, mut others) = (0.0f32, 0.0f32);
    let start = Instant::now();
    for second in 1..=SECONDS {
        let (mut mic_now, mut others_now) = (0.0f32, 0.0f32);
        while start.elapsed() < Duration::from_secs(second) {
            sleep(Duration::from_millis(100));
            let levels = session.levels();
            mic_now = mic_now.max(levels.mic);
            others_now = others_now.max(levels.system);
            session.events().iter().for_each(tell);
        }
        println!(
            "{second:3} 秒  麥克風 {}  對方 {}",
            bar(mic_now),
            bar(others_now)
        );
        mic = mic.max(mic_now);
        others = others.max(others_now);
    }
    let summary = session.stop();
    println!(
        "\n錄了 {:.1} 秒，遺失 {} 毫秒。",
        summary.duration_ms as f64 / 1000.0,
        summary.dropped_ms
    );
    if let Some(failure) = summary.failure {
        println!("錄音提早結束：{failure}");
    }
    println!("麥克風{}，對方{}。", heard(mic), heard(others));
    for (track, name) in [("mic", "麥克風.wav"), ("system", "對方.wav")] {
        write_wav(
            &folder.join(track).with_extension("pcm"),
            &folder.join(name),
        )?;
    }
    println!("錄音檔：{}", folder.display());
    Ok(())
}

fn access(access: Access) -> &'static str {
    match access {
        Access::Granted => "已允許",
        Access::PermissionNeeded => "還沒問過",
        Access::PermissionRefused => "已拒絕",
        Access::Unsupported => "這個 macOS 版本不支援，請更新到 14.2 以上",
    }
}

fn tell(event: &Event) {
    let track = |track: &Track| match track {
        Track::Mic => "麥克風",
        Track::System => "對方",
    };
    match event {
        Event::Lost { track: lost } => println!("      {}中斷了", track(lost)),
        Event::Connected { track: back, name } => println!("      {}接上：{name}", track(back)),
        Event::Interrupted { ms } => println!("      電腦睡眠了 {} 秒", ms / 1000),
        Event::Stopped => println!("      錄音停止了"),
    }
}

/// Ten steps of 6 dB.
fn bar(level: f32) -> String {
    let steps = (10.0 + 20.0 * level.max(1e-6).log10() / 6.0).clamp(0.0, 10.0) as usize;
    format!("{}{}", "■".repeat(steps), "□".repeat(10 - steps))
}

fn heard(peak: f32) -> &'static str {
    if peak > 0.001 {
        "有聲音"
    } else {
        "沒有聲音"
    }
}

fn write_wav(pcm: &Path, wav: &Path) -> std::io::Result<()> {
    let samples = fs::read(pcm)?;
    let mut bytes = Vec::with_capacity(44 + samples.len());
    bytes.extend(b"RIFF");
    bytes.extend((36 + samples.len() as u32).to_le_bytes());
    bytes.extend(b"WAVEfmt ");
    bytes.extend(16u32.to_le_bytes());
    bytes.extend(1u16.to_le_bytes());
    bytes.extend(1u16.to_le_bytes());
    bytes.extend(capture::SAMPLE_RATE.to_le_bytes());
    bytes.extend((capture::SAMPLE_RATE * 2).to_le_bytes());
    bytes.extend(2u16.to_le_bytes());
    bytes.extend(16u16.to_le_bytes());
    bytes.extend(b"data");
    bytes.extend((samples.len() as u32).to_le_bytes());
    bytes.extend(samples);
    fs::write(wav, bytes)
}
