import { useMemo, useState } from "react";
import { messageOf } from "../api/client";
import { type Change, type Correction, type Words, correct } from "../logic/correct";
import { clock } from "../logic/format";
import { useApp } from "../state/app";
import { Button, Dialog, Notice } from "../ui/kit";
import { useNames } from "./Names";

const SHOWN = 100;

/** Shows what a correction changes before it is made. `added` says whether the right name went on the list with it. */
export function CorrectDialog({ from, words, onClose, onCorrect }: { readonly from: string; readonly words: Words; readonly onClose: () => void; readonly onCorrect: (correction: Correction, added: boolean) => void }) {
  const { names } = useApp();
  const { list, told } = useNames();
  const [written, setWritten] = useState(from);
  const [keep, setKeep] = useState(true);
  const [refused, setRefused] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const to = written.trim();
  const { lines, minutes, changes } = useMemo(() => correct(words, { from, to }), [words, from, to]);
  const nothing = lines.length === 0 && minutes === null;
  const unlisted = to !== "" && to !== from && list !== null && !list.includes(to);
  const start = async () => {
    const adding = unlisted && keep;
    setSaving(true);
    try {
      if (adding) await names.add(to);
    } catch (e) {
      setRefused(messageOf(e));
      setSaving(false);
      return;
    }
    onCorrect({ from, to }, adding);
  };
  const inMinutes = changes.length - lines.length;
  const parts = [lines.length > 0 && `逐字稿 ${lines.length} 句`, inMinutes > 0 && `會議紀錄 ${inMinutes} 處`].filter(Boolean);
  return (
    <Dialog
      title={`更正「${from}」`}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button look="main" type="submit" disabled={nothing || saving} onClick={() => void start()} data-testid="correct-all">
            全部更正
          </Button>
        </>
      }
    >
      <label className="field">
        正確的寫法
        <input
          value={written}
          autoFocus
          onFocus={(e) => e.target.select()}
          onChange={(e) => {
            setWritten(e.target.value);
            setRefused(null);
          }}
          data-testid="right-name"
        />
      </label>
      <p role="status" data-testid="correct-count">
        {to === "" || to === from ? "寫好之後，下面會列出要改的每一處。" : nothing ? `這場會議裡沒有要改的「${from}」。` : parts.length > 0 ? `會改${parts.join("、")}。` : "只會改專有名詞清單。"}
      </p>
      {changes.length > 0 && (
        <ul className="changes" tabIndex={0} aria-label="要改的地方">
          {changes.slice(0, SHOWN).map((c, i) => (
            <ChangeRow key={i} change={c} />
          ))}
          {changes.length > SHOWN && <li className="quiet">還有 {changes.length - SHOWN} 處沒有列出來，也會一起改。</li>}
        </ul>
      )}
      {unlisted && (
        <label className="check">
          <input type="checkbox" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
          也把「{to}」加進詞彙表{told && "，下次比較不會聽錯"}
        </label>
      )}
      {refused !== null && <Notice tone="bad">{refused}</Notice>}
    </Dialog>
  );
}

function ChangeRow({ change }: { readonly change: Change }) {
  return (
    <li>
      <span className="quiet">{change.at === null ? "紀錄" : clock(change.at)}</span>
      <span>{change.parts.map((p, i) => (p.kind === "old" ? <del key={i}>{p.text}</del> : p.kind === "new" ? <ins key={i}>{p.text}</ins> : p.text))}</span>
    </li>
  );
}
