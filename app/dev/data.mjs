// Made-up meetings. Nobody said any of this.

const NAMES = ["雅婷", "柏翰", "怡君", "冠宇", "淑芬", null];
/** The list of names. In the meetings below one more name, 冠宇, was heard wrong. */
export const NAMES_KEPT = ["雅婷", "柏翰"];
const SAYINGS = [
  "我們先看上週的進度，登入頁面已經改完了。",
  "測試環境昨天晚上又斷線，我早上重開才恢復。",
  "這個 API 的回應時間大概是八百毫秒，還是太慢。",
  "對。",
  "我覺得先不要動資料庫，把 cache 加上去再看看數字。",
  "客戶那邊希望月底前可以看到第一版，至少流程要能走完。",
  "好，那我來整理需求文件，整理好放到共用資料夾。",
  "設計稿還有兩頁沒畫，主要是設定頁和錯誤訊息的樣子。",
  "可是如果月底要交，測試的時間就只剩三天，我有點擔心品質，特別是匯出和權限這兩個部分，之前都出過問題。",
  "嗯，這個我同意。",
  "那就把匯出功能往後排，第一版先不做。",
  "預算的部分還要等主管確認，下次開會再說。",
  "我這邊沒有問題。",
  "Kubernetes 的設定檔我看不太懂，可以請冠羽幫我看一下嗎？",
  "可以，下午兩點以後我都有空。",
  "還有一件事，下週三有同仁請假，值班表要調整。",
  "我們要不要把每日站立會議改成一週三次？",
  "先試兩個星期，效果不好再改回來。",
  "報表的數字和後台對不起來，差了大概百分之三，我懷疑是時區的問題。",
  "這個要查清楚，不然客戶一定會問。",
];
const CHAPTERS = ["上週進度", "效能問題", "第一版的範圍", "測試時程", "預算", "值班與會議安排", "報表數字不一致", "設計稿進度", "部署環境", "客戶回饋", "人力調整", "下一步"];

function random(seed) {
  let s = seed;
  return () => {
    s = (s * 1103515245 + 12345) % 2147483648;
    return s / 2147483648;
  };
}

export function transcriptOf(duration_ms, count, seed = 7) {
  const next = random(seed);
  const speakers = NAMES.map((name, i) => ({ id: `s${i + 1}`, label: `說話者 ${i + 1}`, name }));
  const slot = duration_ms / count;
  const utterances = [];
  let who = 0;
  for (let i = 0; i < count; i++) {
    if (next() < 0.55) who = Math.min(5, Math.floor(next() * next() * 7));
    const start = Math.round(i * slot);
    utterances.push({
      id: `u${i + 1}`,
      start_ms: start,
      end_ms: Math.round(start + slot * (0.45 + next() * 0.5)),
      speaker_id: next() < 0.02 ? null : `s${who + 1}`,
      text: SAYINGS[Math.floor(next() * SAYINGS.length)],
      track: "mix",
      origin: "model",
    });
  }
  return { speakers, utterances };
}

const PROPOSALS = [
  "報表改成每天早上自動寄出",
  "請設計師每週三固定來開會",
  "測試環境改用公司的雲端主機",
  "登入頁面加上忘記密碼的說明",
  "錯誤訊息先請客服看過一次，再決定要不要改成比較白話的說法，也順便把英文的部分拿掉",
  "找客戶一起試用第一版",
  "設定頁先只留三個選項",
  "值班表改用共用行事曆",
  "把 API 的說明放到共用資料夾",
  "每個月辦一次分享會",
  "匯出功能先做 PDF",
  "晚上十點以後不發通知",
  "報價單統一由業務寄出",
  "測試帳號每一季換一次密碼",
  "週報改成條列，不寫長文",
];

export function minutesOf(transcript, duration_ms, chapters = 6, proposals = 3) {
  const lines = transcript.utterances;
  const at = (share) => lines[Math.min(lines.length - 1, Math.floor(lines.length * share))].id;
  const note = (id, text, ...evidence) => ({ id, text, evidence, origin: "model" });
  const action = (id, text, owner, owner_text, due, status, ...evidence) => ({ ...note(id, text, ...evidence), owner, owner_text, due, status });
  return {
    summary:
      "團隊確認第一版在月底交付，匯出功能延到下一版。API 回應時間約八百毫秒，先加上 cache 再評估是否調整資料庫。報表和後台的數字相差約百分之三，原因還在查。部署環境請冠羽協助，預算要等主管確認。",
    summary_origin: "model",
    chapters: Array.from({ length: chapters }, (_, i) => ({
      id: `c${i + 1}`,
      title: CHAPTERS[i % CHAPTERS.length],
      start_ms: Math.round((duration_ms * i) / chapters),
      end_ms: Math.round((duration_ms * (i + 1)) / chapters),
      points: [
        note(`p${i}a`, ["登入頁面已經完成，測試環境仍然不穩定", "API 回應時間偏慢，先加 cache，不動資料庫", "第一版要能走完整個流程，設計稿還差兩頁"][i % 3], at((i + 0.2) / chapters)),
        note(`p${i}b`, ["月底交付的話，測試只剩三天", "懷疑報表的差異來自時區設定"][i % 2], at((i + 0.5) / chapters), at((i + 0.6) / chapters), at((i + 0.7) / chapters)),
      ],
    })),
    decisions: [
      note("d1", "匯出功能延到下一版，第一版不做", at(0.42)),
      note("d2", "先加上 cache，暫時不調整資料庫", at(0.22), at(0.25)),
      note("d3", "站立會議改成一週三次，先試兩個星期", at(0.88)),
    ],
    action_items: [
      action("a1", "整理需求文件，放到共用資料夾", "s2", null, "這週五", "open", at(0.38)),
      action("a2", "查清楚報表和後台數字的差異", "s4", null, null, "open", at(0.7), at(0.72)),
      action("a3", "確認第一版的預算", null, "財務部的主管", "下次開會前", "open", at(0.76)),
      action("a4", "重新啟動測試環境並查斷線原因", "s1", null, "昨天", "done", at(0.05)),
    ],
    open_questions: [note("q1", "月底前測試時間夠不夠？", at(0.55)), note("q2", "預算什麼時候會核准？", at(0.78))],
    terms: [
      { text: "API", kind: "term", count: 12, first: at(0.1) },
      { text: "cache", kind: "term", count: 8, first: at(0.2) },
      { text: "Kubernetes", kind: "product", count: 4, first: at(0.3) },
      { text: "冠羽", kind: "person", count: 4, first: at(0.3) },
      { text: "值班表", kind: "term", count: 3, first: at(0.4) },
    ],
    removed: { points: [], decisions: [], action_items: [], open_questions: [], proposals: [] },
    gaps: [],
    proposals: PROPOSALS.slice(0, proposals).map((text, i) => note(`r${i + 1}`, text, at((i + 0.5) / proposals))),
  };
}

export const LIVE = [
  ["system", "大家好，聲音聽得到嗎？"],
  ["mic", "可以，很清楚。"],
  ["system", "那我們開始，今天先看第一版的範圍。"],
  ["mic", "我先說一下進度，登入頁面已經完成了。"],
  ["system", "很好，那匯出功能呢？"],
  ["mic", "匯出我建議延到下一版，測試時間不夠。"],
  ["system", "同意，那這一版就先不做。"],
  ["mic", "好，我今天會把 API 文件補上去。"],
];
