$notes

## 在 Windows 上安裝

1. 下載下方的 `$windows`。
2. 打開它。程式只裝在你自己的 Windows 帳號下，不需要系統管理員權限。
3. 第一次啟動時，App 會檢查你的電腦，列出適合它的模型。你同意之後才會下載。

安裝檔沒有買程式碼簽章，所以 Windows 可能會跳出警告：

- **Microsoft Edge** 可能說這個檔案「不常下載」。打開下載清單，在檔案上按「**...**」，按「**保留**」，再按「**顯示更多**」和「**仍要保留**」。
- **SmartScreen** 可能顯示「Windows 已保護您的電腦」。按「**其他資訊**」，再按「**仍要執行**」。

解除安裝時，會議錄音和逐字稿預設會保留。勾選刪除資料的選項才會一起刪掉。

## 在 Mac 上安裝（Apple 晶片，macOS 14 以上）

1. 下載下方的 `$macos`，打開後把 **Meeting Minutes AI** 拖到「**應用程式**」。
2. 打開 App。macOS 會說無法驗證它，因為它沒有經過 Apple 公證。
   - macOS 15 以上：按「**完成**」，到「**系統設定**」的「**隱私權與安全性**」，按「**強制打開**」。
   - macOS 14：在 Finder 對 App 按右鍵，選「**打開**」，再按視窗裡的「**打開**」。
3. 這只需要做一次。之後的步驟和 Windows 一樣。

## 在 Linux 上安裝（64 位元 x86，Ubuntu 22.04、Debian 12 以後）

- **Ubuntu、Debian 和以它們為基礎的發行版：** 下載 `$deb`，在它的資料夾執行 `sudo apt install ./$deb`。
- **其他發行版：** 下載 `$appimage`，用 `chmod +x` 讓它可以執行，再打開它。它需要一般的桌面環境、FUSE 2 和中文字型。

有顯示卡的電腦請先安裝它的 Vulkan 驅動程式。沒有的話，App 會用 CPU 執行。

## 更新

有新版時 App 會提示你。更新檔會先核對簽章才安裝，會議和模型都會保留。如果更新失敗，請用上面的步驟手動安裝新版。

## 核對檔案與原始碼

- `$sums` 有每個檔案的 SHA-256。Windows 用 `Get-FileHash`，Mac 用 `shasum -a 256`，Linux 用 `sha256sum` 計算後比對。
- App 的原始碼就是這個版本標籤的內容，授權是 AGPL-3.0-or-later。`$sources` 是 App 內 LGPL 與 GPL 部分的原始碼。所有第三方授權列在 App 資料夾的 `THIRD-PARTY-NOTICES.md`。
- 其他檔案（`latest.json`、`.sig`、`.app.tar.gz`）給 App 自動更新用，不用下載。
