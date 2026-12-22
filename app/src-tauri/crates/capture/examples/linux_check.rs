//! Lists the sources of this computer, or records them for a while and shows what happens.
//! `tests/linux/CHECKLIST.md` says how to check a Linux computer with it.
//!
//! ```text
//! linux_check                                          list the sources
//! linux_check record FOLDER SECONDS MIC SYSTEM         MIC: an id, or "none"
//!                                                      SYSTEM: output:ID, app:ID or none
//! ```

use std::{
    error::Error,
    fs, thread,
    time::{Duration, Instant},
};

use capture::{CaptureError, Config, Event, SystemSource, Track};

fn main() {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let result = match arguments[..] {
        [] => list().map_err(Into::into),
        ["record", folder, seconds, mic, system] => record(folder, seconds, mic, system),
        _ => Err("用法：linux_check，或 linux_check record 資料夾 秒數 麥克風 系統聲音".into()),
    };
    if let Err(error) = result {
        eprintln!("{error}");
        std::process::exit(1);
    }
}

fn list() -> Result<(), CaptureError> {
    let sources = capture::list_sources()?;
    println!("麥克風");
    for device in sources.microphones {
        println!("  {}    {}", device.id, device.name);
    }
    println!("輸出裝置");
    for device in sources.outputs {
        println!("  output:{}    {}", device.id, device.name);
    }
    println!("正在使用聲音的 App");
    for app in sources.apps {
        let state = if app.playing { "播放中" } else { "暫停" };
        println!("  app:{}    {}（{state}）", app.id, app.name);
    }
    Ok(())
}

fn record(folder: &str, seconds: &str, mic: &str, system: &str) -> Result<(), Box<dyn Error>> {
    let length = Duration::from_secs_f64(seconds.parse()?);
    let system = match system.split_once(':') {
        Some(("output", id)) => Some(SystemSource::Output { id: id.into() }),
        Some(("app", id)) => Some(SystemSource::App { id: id.into() }),
        _ if system == "none" => None,
        _ => return Err("系統聲音要寫成 output:代號、app:代號 或 none".into()),
    };
    fs::create_dir_all(folder)?;
    let session = capture::start(Config {
        folder: folder.into(),
        microphone: (mic != "none").then(|| mic.into()),
        system,
    })?;
    let started = Instant::now();
    println!("開始錄音");
    let mut shown = 0;
    while started.elapsed() < length {
        thread::sleep(Duration::from_millis(100));
        let elapsed = started.elapsed().as_secs_f64();
        for event in session.events() {
            println!("{elapsed:7.2} 秒  {}", describe(&event));
        }
        if elapsed as u64 > shown {
            shown = elapsed as u64;
            let levels = session.levels();
            println!(
                "{elapsed:7.2} 秒  麥克風 {:<20}  系統 {:<20}",
                bar(levels.mic),
                bar(levels.system)
            );
        }
    }
    let summary = session.stop();
    println!(
        "結束，長度 {} 毫秒，遺失 {} 毫秒",
        summary.duration_ms, summary.dropped_ms
    );
    summary
        .failure
        .map_or(Ok(()), |failure| Err(failure.into()))
}

fn describe(event: &Event) -> String {
    let name = |track: &Track| match track {
        Track::Mic => "麥克風",
        Track::System => "系統聲音",
    };
    match event {
        Event::Lost { track } => format!("{}中斷", name(track)),
        Event::Connected { track, name: to } => format!("{}接上：{to}", name(track)),
        Event::Interrupted { ms } => format!("電腦停頓 {ms} 毫秒"),
        Event::Stopped => "錄音自行停止".into(),
    }
}

/// Speech is quiet on a linear scale, so the bar shows decibels from -60 to 0.
fn bar(level: f32) -> String {
    let decibels = 20.0 * level.max(1e-6).log10();
    "#".repeat(((decibels / 60.0 + 1.0).max(0.0) * 20.0) as usize)
}
