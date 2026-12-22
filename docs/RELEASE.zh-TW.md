# 發布新版本：你要做的步驟

這份說明給專案擁有者本人。照順序做就好，不需要寫程式。

GitHub 會自動測試、打包三個系統的安裝檔，並在乾淨的電腦上試裝。有四件事只有你能做：保管簽章金鑰、推送版本標籤、核准簽章、按下發布。

App 靠「更新簽章」確認更新檔真的是你發布的。AI 助手不會產生、讀取或經手正式的私密金鑰和密碼。

## 只要做一次的準備

**第 1 到第 4 步全部做完之前，不要推送 `v` 開頭的標籤。** 少了任何一步，流程會在開頭停下來並說明原因。

這個專案要用自己的新金鑰，不要沿用字幕專案的那一把。

### 1. 產生金鑰

1. 打開 PowerShell，輸入下面三行，每行按一次 Enter：

   ```powershell
   cd D:\WebProject\meeting-minutes-ai\app
   npm ci
   npx tauri signer generate -w "$HOME\.tauri\meeting-minutes-ai.key"
   ```

2. 它會請你輸入密碼兩次。畫面不會顯示你打的字，這是正常的。
   - 用長一點的句子，至少 16 個字元。不可以留空。
   - 立刻把密碼存進你的密碼管理工具。
3. 資料夾 `C:\Users\<你的帳號>\.tauri` 裡會多兩個檔案：
   - `meeting-minutes-ai.key`：**私密金鑰**。絕對不能給別人。
   - `meeting-minutes-ai.key.pub`：**公開金鑰**。可以公開，第 3 步要用。

如果它說檔案已經存在，先停下來，不要加 `--force`。蓋掉一把用過的金鑰，已經安裝的 App 就再也收不到更新。

### 2. 備份金鑰和密碼

金鑰或密碼弄丟，就再也不能推送更新給已經安裝的人。他們只能自己手動重新安裝。

- **金鑰檔第一份：** 複製到一支 USB 隨身碟，平常不插在電腦上。
- **金鑰檔第二份：** 當成附件存進密碼管理工具，或放在另一個地點的隨身碟。
- **密碼：** 存在密碼管理工具，不要和金鑰檔放在同一個項目裡。

不要放進專案資料夾，不要用 email 或聊天軟體傳送，也不要貼給 AI 助手。

### 3. 把公開金鑰放進 App

1. 在 PowerShell 輸入下面這行，把公開金鑰複製起來：

   ```powershell
   (Get-Content "$HOME\.tauri\meeting-minutes-ai.key.pub" -Raw).Trim() | Set-Clipboard
   ```

2. 打開 `app\src-tauri\tauri.conf.json`，找到 `"pubkey": ""` 那一行，把文字貼進後面那對引號裡。其他地方不要動。
3. 存檔，提交並推送到 `main`。

也可以把這串文字傳給 AI 助手代勞。**只能傳 `.key.pub` 的內容。** 檔名結尾是 `.key` 的檔案永遠不要傳。

沒有公開金鑰的版本不能自動更新。所以要先做這一步，再把安裝檔給別人。

### 4. 在 GitHub 建立 `release` 環境

這一步讓流程拿得到金鑰，而且每次都要你核准才會用到它。

1. 用瀏覽器打開 https://github.com/ANONEKO777/meeting-minutes-ai/settings/environments 。
2. 按「New environment」，名稱輸入 `release`（全部小寫），按「Configure environment」。
3. 在「Deployment protection rules」：
   - 勾選「Required reviewers」，輸入你自己的 GitHub 帳號並選取。
   - 「Prevent self-review」**不要勾**。標籤是你推送的，勾了你就不能核准自己的版本。
   - 按「Save protection rules」。
4. 在「Deployment branches and tags」：
   - 下拉選單選「Selected branches and tags」。
   - 按「Add deployment branch or tag rule」，類型選「Tag」，輸入 `v*`，按「Add rule」。
5. 在「Environment secrets」按「Add environment secret」，新增兩個：

   | 名稱 | 內容 |
   | --- | --- |
   | `TAURI_SIGNING_PRIVATE_KEY` | 私密金鑰檔的全部文字 |
   | `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` | 第 1 步設的密碼 |

   用下面這行複製私密金鑰，再到網頁的「Value」框按 Ctrl+V：

   ```powershell
   (Get-Content "$HOME\.tauri\meeting-minutes-ai.key" -Raw).Trim() | Set-Clipboard
   ```

   一定要加在這個環境裡，不要加在「Repository secrets」，否則其他流程也拿得到。

6. 貼完後清掉剪貼簿：

   ```powershell
   Set-Clipboard -Value " "
   ```

   如果你開了 Windows 的剪貼簿歷程記錄，按 Win+V，把那一筆也刪掉。

## 每次發布

以下用 0.2.0 當例子。

### 1. 改版本號

版本號要比上一版大，否則已經安裝的 App 不會更新。

```powershell
cd D:\WebProject\meeting-minutes-ai
uv run python scripts/release/version.py --set 0.2.0
```

這一行會改完所有寫著版本號的檔案。提交並推送到 `main`，等 `main` 的檢查全部變成綠色。

### 2. 推送標籤

標籤的訊息就是更新說明，App 的更新畫面和發布頁都會顯示它。

1. 用記事本把說明寫成一個檔案，例如桌面上的 `v0.2.0.md`，編碼選 UTF-8。每一行寫一件使用者看得懂的改變。行首不要用 `#`，Git 會把那一行刪掉。
2. 打開 **PowerShell 7（`pwsh`）**，輸入：

   ```powershell
   cd D:\WebProject\meeting-minutes-ai
   git fetch origin
   git tag -a v0.2.0 -F "$HOME\Desktop\v0.2.0.md" origin/main
   git cat-file tag v0.2.0
   ```

3. 最後一行會印出標籤的內容。確認中文正常，再推送：

   ```powershell
   git push origin v0.2.0
   ```

### 3. 核准簽章

1. 打開 https://github.com/ANONEKO777/meeting-minutes-ai/actions ，點進這次的 `release` 流程。
2. 等測試、打包和試裝都完成。如果有工作變成紅色，看最後一節「出問題的時候」。
3. 流程停在 `sign` 時，按「Review deployments」，勾選 `release`，按「Approve and deploy」。

請在 **5 天內**核准，打包好的檔案只保留這麼久。過期後才核准的話，流程會失敗，這時在流程頁面按「Re-run all jobs」重新打包。

如果這個版本不是你推送的，按「Reject」。

### 4. 檢查草稿並發布

1. 打開 https://github.com/ANONEKO777/meeting-minutes-ai/releases ，點開標著「Draft」的那個版本。
2. 確認說明正確，而且有這 12 個檔案：

   | 檔案 | 用途 |
   | --- | --- |
   | `…_x64-setup.exe` | Windows 安裝檔 |
   | `…_aarch64.dmg` | Mac 磁碟映像檔 |
   | `…_amd64.deb`、`…_amd64.AppImage` | Linux 安裝檔 |
   | `…_aarch64.app.tar.gz` | Mac 自動更新用 |
   | 4 個 `.sig` | 更新檔的簽章 |
   | `latest.json` | 告訴 App 有新版 |
   | `…_sources.zip` | 授權要求提供的原始碼 |
   | `SHA256SUMS.txt` | 核對下載用 |

3. 下載你自己系統的安裝檔，裝起來試一次。
4. 沒問題就按「Edit」，再按「Publish release」。「Set as a pre-release」不要勾，勾了 App 就看不到這個版本。

按下發布之前，別人看不到這個版本，App 也不會收到更新。

## 出問題的時候

**Mac 的工作顯示 `The job was not acquired by Runner`。** 免費的 Mac 機器排了 15 分鐘還輪不到，GitHub 就放棄了。程式沒有問題。在流程頁面按「Re-run failed jobs」，只會重跑沒完成的部分，不用重打標籤。

**流程因為別的原因在簽章之前失敗。** 還沒有任何東西公開。修好問題並推送到 `main`，再刪掉標籤重打：

```powershell
git push origin :refs/tags/v0.2.0
git tag -d v0.2.0
```

然後從「推送標籤」那一步重做。

**已經發布的版本有問題。** 不要刪掉它，也不要重複使用同一個版本號。修好之後發布下一個版本，例如 0.2.1，已經安裝的 App 會自動更新過去。

**私密金鑰可能外流。** 立刻到 `release` 環境刪掉兩個 secret，再重做準備的第 1 到第 4 步，金鑰換一個新檔名。舊版 App 不認得新金鑰，所以要請大家手動安裝新版一次。
