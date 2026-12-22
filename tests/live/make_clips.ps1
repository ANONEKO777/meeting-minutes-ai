# Speaks invented meeting sentences into WAV files with the Windows voice. Nothing is played aloud.
#   pwsh tests/live/make_clips.ps1 .work/live/clips
param([Parameter(Mandatory)][string]$Folder)
Add-Type -AssemblyName System.Speech
$lines = [ordered]@{
    's1a' = '好，沒問題。'
    's1b' = '我同意。'
    's3a' = '我們先看上週的進度，再討論新的功能。'
    's3b' = '這個 API 的文件我明天會更新到 GitHub。'
    's3c' = '測試環境目前還有兩個錯誤沒有修好。'
    's8a' = '下一個版本預計在三月十五號上線，所以設計稿要在月底以前確定，不然前端會來不及實作。'
    's8b' = '關於資料庫的效能問題，我建議先加上索引，如果還是太慢，我們再考慮把舊資料搬到另一個地方。'
    's8c' = '客戶昨天回報登入頁面偶爾會出現空白畫面，我看過紀錄，應該是 token 過期之後沒有重新整理。'
    'long' = '我簡單整理一下目前的狀況首先後端的部分已經完成了大約八成剩下的是匯出報表和權限管理這兩個功能前端的部分因為設計稿改了兩次所以進度比較慢預計還需要兩個星期測試的部分會等到前後端都整合好之後才開始所以整體來說我們大概會比原本的計畫晚一個星期完成'
}
New-Item -ItemType Directory -Force $Folder | Out-Null
$format = [System.Speech.AudioFormat.SpeechAudioFormatInfo]::new(16000, 'Sixteen', 'Mono')
$voice = [System.Speech.Synthesis.SpeechSynthesizer]::new()
$voice.SelectVoice('Microsoft Hanhan Desktop')
$voice.Rate = 1
foreach ($name in $lines.Keys) {
    $voice.SetOutputToWaveFile((Join-Path (Resolve-Path $Folder) "$name.wav"), $format)
    $voice.Speak($lines[$name])
}
$voice.Dispose()
$lines | ConvertTo-Json | Set-Content (Join-Path $Folder 'lines.json')
