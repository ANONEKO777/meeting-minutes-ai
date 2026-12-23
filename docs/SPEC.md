# 規格：各部分怎麼接在一起

這份文件是平行開發的共用契約。型別的正本是 `backend/core/model.py`，範例是 `contract/detail.sample.json`。要改契約，先改這裡和型別，再改實作。

## 1. 資料流

```
匯入檔案 ─→ audio.wav ─┐
                       ├→ VAD → ASR → 說話者分離 → 合併 → 逐字稿 → 會議紀錄
錄音 ─→ mic.pcm ───────┤
     └→ system.pcm ────┴→ 即時字幕（錄音進行中）
```

- 錄音由 Tauri 的 Rust 端直接寫檔，後端只讀。後端當掉時錄音不會中斷。
- 錄音分兩軌：`mic` 是使用者，`system` 是電腦播放的聲音。即時字幕用音軌分「我方」與「對方」，不在即時階段跑說話者分離。字幕一律由 CrispASR 執行，用的是同一個等級的逐字稿模型，不另外下載。
- 使用者用喇叭聽會議時，麥克風也會收到對方的聲音。有兩軌的會議，麥克風軌在 VAD 與辨識之前，先由 `backend/core/echo.py` 去掉電腦播放的聲音。完整流程手上有整段錄音，所以從第一句話起就有效；即時字幕只能邊聽邊學，開始播放後的前幾秒到十幾秒，別人的話仍可能出現在「我方」。`mic.pcm` 與播放用的 `audio.wav` 保持原樣。設定改變時，VAD 與辨識會重做。量測見 `docs/m0/echo.md`。
- 錄音可能很小聲，所以 VAD 另外聽 12 與 24 dB 的放大版，取最高的分數；放大後會破音的不算；麥克風軌在電腦播放聲音時只聽原音量，才不會把剩下的喇叭聲當成說話。完整流程與即時字幕用同一個分數（`backend/core/vad.py`）。沒有檔案因此改變。量測見 `docs/m0/asr.md` §5。
- 用 Qwen3-ASR 時，對齊模型在辨識程式結束之後才載入，所以顯示卡同時只放一個模型。
- 錄音停止後跑完整流程，產出有說話者的逐字稿。即時字幕不當成最後的逐字稿。
- 任何時候只有一個模型程序。即時字幕進行中，不開始其他工作。

## 2. 會議資料夾

`<資料夾>/meetings/<meeting id>/`

| 檔案 | 內容 | 唯一的寫入者 |
| --- | --- | --- |
| `meeting.json` | `Meeting` | 後端 `MeetingStore` |
| `mic.pcm`、`system.pcm` | 16 kHz、單聲道、s16le、無檔頭，只往後加。兩軌的第 0 個取樣是同一時刻，沒有聲音時補零 | Rust 錄音端 |
| `recording.json` | `{"schema_version":1,"state":"recording"｜"stopped","dropped_ms":n}`，以換名方式覆寫 | Rust 錄音端 |
| `source.json` | 匯入檔的路徑、大小與修改時間，只有匯入的會議才有 | 後端 `MeetingStore` |
| `audio.wav` | 16 kHz 單聲道，播放與辨識共用 | 後端 AUDIO 步驟 |
| `cache/<step>.json` | 每一步的結果，附輸入指紋。指紋相同就跳過 | 後端管線 |
| `transcript.json` | `Transcript` | 後端 `MeetingStore` |
| `minutes.json` | `Minutes` | 後端 `MeetingStore` |

詞彙表不屬於任何一場會議，放在 `<資料夾>/terms.json`，格式是 `{"schema_version":1,"terms":[...]}`，只由後端的 `TermStore` 讀寫。內容見第 4 節。

所有 JSON 都有 `schema_version`，先寫暫存檔再換名。只加欄位時版本不變：新欄位在 `model.py` 有預設值，舊檔讀進來就是預設值。改掉或拿掉欄位時才加版本，並且要寫轉換。

## 3. HTTP

後端只聽 `127.0.0.1`，啟動時印出 `READY port=<n> token=<t>`。每個請求都要帶 `Authorization: Bearer <token>`；`<audio>` 與 `EventSource` 不能帶標頭，所以音檔和事件流另外接受 `?token=`。錯誤的格式是 `{"error":{"code":"...","message":"繁體中文"}}`。

| 方法與路徑 | 內容 | 負責 |
| --- | --- | --- |
| `GET /api/health` | `{"ok":true,"version":"..."}` | core |
| `GET /api/meetings` | `{"meetings":[Meeting]}`，新的在前 | core |
| `POST /api/meetings/import` | `{"path","title"?,"speaker_count"?}` → `Meeting` | core |
| `POST /api/meetings/record` | `{"title"?}` → `{"meeting":Meeting,"folder":"..."}`，外殼把音軌寫進 `folder` | core |
| `POST /api/meetings/{id}/recorded` | 錄音已停止 → `Meeting` | core |
| `GET /api/meetings/{id}` | 同 `contract/detail.sample.json` | core |
| `PATCH /api/meetings/{id}` | `{"title"?,"speaker_count"?,"series_id"?}` | core |
| `DELETE /api/meetings/{id}` | 刪除整個資料夾 | core |
| `GET /api/meetings/{id}/audio` | `audio.wav`，支援 Range | core |
| `POST /api/meetings/{id}/process` | `{"from_step"?}` → `{"job_id"}` | core |
| `PATCH /api/meetings/{id}/speakers/{sid}` | `{"name"}` | core |
| `POST /api/meetings/{id}/speakers/merge` | `{"from","into"}` | core |
| `PATCH /api/meetings/{id}/utterances/{uid}` | `{"text"?,"speaker_id"?}`，改完 `origin` 是 `user` | core |
| `POST /api/meetings/{id}/utterances/{uid}/split` | `{"at","new_id"}` → `Transcript`，把一句切成兩句，見下 | core |
| `POST /api/meetings/{id}/utterances/{uid}/join` | `{"next_id"}` → `Transcript`，把下一句合併進這一句，見下 | core |
| `PUT /api/meetings/{id}/minutes` | 整份 `Minutes`，使用者改過的項目 `origin` 是 `user` | core |
| `PUT /api/meetings/{id}/wording` | `{"lines":[{"id","text","origin"}],"minutes":Minutes｜null}` → `Transcript`，一次改很多句，見下 | core |
| `GET /api/meetings/{id}/export?format=` | `md`、`docx`、`srt`、`vtt`、`mindmap.md` | core |
| `GET /api/jobs/{id}/events` | SSE，見下 | core |
| `POST /api/jobs/{id}/cancel` | | core |
| `POST /api/live/{meeting id}/start`、`/stop` | 開始或停止即時字幕 | live |
| `GET /api/live/{meeting id}/events` | SSE，`event: caption`，資料是 `LiveCaption`。同一個 `id` 的新字幕取代舊的；`final` 而且文字是空的，表示那段不是語音，要移除。結束時送 `done`，中斷時送 `failed`，資料是 `{code,message}` | live |
| `GET /api/terms` | `{"terms":[...]}`，使用者的詞彙表 | core |
| `PUT /api/terms` | `{"terms":[...]}`，每一項可以是一個詞，也可以是整段貼上的文字 → 整理好的 `{"terms":[...]}` | core |
| `GET /api/setup` | 硬體、建議的設定檔、每個模型的大小、授權與狀態 | manager |
| `POST /api/setup/downloads` | `{"ids":[...]}` → `{"job_id"}`，事件格式和工作相同 | manager |

工作事件：`event` 是 `status`、`progress`、`done`、`failed`、`cancelled` 其中之一。`progress` 的資料是 `{"step","fraction","overall"}`。訂閱時從第一個事件重播。`done` 帶 `{"skipped":[步驟]}`，列出因為缺少元件而沒做的步驟；`failed` 帶 `{"error":{"code","message"}}`。沒做的步驟和失敗原因也會留在 `Meeting.last_run`，關掉 App 再打開還看得到；取消的工作不改它。

會議內容的 `active_job` 是工作 id 或 null。修改說話者與逐字稿的請求都回傳整份 `Transcript`。有麥克風音軌時，`speaker_count` 包含使用者自己。`GET /api/setup` 的欄位以 `backend/api/setup.py` 為準，其中 `active_download` 是還沒結束的下載工作 id 或 null。對同一場會議再次呼叫 `/api/live/{id}/start` 會成功，因為頁面重新載入後要接回字幕。

切開一句話時，`at` 是前半句的字數（Unicode 字元，不是 UTF-16），`new_id` 是頁面替後半句取的 id，同一個 `new_id` 送兩次只會切一次。前半句保留原來的 id，切開的時間依字數比例計算，兩句的 `origin` 都是 `user`，所以重新整理時會保留。指向原句的決議、待辦、重點、問題與提議，改成兩句都指；專有名詞的 `first` 仍指前半句。切開處的空白留在前半句的結尾。前後任一邊沒有字時回傳 `nothing_to_split`，整理進行中時回傳 `meeting_busy`。

合併兩句話時，`next_id` 是要併進來的那一句，必須是同一個音軌的下一句，否則回傳 `not_next_line`；兩句之間可以隔著另一個音軌的話。`next_id` 已經不在時視為合併過，逐字稿不變，所以同一個請求送兩次不會多併一句。合併後保留前一句的 id 和說話者，時間從前一句的開始到後一句的結束，`origin` 是 `user`，所以重新整理時會保留。兩邊都是英文或數字時，中間加一個空格，其他情況直接相連；剛切開的兩句合併後，文字和時間與切開前完全相同。指向後一句的決議、待辦、重點、問題與提議改指前一句，不重複；專有名詞的 `first` 也一樣。整理進行中時回傳 `meeting_busy`。

`PUT /api/meetings/{id}/wording` 用來把聽錯的名稱在整場會議一次改好，也用來復原。逐字稿和會議紀錄一起寫入，其中一句找不到時整批都不改；`minutes` 是 null 時會議紀錄不變。它照收到的 `origin` 寫入，這點和其他修改不同：復原時句子要能變回 `model`，而只改了名稱的會議紀錄仍然是模型寫的，下次整理可以重寫。把項目改列到別的清單之後按復原，也用這個請求，`lines` 是空的。整理進行中時回傳 `meeting_busy`。

`Minutes.proposals` 是有人提議、模型沒看到有人決定的事。它和 `open_questions` 分開，因為不少提議其實已經有人同意（實測，見 `docs/m0/minutes.md`「只是建議，不是決議」），使用者要能把它直接改成決議或待辦。頁面改列時，把項目從原來的清單拿掉，放進另一個清單，`id`、文字與來源不變。`PUT /api/meetings/{id}/minutes` 逐一比對每個清單，所以換了清單的項目 `origin` 一定是 `user`。決議和待辦之間也可以這樣互換，待辦改成決議時，負責人、期限和狀態不保留。提議不寫進摘要，也不放進心智圖。

`Minutes.removed` 記住使用者刪掉的決議、待辦、問題、提議和重點，內容和刪除前一模一樣。頁面刪除時把項目移過去，復原或放回時移回來。切開、合併句子和合併說話者時，這裡的來源與負責人一起改。`Minutes.gaps` 是模型沒有讀成功的時間範圍，那裡的內容可能有缺；這件事不寫進章節或摘要。

匯出的 Word 與 Markdown 會說明紀錄由模型整理、可能有錯，列出 `gaps`，並在每項決議、待辦、問題和提議後面附上來源的時間，格式和逐字稿的時間相同，方便收到檔案的人對照。提議自成一節，寫明模型沒有看到有人決定。

心智圖與發言時間統計由 `Transcript` 和 `Minutes` 推算，不另外存檔。

## 4. 後端模組的接口

```python
class Recognizer(Protocol):
    def transcribe(self, wav: Path, spans: Sequence[Span], track: Track, *,
                   terms: Sequence[str], progress: Callable[[float], None],
                   cancel: threading.Event) -> list[AsrSegment]: ...

class Diarizer(Protocol):
    def diarize(self, wav: Path, spans: Sequence[Span], *, speaker_count: int | None,
                progress: Callable[[float], None], cancel: threading.Event) -> list[SpeakerTurn]: ...

class MinutesWriter(Protocol):
    def write(self, transcript: Transcript, *, keep: Minutes | None,
              progress: Callable[[float], None], cancel: threading.Event) -> Minutes: ...
```

- 這三個 Protocol 放在 `backend/core/ports.py`，由 core 擁有。
- 文字一律在辨識之後用 `opencc-purepy` 的 `s2tw` 轉成繁體，只轉字、不換詞。依據是字幕專案的 `docs/ZH-ASR-DECISION.md`。
- 詞彙表由 `backend/core/terms.py` 的 `tidy` 整理，這是唯一的入口。用換行、逗號、頓號、分號、Tab 或 `|` 分開，每個詞 2 到 40 個字，最多 200 個，保留使用者寫的順序。只有簡繁或大小寫不同的算同一個詞，留在第一次出現的位置，用最後一次的寫法。
- 詞彙表有兩個用途。`Ports.terms` 是告訴辨識模型的詞：轉成簡體、排序、用逗號相連。`Ports.names` 是使用者的寫法：轉成繁體之後，再把這些詞改回使用者寫的字，所以「于文彬」不會變成「於文彬」。後者對每一種模型都有效。
- 聲音裡沒有人說話時，Qwen3-ASR 會把詞彙表照唸一遍，清單很長時會漏掉幾個（實測）。所以一段文字開頭是清單上依順序相連的三個詞，而且整段只有清單上的詞時，字幕和逐字稿都把它丟掉（`recited`）。清單只有一兩個詞時無法分辨，會留著。
- 哪一種模型會用到詞彙表，只由 `backend/engines/settings.py` 的 `uses_terms` 決定，目前 Qwen3-ASR 會、Whisper 不會（`docs/m0/asr.md` 第 7 節）。頁面從 `GET /api/setup` 的 `profile.uses_terms` 得知。
- 詞彙表改變後，辨識步驟的指紋跟著改變，下一次完整整理會重新辨識。`from_step` 在辨識之後的整理（重新分辨說話者、重新整理會議紀錄）沿用已有的辨識結果。改詞彙表不會自動開始任何整理。
- 即時字幕在開始時把詞彙表交給 CrispASR（`--context`），到字幕結束前不再改變。
- `keep` 是上一份紀錄。`origin` 是 `user` 的項目原樣保留。`removed` 也原樣保留，裡面有的項目不再寫出來。使用者的決議、待辦或提議裡已經有的事，不會再寫進這三個清單的任何一個。例外是上一份紀錄的決議和待辦本來就各有一項，這時兩項都留。
- 漏掉一個新的正確項目，比讓刪過的項目再出現更糟。所以新項目要和刪掉的那一項指向同一句話，文字相同或模型判斷是「同一項」，而且數字、期限和負責人都沒有衝突，才不寫出來。兩邊都寫了而且不同才算衝突。只有一邊寫了，或其中一邊的負責人是還沒取名的說話者時，不算衝突，因為模型每次寫的不一定一樣。刪掉的項目換到決議、待辦、提議的另一個清單，也照這個規則比。
- 新項目如果比較像使用者留在清單裡的某一項，就不會被當成刪掉的。留下的和刪掉的文字相同時，來源的句子和刪掉的那一項完全一樣，才算是刪掉的。刪掉的項目如果來源的句子已經不在，只有文字相同才算。
- 模型寫的決議、待辦、重點都要有 `evidence`，指向真實存在的 `Utterance`。沒有就丟掉。
- 給人看的失敗一律丟 `AppError(code, 繁體中文訊息)`。

## 5. 支援的平台

三個平台都要能安裝、使用和線上更新。範圍沿用字幕專案（`docs/MACOS.md`、`docs/LINUX.md`）。

| | Windows | macOS | Linux |
| --- | --- | --- | --- |
| 範圍 | Windows 10 2004 以上，x64 | macOS 14 以上，Apple 晶片 | x86_64，glibc 2.35 以上 |
| 推論 | CUDA，沒有顯示卡時用 CPU | Metal | Vulkan，沒有顯示卡時用 CPU |
| 安裝檔 | NSIS | dmg | AppImage、deb |
| 資料夾 | `%LOCALAPPDATA%` | `~/Library/Application Support` | `~/.local/share` |
| 視窗 | WebView2 | WKWebView | WebKitGTK |
| 結束子行程 | Job Object | 行程群組加監看父行程 | 行程群組加監看父行程 |
| 錄電腦聲音 | WASAPI loopback、單一 App loopback | Core Audio process tap 或 ScreenCaptureKit | PipeWire 或 PulseAudio 的 monitor |
| 錄音權限 | 系統的麥克風隱私設定 | 麥克風與系統錄音都要使用者允許 | 依桌面環境 |

- 平台差異集中在少數檔案，用一個作業系統的值選擇分支，讓每個分支在任何一台電腦上都能測。其他程式碼不判斷平台。
- 某個平台做不到的功能要明白告訴使用者，不能靜默失敗。
- 在哪個平台實際跑過就寫哪個平台。只編譯過、只在 CI 跑過、沒跑過，三者分開寫。

## 6. 誰擁有哪些路徑

| 單位 | 可以寫的路徑 |
| --- | --- |
| core | `backend/main.py`、`backend/api/`（`live.py`、`setup.py` 除外）、`backend/core/`、`backend/engines/`、`tests/core/` |
| live | `backend/live/`、`backend/api/live.py`、`tests/live/` |
| manager | `backend/manager/`、`backend/api/setup.py`、`tests/manager/` |
| minutes | `backend/llm/`、`backend/minutes/`、`tests/minutes/` |
| shell | `app/src-tauri/`（`crates/capture/` 除外） |
| capture | `app/src-tauri/crates/capture/` |
| capture-mac | `app/src-tauri/crates/capture/src/macos*`、對應的測試與範例 |
| capture-linux | `app/src-tauri/crates/capture/src/linux*`、對應的測試與範例 |
| ui | `app/` 其餘部分 |
| build | `.github/`、`installer/`、`scripts/mac/`、`scripts/linux/`、`scripts/release/`、`tests/release/`、`THIRD-PARTY-NOTICES.md` |
| m0-asr | `scripts/m0/asr/`、`docs/m0/asr.md` |
| m0-diar | `scripts/m0/diar/`、`docs/m0/diarization.md` |
| m0-echo | `scripts/m0/echo/`、`docs/m0/echo.md` |

`backend/core/model.py`、`contract/`、`pyproject.toml`、`uv.lock` 和本文件由協調者擁有。需要改動時寫在回報裡。

`backend/api/live.py` 和 `setup.py` 各自提供 `def router(...) -> APIRouter`，由 core 的 `main.py` 掛上。

外殼提供給視窗的指令：

| 指令 | 結果 |
| --- | --- |
| `backend_info` | `{port, token}` |
| `backend-ready` 事件 | 後端準備好或重新啟動了，資料同 `backend_info` |
| `backend-failed` 事件 | 後端無法啟動，資料是 `{code,message}` |
| `pick_audio_file` | 路徑或 null |
| `save_file_as` | `{suggested_name, bytes}` 寫到使用者選的位置，回傳路徑；使用者取消時是 null |
| `open_data_folder` | 用系統的檔案管理員打開資料夾 |
| `list_capture_sources` | `{microphone_access, output_access, app_access, microphones:[{id,name}], outputs:[{id,name}], apps:[{id,name,playing}]}`。`*_access` 是 `granted`、`permission_needed`、`permission_refused`、`unsupported` 其中之一。id 都是字串 |
| `start_capture` | `{folder, microphone: id｜null, system: {kind:"output"｜"app", id}｜null}` |
| `stop_capture` | `{duration_ms, dropped_ms, problem}`。`problem` 是 `{code,message}` 或 null，說明錄音為什麼提早結束；已寫入的部分會保留 |
| `capture_status` | 進行中的錄音 `{folder, elapsed_ms, microphone, system}`，沒有在錄音時是 null。正在開始或停止、一秒內還不能確定時，錯誤是 `capture.changing`，頁面要稍後再問。頁面重新載入後用它找回錄音 |
| `stop_and_close` | 停止錄音並關閉視窗，由關閉視窗時的對話框呼叫 |
| `capture_levels` 事件 | `{mic, system}`，0 到 1，每 100 毫秒 |
| `capture_notice` 事件 | 錄音繼續，但使用者該知道的事：`{kind:"lost",track}`、`{kind:"connected",track,name}`、`{kind:"interrupted",ms}` |
| `capture_failed` 事件 | 錄音無法繼續，例如磁碟已滿。資料是錯誤的 `{code,message}`，已寫入的部分會保留 |
| `update_check` | `{state:"upToDate"｜"notConfigured", current}` 或 `{state:"available", current, version, notes}`。`notConfigured` 表示這個版本沒有驗證更新用的公鑰 |
| `update_install` | 下載並安裝找到的更新，成功時 App 會重新啟動；錄音中會拒絕 |
