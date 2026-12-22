# 在 Mac 上檢查錄音（約五分鐘）

需要一台 Apple 晶片的 Mac、macOS 14.2 以上、Rust 和 Xcode 命令列工具（`xcode-select --install`）。第一次編譯的時間不算在五分鐘內。

請先結束真正的會議。錄音檔只會存在這台 Mac 的暫存資料夾。

## 準備

1. 開啟終端機，進入 `app/src-tauri/crates/capture`。
2. 執行 `sh examples/mac-check.sh`。它會列出權限、麥克風和 App，不會錄音。

- [ ] 兩種權限都顯示「還沒問過」。
- [ ] 麥克風清單和「系統設定 → 聲音 → 輸入」相同。

## 錄整台電腦

1. 用瀏覽器播放一段有人說話的影片。
2. 執行 `sh examples/mac-check.sh 整台電腦`。
3. 系統會問兩次，都選「允許」。
4. 錄音的 20 秒內說幾句話，中間暫停影片 5 秒。

- [ ] 出現的兩個詢問，分別關於麥克風和其他 App 的聲音。沒有要求「螢幕錄製」。
- [ ] 影片播放時「對方」的格子會動，暫停時不動。
- [ ] 說話時「麥克風」的格子會動。
- [ ] 結束後打開的資料夾裡，`對方.wav` 只有影片的聲音，速度和音高正常。
- [ ] `麥克風.wav` 有你的聲音。

## 只錄一個 App

1. 影片繼續播放。打開 Discord 或 Teams，播放一次它的測試音效。
2. 執行 `sh examples/mac-check.sh Discord`。換成 Teams 時改用 `Teams`。
3. 錄音時再播放幾次測試音效。

- [ ] 這次沒有詢問權限。
- [ ] `對方.wav` 有 App 的音效，沒有影片的聲音。

## 錄音中換裝置

1. 執行 `sh examples/mac-check.sh 整台電腦`，影片繼續播放。
2. 錄音時接上耳機，或在「系統設定 → 聲音」換掉輸出和輸入。

- [ ] 畫面出現「麥克風接上」，後面是新裝置的名稱。
- [ ] 換過之後兩邊的格子都還會動。

## 拒絕權限

1. 執行 `tccutil reset All local.meeting-minutes-ai.mac-check`。
2. 再執行 `sh examples/mac-check.sh 整台電腦`，兩個詢問都選「不允許」。

- [ ] 出現「無法開始錄音」和 `capture_permission_refused`，沒有開始錄音。

## 回報

請附上終端機的文字、macOS 版本、耳機型號，以及沒有打勾的項目。不要附上錄音檔。

測試完可以執行 `tccutil reset All local.meeting-minutes-ai.mac-check`，清除這個檢查程式的權限。
