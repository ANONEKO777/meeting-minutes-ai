use std::{fmt, io};

/// Why listing, starting or recording failed. `Display` is the text for the person.
#[derive(Debug)]
pub enum CaptureError {
    /// This system or this version of it cannot do what was asked.
    Unsupported,
    /// The person has not been asked for permission yet, or has not answered.
    PermissionNeeded,
    PermissionRefused,
    NothingSelected,
    SourceMissing,
    /// Another program holds the device for itself alone.
    SourceBusy,
    /// The folder already holds a recording, which is never overwritten.
    AlreadyRecorded,
    Storage(io::Error),
    TimedOut,
    /// Anything else the audio system reported, in its own words.
    Device(String),
}

impl CaptureError {
    /// A stable name for programs.
    pub fn code(&self) -> &'static str {
        match self {
            Self::Unsupported => "capture_unsupported",
            Self::PermissionNeeded => "capture_permission_needed",
            Self::PermissionRefused => "capture_permission_refused",
            Self::NothingSelected => "capture_nothing_selected",
            Self::SourceMissing => "capture_source_missing",
            Self::SourceBusy => "capture_source_busy",
            Self::AlreadyRecorded => "capture_already_recorded",
            Self::Storage(error) if error.kind() == io::ErrorKind::StorageFull => {
                "capture_disk_full"
            }
            Self::Storage(_) => "capture_storage",
            Self::TimedOut => "capture_timed_out",
            Self::Device(_) => "capture_device",
        }
    }
}

impl fmt::Display for CaptureError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Unsupported => f.write_str("這台電腦的系統不支援這種錄音方式。"),
            Self::PermissionNeeded => f.write_str("還沒有錄音權限，請在系統詢問時選擇允許。"),
            Self::PermissionRefused => {
                f.write_str("系統不允許這個程式錄音，請到系統設定的隱私權頁面開啟。")
            }
            Self::NothingSelected => f.write_str("請至少選擇一個錄音來源。"),
            Self::SourceMissing => f.write_str("找不到選擇的錄音來源，請重新選擇。"),
            Self::SourceBusy => f.write_str("錄音裝置正被其他程式獨占使用。"),
            Self::AlreadyRecorded => f.write_str("這個資料夾已經有錄音，不會覆寫。"),
            Self::Storage(error) if error.kind() == io::ErrorKind::StorageFull => {
                f.write_str("磁碟空間不足，錄音已停止，先前的內容已保留。")
            }
            Self::Storage(error) => write!(f, "無法寫入錄音檔：{error}"),
            Self::TimedOut => f.write_str("錄音裝置沒有回應。"),
            Self::Device(detail) => write!(f, "錄音裝置發生錯誤：{detail}"),
        }
    }
}

impl std::error::Error for CaptureError {}
