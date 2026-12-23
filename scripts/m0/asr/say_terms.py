"""Read invented meeting sentences aloud with the Windows voices, as a third input for the term
test: the real meetings hold too few names to show an effect.

    uv run python scripts/m0/asr/say_terms.py

Three windows with twelve terms each, two sentences per term, each sentence in every zh-TW voice
System.Speech has. The voice writes to a file; nothing is played. Clean synthetic speech, so it
shows whether a list steers the engine, not how good the engine is on people.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
from common import OUT, TERMS, Said, Window, input_wav, read_json, read_wav, save_window, write_json
from common import write_wav as save_wav
from prepare import levelled

GROUPS: list[dict[str, tuple[str, str]]] = [
    {
        "陳柏翰": ("這個部分請陳柏翰先說明一下", "我昨天跟陳柏翰確認過了"),
        "林郁婷": ("林郁婷會負責下週的測試", "這份報告是林郁婷寫的"),
        "吳承恩": ("吳承恩說客戶已經同意", "請把檔案寄給吳承恩"),
        "許芷瑄": ("許芷瑄下午要去台中開會", "設計稿要給許芷瑄看過"),
        "星橋專案": ("星橋專案的進度落後兩週", "星橋專案月底要交付"),
        "晨曦平台": ("晨曦平台昨天晚上當機", "我們要把資料搬到晨曦平台"),
        "聯發科": ("聯發科那邊還沒有回覆", "這顆晶片是聯發科的"),
        "Jira": ("請大家把工作登記到 Jira", "Jira 上面還有十張單"),
        "Grafana": ("監控畫面放在 Grafana 上", "Grafana 的警報太多了"),
        "Kubernetes": ("我們打算改用 Kubernetes 部署", "Kubernetes 的設定要再檢查"),
        "PostgreSQL": ("資料庫會換成 PostgreSQL", "PostgreSQL 的版本要升級"),
        "Figma": ("最新的畫面在 Figma 裡面", "請在 Figma 上面留言"),
    },
    {
        "蔡宜庭": ("蔡宜庭下個月開始接手", "這件事要先問蔡宜庭"),
        "黃冠霖": ("黃冠霖建議延後上線", "會議記錄由黃冠霖整理"),
        "鄭羽彤": ("鄭羽彤負責跟廠商聯絡", "合約在鄭羽彤那裡"),
        "周奕辰": ("周奕辰今天請假", "預算表是周奕辰做的"),
        "北辰系統": ("北辰系統要停機維護", "新的帳號都開在北辰系統"),
        "青鳥計畫": ("青鳥計畫的經費已經核准", "下一季的重點是青鳥計畫"),
        "緯創": ("緯創的報價比較低", "我們週五要去拜訪緯創"),
        "Notion": ("文件都整理在 Notion 裡", "請更新 Notion 的頁面"),
        "Terraform": ("環境是用 Terraform 建立的", "Terraform 的腳本有錯"),
        "Redis": ("快取改放在 Redis", "Redis 的記憶體快滿了"),
        "GitLab": ("程式碼已經推到 GitLab", "GitLab 的流程跑了一小時"),
        "Webhook": ("付款結果會用 Webhook 通知", "這個 Webhook 沒有重試"),
    },
    {
        "謝承翰": ("謝承翰提出另外一個做法", "請謝承翰下週一回報"),
        "曾詠晴": ("曾詠晴正在整理使用者意見", "簡報由曾詠晴來講"),
        "郭子豪": ("郭子豪覺得時程太趕", "伺服器的事情找郭子豪"),
        "賴品妤": ("賴品妤已經約好客戶", "這個問題是賴品妤發現的"),
        "雲杉模組": ("雲杉模組還沒有通過測試", "先把雲杉模組關掉"),
        "赤兔引擎": ("赤兔引擎的速度快了三成", "我們決定採用赤兔引擎"),
        "研華": ("研華的設備下週會到", "這個案子要跟研華合作"),
        "Sentry": ("錯誤都會送到 Sentry", "Sentry 昨天收到很多錯誤"),
        "Ansible": ("設定檔交給 Ansible 管理", "Ansible 的權限不夠"),
        "Airflow": ("排程搬到 Airflow 上面", "Airflow 今天早上失敗"),
        "Datadog": ("我們不再續約 Datadog", "Datadog 的費用太高"),
        "Storybook": ("元件都放在 Storybook", "Storybook 還缺五個元件"),
    },
]
GAP_MS = 700
_SPEAK = """
Add-Type -AssemblyName System.Speech
$lines = Get-Content -Raw -Encoding UTF8 $args[0] | ConvertFrom-Json
$speech = New-Object System.Speech.Synthesis.SpeechSynthesizer
$voices = $speech.GetInstalledVoices() | Where-Object { $_.VoiceInfo.Culture.Name -eq 'zh-TW' }
$format = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, 'Sixteen', 'Mono')
$v = 0
foreach ($voice in $voices) {
  try { $speech.SelectVoice($voice.VoiceInfo.Name) } catch { continue }
  for ($i = 0; $i -lt $lines.Count; $i++) {
    $speech.SetOutputToWaveFile((Join-Path $args[1] ("v{0}_{1:d3}.wav" -f $v, $i)), $format)
    $speech.Speak($lines[$i])
  }
  Write-Output $voice.VoiceInfo.Name
  $v++
}
$speech.Dispose()
"""


def main() -> int:
    lines = [line for group in GROUPS for pair in group.values() for line in pair]
    lists: dict[str, list[str]] = read_json(TERMS) if TERMS.exists() else {}
    with tempfile.TemporaryDirectory(prefix="say-", dir=OUT) as raw_folder:
        folder = Path(raw_folder)
        (folder / "lines.json").write_text(json.dumps(lines, ensure_ascii=False), "utf-8")
        (folder / "speak.ps1").write_text(_SPEAK, "utf-8-sig")
        command = ["pwsh", "-NoProfile", "-File", str(folder / "speak.ps1")]
        command += [str(folder / "lines.json"), str(folder)]
        spoken = subprocess.run(command, capture_output=True, text=True, check=True).stdout
        voices = spoken.split("\n")[:-1]
        print(f"{len(voices)} voices: {', '.join(voices)}")
        index = 0
        for number, group in enumerate(GROUPS):
            count = 2 * len(group)
            tracks, said, at = [np.zeros(16 * GAP_MS, np.int16)], list[Said](), GAP_MS
            for voice in range(len(voices)):
                for i in range(index, index + count):
                    samples = read_wav(folder / f"v{voice}_{i:03d}.wav")
                    length = len(samples) // 16
                    said.append(Said(f"v{voice}", at, at + length, lines[i]))
                    tracks += [samples[: length * 16], np.zeros(16 * GAP_MS, np.int16)]
                    at += length + GAP_MS
            index += count
            window = Window(f"SYN{number}", "synthetic", ("tts",), 0, at, tuple(said))
            save_wav(input_wav(window, "tts"), levelled(np.concatenate(tracks)))
            save_window(window)
            lists[window.id] = list(group)
            print(f"{window.id}: {at / 1000:.0f} s, {len(said)} sentences")
    write_json(TERMS, lists)
    return 0


if __name__ == "__main__":
    sys.exit(main())
