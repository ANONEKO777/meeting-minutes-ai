# Linux 錄音檢查清單

目的：用真的 Linux 桌面、喇叭和麥克風確認錄音正常。自動測試只用過容器裡的虛擬音效裝置，沒有用過真的音效卡。

需要 Ubuntu 22.04 以上（x86_64）、一副耳機或喇叭、一支麥克風，以及兩個會播放聲音的程式，例如 Firefox 和 Rhythmbox。做完約五分鐘。請不要在真的會議進行中測試，錄下的聲音也不要放進 git。

## 準備

1. 安裝 Rust（<https://rustup.rs>），再安裝編譯工具與播放工具：

   ```sh
   sudo apt install build-essential pulseaudio-utils
   ```

2. 在 `app/src-tauri/crates/capture` 資料夾編譯：

   ```sh
   cargo build --release --example linux_check
   alias check="$PWD/target/release/examples/linux_check"
   alias listen='paplay --raw --rate=16000 --channels=1 --format=s16le'
   ```

3. 記下系統資訊，回報時要附上：

   ```sh
   lsb_release -d; uname -r; pactl info | grep '伺服器名稱\|Server Name'
   ```

## 檢查

每一項都要用新的資料夾，因為程式不會覆寫已有的錄音。

1. **列出來源。** 用 Firefox 播放一段影片，再執行 `check`。
   - [ ] 麥克風清單有你的麥克風，沒有任何「Monitor」或「監視」項目。
   - [ ] App 清單只有一個 Firefox，狀態是「播放中」。

2. **只錄一個 App。** 讓 Firefox 和 Rhythmbox 同時播放，執行下列指令，並對麥克風說話：

   ```sh
   check record ~/check-1 10 default app:firefox
   listen ~/check-1/system.pcm
   listen ~/check-1/mic.pcm
   ```

   `app:` 後面的代號以 `check` 列出的為準。
   - [ ] `system.pcm` 只有 Firefox 的聲音，沒有另一個程式的聲音。
   - [ ] `mic.pcm` 有你的聲音，音量正常，沒有斷斷續續。

3. **錄整台電腦。** 執行 `check record ~/check-2 10 none output:default`，再聽 `system.pcm`。
   - [ ] 兩個程式的聲音都有。

4. **靜音。** 把系統音量設成靜音，重做第 3 項，資料夾改用 `~/check-3`。
   - [ ] 記下 `system.pcm` 有沒有聲音。兩種結果都可能發生，請回報是哪一種。

5. **兩軌對齊。** 用喇叭播放節奏清楚的聲音，讓麥克風收得到，再執行：

   ```sh
   check record ~/check-4 10 default output:default
   ```

   - [ ] 用 Audacity 匯入兩個檔案（檔案 → 匯入 → 原始資料，16 位元、單聲道、16000 Hz），量同一拍在兩軌的時間差，並記下毫秒數。預期小於 100 毫秒。藍牙耳機可能更大，請註明。

6. **拔掉裝置。** 執行 `check record ~/check-5 30 default output:default`，錄音時拔掉 USB 耳機或關掉藍牙耳機，過五秒再接回去。
   - [ ] 拔掉後畫面出現「中斷」，或直接出現「接上」和另一個裝置的名稱。接回去後再出現一次「接上」。
   - [ ] 錄音跑滿 30 秒，接回去之後兩軌都有聲音。

7. **重新啟動音效伺服器。** 再錄 30 秒（`~/check-6`），錄音時在另一個終端機執行下面其中一行：

   ```sh
   systemctl --user restart pipewire pipewire-pulse wireplumber   # PipeWire
   systemctl --user restart pulseaudio                            # PulseAudio
   ```

   - [ ] 執行後畫面出現「中斷」，幾秒內再出現「接上」。

8. **關掉再打開 App。** 錄 30 秒 Firefox（`~/check-7`），錄音時關掉 Firefox，過五秒再打開並播放。
   - [ ] 重新打開後的聲音有錄到。

最後一行的「遺失」在第 2、3、5 項應該是 0 毫秒。

## 回報

請附上系統資訊、沒有通過的項目，以及該項在終端機的完整輸出。測完請刪除錄音：`rm -r ~/check-*`。
