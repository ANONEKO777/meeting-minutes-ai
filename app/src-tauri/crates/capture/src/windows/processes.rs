//! Which running process stands for a whole app.

use std::{collections::HashMap, path::Path};

use windows::{
    Win32::{
        Foundation::{CloseHandle, FILETIME, HANDLE},
        Storage::FileSystem::{GetFileVersionInfoSizeW, GetFileVersionInfoW, VerQueryValueW},
        System::{
            Diagnostics::ToolHelp::{
                CreateToolhelp32Snapshot, PROCESSENTRY32W, Process32FirstW, Process32NextW,
                TH32CS_SNAPPROCESS,
            },
            Threading::{
                GetProcessTimes, OpenProcess, PROCESS_ACCESS_RIGHTS, PROCESS_NAME_WIN32,
                PROCESS_QUERY_LIMITED_INFORMATION, QueryFullProcessImageNameW,
            },
        },
    },
    core::{HSTRING, PWSTR, w},
};

use super::until_zero;
use crate::CaptureError;

/// An app that shows web pages plays its sound from here. The app itself is the parent.
const WEB_VIEW: &str = "msedgewebview2.exe";
/// These start other people's programs and stand for none of them.
const LAUNCHERS: [&str; 3] = ["explorer.exe", "svchost.exe", "services.exe"];

struct Process {
    parent: u32,
    /// The file name in lower case.
    program: String,
    /// `None` when Windows does not let us ask.
    started: Option<u64>,
}

pub(super) struct Processes(HashMap<u32, Process>);

impl Processes {
    pub fn now() -> Result<Self, CaptureError> {
        let mut processes = HashMap::new();
        unsafe {
            let snapshot = Handle(CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)?);
            let mut entry = PROCESSENTRY32W {
                dwSize: size_of::<PROCESSENTRY32W>() as u32,
                ..Default::default()
            };
            let mut found = Process32FirstW(snapshot.0, &mut entry);
            while found.is_ok() {
                processes.insert(
                    entry.th32ProcessID,
                    Process {
                        parent: entry.th32ParentProcessID,
                        program: until_zero(&entry.szExeFile).to_lowercase(),
                        started: started(entry.th32ProcessID),
                    },
                );
                found = Process32NextW(snapshot.0, &mut entry);
            }
        }
        Ok(Self(processes))
    }

    pub fn program(&self, pid: u32) -> Option<&str> {
        self.0.get(&pid).map(|process| process.program.as_str())
    }

    /// The topmost process of the app that `pid` belongs to. Chat apps and browsers play from a
    /// helper process with the same program name, started by the process that owns them all.
    pub fn root(&self, pid: u32) -> u32 {
        let mut root = pid;
        while let Some(process) = self.0.get(&root) {
            let Some(parent) = self.0.get(&process.parent) else {
                break;
            };
            // Windows gives the number of an ended parent to a new process.
            let reused = matches!((parent.started, process.started), (Some(p), Some(c)) if p > c);
            let same_app = parent.program == process.program || process.program == WEB_VIEW;
            if reused || !same_app || LAUNCHERS.contains(&parent.program.as_str()) {
                break;
            }
            root = process.parent;
        }
        root
    }

    /// The name people know the program by, or its file name.
    pub fn name(&self, pid: u32) -> String {
        path(pid)
            .and_then(|path| {
                description(&path).or_else(|| {
                    Path::new(&path)
                        .file_stem()
                        .map(|stem| stem.to_string_lossy().into_owned())
                })
            })
            .or_else(|| self.program(pid).map(str::to_owned))
            .unwrap_or_else(|| pid.to_string())
    }
}

pub(super) struct Handle(pub HANDLE);

impl Handle {
    pub fn process(pid: u32, access: PROCESS_ACCESS_RIGHTS) -> windows::core::Result<Self> {
        unsafe { OpenProcess(access, false, pid) }.map(Self)
    }
}

impl Drop for Handle {
    fn drop(&mut self) {
        let _ = unsafe { CloseHandle(self.0) };
    }
}

fn started(pid: u32) -> Option<u64> {
    let process = Handle::process(pid, PROCESS_QUERY_LIMITED_INFORMATION).ok()?;
    let mut created = FILETIME::default();
    let mut unused = [FILETIME::default(); 3];
    let [exited, kernel, user] = &mut unused;
    unsafe { GetProcessTimes(process.0, &mut created, exited, kernel, user) }.ok()?;
    Some(u64::from(created.dwHighDateTime) << 32 | u64::from(created.dwLowDateTime))
}

fn path(pid: u32) -> Option<String> {
    let process = Handle::process(pid, PROCESS_QUERY_LIMITED_INFORMATION).ok()?;
    let mut text = [0u16; 1024];
    let mut length = text.len() as u32;
    unsafe {
        QueryFullProcessImageNameW(
            process.0,
            PROCESS_NAME_WIN32,
            PWSTR(text.as_mut_ptr()),
            &mut length,
        )
    }
    .ok()?;
    Some(until_zero(&text))
}

fn description(path: &str) -> Option<String> {
    let path = HSTRING::from(path);
    let query = |info: &[u8], key: &HSTRING| -> Option<(*const u16, usize)> {
        let (mut value, mut length) = (std::ptr::null_mut(), 0);
        unsafe { VerQueryValueW(info.as_ptr().cast(), key, &mut value, &mut length) }
            .as_bool()
            .then_some((value.cast_const().cast(), length as usize))
    };
    unsafe {
        let mut info = vec![0u8; GetFileVersionInfoSizeW(&path, None) as usize];
        if info.is_empty() {
            return None;
        }
        GetFileVersionInfoW(&path, None, info.len() as u32, info.as_mut_ptr().cast()).ok()?;
        let (language, bytes) = query(&info, &w!(r"\VarFileInfo\Translation").to_hstring())?;
        if bytes < 4 {
            return None;
        }
        let key = format!(
            r"\StringFileInfo\{:04x}{:04x}\FileDescription",
            language.read_unaligned(),
            language.add(1).read_unaligned()
        );
        let (text, length) = query(&info, &HSTRING::from(key))?;
        let text = until_zero(std::slice::from_raw_parts(text, length));
        Some(text.trim().to_owned()).filter(|text| !text.is_empty())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn processes(rows: &[(u32, u32, &str, u64)]) -> Processes {
        Processes(
            rows.iter()
                .map(|&(pid, parent, program, started)| {
                    let process = Process {
                        parent,
                        program: program.into(),
                        started: Some(started),
                    };
                    (pid, process)
                })
                .collect(),
        )
    }

    #[test]
    fn a_helper_that_plays_stands_for_its_whole_app() {
        let running = processes(&[
            (1, 0, "explorer.exe", 1),
            (10, 1, "discord.exe", 5),
            (11, 10, "discord.exe", 6),
            (20, 1, "chrome.exe", 5),
            (21, 20, "chrome.exe", 6),
            (30, 1, "ms-teams.exe", 5),
            (31, 30, "msedgewebview2.exe", 6),
            (32, 31, "msedgewebview2.exe", 7),
            (40, 1, "player.exe", 5),
        ]);
        for (playing, app) in [(11, 10), (21, 20), (32, 30), (30, 30), (40, 40)] {
            assert_eq!(running.root(playing), app);
        }
    }

    #[test]
    fn an_app_never_grows_into_an_unrelated_process() {
        let running = processes(&[
            (1, 0, "explorer.exe", 1),
            (10, 99, "discord.exe", 5),
            (20, 21, "chrome.exe", 5),
            (21, 1, "chrome.exe", 8),
            (30, 1, "msedgewebview2.exe", 5),
            (40, 41, "game.exe", 6),
            (41, 1, "launcher.exe", 5),
        ]);
        for alone in [10, 20, 30, 40] {
            assert_eq!(running.root(alone), alone);
        }
    }
}
