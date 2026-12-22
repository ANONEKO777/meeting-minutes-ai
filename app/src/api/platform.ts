export type Os = "windows" | "macos" | "linux";

export const osOf = (userAgent: string): Os => (/Mac OS X|Macintosh/.test(userAgent) ? "macos" : /Windows/.test(userAgent) ? "windows" : "linux");

export const OS: Os = osOf(typeof navigator === "undefined" ? "" : navigator.userAgent);

/** The key that goes with letters in shortcuts, as it is printed on the keyboard. */
export const COMMAND_KEY: Readonly<Record<Os, string>> = { windows: "Ctrl+", macos: "⌘", linux: "Ctrl+" };

export const hasCommandKey = (e: { readonly ctrlKey: boolean; readonly metaKey: boolean }, os: Os = OS): boolean => (os === "macos" ? e.metaKey : e.ctrlKey);

/** Where the person turns the permission on again after it was refused. */
export const PERMISSION_STEPS: Readonly<Record<Os, { readonly microphone: string; readonly system: string }>> = {
  windows: {
    microphone: "開啟 Windows「設定」→「隱私權與安全性」→「麥克風」，打開「麥克風存取權」和「讓傳統型應用程式存取您的麥克風」。",
    system: "請檢查公司的安全性原則，或改用另一個聲音來源。",
  },
  macos: {
    microphone: "開啟「系統設定」→「隱私權與安全性」→「麥克風」，打開「會議紀錄」的開關，然後重新開啟這個 App。",
    system: "開啟「系統設定」→「隱私權與安全性」→「螢幕與系統錄音」，打開「會議紀錄」的開關，然後重新開啟這個 App。",
  },
  linux: {
    microphone: "請在桌面環境的隱私權設定裡允許使用麥克風，並確認 PipeWire 或 PulseAudio 正在執行。",
    system: "請確認 PipeWire 或 PulseAudio 正在執行，並允許這個 App 錄製系統聲音。",
  },
};
