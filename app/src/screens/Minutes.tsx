import { type ReactNode, useMemo, useState } from "react";
import { BookPlus, MoreHorizontal, PenLine, Plus, RefreshCw, Trash2, Undo2 } from "lucide-react";
import { ACTION_STATUSES, type ActionItem, type ActionStatus, type Minutes, type Note, type Transcript, type Utterance, readItemId } from "../api/types";
import { type Place, addItem, editAction, editItem, editSummary, removeItem, restoreItem } from "../logic/edits";
import { clock, nameOf, speakerName } from "../logic/format";
import { lineAt } from "../logic/lines";
import { useApp } from "../state/app";
import { usePlayer } from "../state/player";
import { Button, Editable, Empty, IconButton, TextEditor, cx, openMenu } from "../ui/kit";
import type { Editing } from "./Meeting";
import { useNames } from "./Names";

const STATUS: Readonly<Record<ActionStatus, string>> = { open: "未完成", done: "已完成", cancelled: "取消" };

interface Props {
  readonly minutes: Minutes;
  readonly transcript: Transcript;
  readonly editing: Editing;
  readonly onSearch: (text: string) => void;
  /** Shows the transcript at that time. */
  readonly onRead: (ms: number) => void;
  readonly onRun: () => void;
}

export function MinutesTab({ minutes, transcript, editing, onSearch, onRead, onRun }: Props) {
  const { toast } = useApp();
  const names = useNames();
  const byId = useMemo(() => new Map(transcript.utterances.map((u) => [u.id, u])), [transcript]);
  const { locked } = editing;
  const remove = (note: Note) => {
    let before: Minutes | undefined;
    let after: Minutes | undefined;
    editing.minutes((m) => {
      before = m;
      return (after = removeItem(m, note.id));
    });
    // Whatever was changed after the delete stays.
    const undo = () => editing.minutes((m) => (before && m === after ? before : restoreItem(m, note.id, transcript)));
    toast({ text: `已刪除「${note.text.slice(0, 16)}${note.text.length > 16 ? "…" : ""}」。`, tone: "note", action: { label: "復原", run: undo } });
  };
  const row = (note: Note, more?: ReactNode, className?: string) => (
    <li key={note.id} className={cx("item", className)} data-testid={`item-${note.id}`}>
      <Sources lines={note.evidence.flatMap((e) => byId.get(e) ?? [])} transcript={transcript} />
      <div className="item-body">
        <Editable label="內容" value={note.text} locked={locked} onSave={(text) => (text === "" ? remove(note) : editing.minutes((m) => editItem(m, note.id, { text })))} />
        {more}
      </div>
      <IconButton label="刪除" className="item-delete" disabled={locked} onClick={() => remove(note)}>
        <Trash2 size={15} />
      </IconButton>
    </li>
  );
  const adding = (place: Place, label: string) => <Add label={label} place={place} transcript={transcript} editing={editing} />;

  const termMenu = (anchor: HTMLElement, term: string) => {
    const listed = names.list?.includes(term) ?? false;
    openMenu(anchor, `「${term}」`, [
      { label: "更正聽錯的字…", icon: <PenLine size={15} />, disabled: locked, run: () => editing.correct(term) },
      { label: listed ? "已經在詞彙表裡" : "加進詞彙表", icon: <BookPlus size={15} />, disabled: listed || names.list === null, run: () => names.add(term) },
    ]);
  };

  const { gaps } = minutes;
  const nothing = gaps.length === 0 && minutes.summary === "" && minutes.decisions.length + minutes.action_items.length + minutes.chapters.length + minutes.open_questions.length === 0;
  return (
    <div className="minutes">
      <article className="minutes-main">
        {nothing ? (
          <Empty title="這場會議沒有整理出重點">
            <p>可能是內容太短。可以自己在下面加入決議和待辦。</p>
          </Empty>
        ) : (
          <p className="hint draft-line">這是電腦上的模型寫的草稿，可能有錯。重要的決議和待辦，請按左邊的時間聽原話確認。</p>
        )}
        {gaps.length > 0 && (
          <section id="m-gaps">
            <h2>沒有整理成功的部分</h2>
            <p className="hint">下面的紀錄可能漏掉這些時間談的事。可以直接看逐字稿，或重新整理一次，你改過的內容會留著。</p>
            <ul>
              {gaps.map((g) => (
                <li key={g.start_ms} className="item">
                  <span className="sources">
                    <Jump ms={g.start_ms} label={`從 ${clock(g.start_ms)} 播放沒有整理成功的部分`} />
                  </span>
                  <div className="item-body">
                    到 {clock(g.end_ms)}
                    <button type="button" className="link" onClick={() => onRead(g.start_ms)} aria-label={`看 ${clock(g.start_ms)} 的逐字稿`}>
                      看這一段逐字稿
                    </button>
                  </div>
                </li>
              ))}
            </ul>
            <Button look="quiet" className="add" disabled={locked} onClick={onRun}>
              <RefreshCw size={15} />
              重新整理會議紀錄
            </Button>
          </section>
        )}
        <section id="m-summary">
          <h2>摘要</h2>
          <div className="summary">
            <Editable label="摘要" placeholder="寫一段摘要" value={minutes.summary} locked={locked} onSave={(text) => editing.minutes((m) => editSummary(m, text))} />
          </div>
        </section>
        <section id="m-decisions">
          <h2>決議</h2>
          <ul>{minutes.decisions.map((d) => row(d))}</ul>
          {adding({ list: "decisions" }, "加一項決議")}
        </section>
        <section id="m-actions">
          <h2>待辦</h2>
          <ul>{minutes.action_items.map((a) => row(a, <ActionFields item={a} transcript={transcript} editing={editing} />, `action-${a.status}`))}</ul>
          {adding({ list: "action_items" }, "加一項待辦")}
        </section>
        <section id="m-questions">
          <h2>還沒有答案的問題</h2>
          <ul>{minutes.open_questions.map((q) => row(q))}</ul>
          {adding({ list: "open_questions" }, "加一個問題")}
        </section>
        <section id="m-chapters">
          <h2>討論重點</h2>
          {minutes.chapters.map((c) => (
            <section key={c.id} className="chapter">
              <h3>
                <Jump ms={c.start_ms} label={`從 ${clock(c.start_ms)} 播放「${c.title}」`} />
                {c.title}
              </h3>
              <ul>{c.points.map((p) => row(p))}</ul>
              {adding({ chapter: c.id }, "加一個重點")}
            </section>
          ))}
        </section>
        <Deleted minutes={minutes} transcript={transcript} editing={editing} />
      </article>
      <aside className="terms" aria-label="專有名詞">
        <h2>專有名詞</h2>
        {minutes.terms.length === 0 ? (
          <p className="hint">這場會議沒有找到專有名詞。</p>
        ) : (
          <>
            <p className="hint">按名詞會搜尋逐字稿，看看有沒有聽錯。聽錯了，按右邊的「⋯」一次改好。</p>
            <ul>
              {minutes.terms.map((t) => (
                <li key={t.text}>
                  <button type="button" onClick={() => onSearch(t.text)}>
                    {t.text}
                    <span className="quiet">{t.count} 次</span>
                  </button>
                  <IconButton label={`「${t.text}」的動作`} onClick={(e) => termMenu(e.currentTarget, t.text)}>
                    <MoreHorizontal size={16} />
                  </IconButton>
                </li>
              ))}
            </ul>
          </>
        )}
      </aside>
    </div>
  );
}

/** What the next run leaves out, so that a person can see it and take it back. */
function Deleted({ minutes, transcript, editing }: { readonly minutes: Minutes; readonly transcript: Transcript; readonly editing: Editing }) {
  const byId = useMemo(() => new Map(transcript.utterances.map((u) => [u.id, u])), [transcript]);
  const { removed } = minutes;
  const groups: readonly (readonly [string, readonly Note[]])[] = [
    ["決議", removed.decisions],
    ["待辦", removed.action_items],
    ["問題", removed.open_questions],
    // Without a chapter there is no place to put one back.
    ["重點", minutes.chapters.length > 0 ? removed.points : []],
  ];
  const count = groups.reduce((n, [, notes]) => n + notes.length, 0);
  if (count === 0) return null;
  return (
    <details className="deleted">
      <summary>刪除過的 {count} 項</summary>
      <p className="hint">重新整理會議紀錄時，這些不會再寫進來。</p>
      <ul>
        {groups.flatMap(([kind, notes]) =>
          notes.map((n) => (
            <li key={n.id} className="item" data-testid={`deleted-${n.id}`}>
              <Sources lines={n.evidence.flatMap((e) => byId.get(e) ?? [])} transcript={transcript} />
              <div className="item-body">
                <span className="quiet">{kind}　</span>
                {n.text}
              </div>
              <Button look="quiet" disabled={editing.locked} onClick={() => editing.minutes((m) => restoreItem(m, n.id, transcript))} aria-label={`放回「${n.text}」`}>
                <Undo2 size={15} />
                放回
              </Button>
            </li>
          )),
        )}
      </ul>
    </details>
  );
}

function Jump({ ms, label }: { readonly ms: number; readonly label: string }) {
  const { player } = useApp();
  return (
    <button type="button" className="time" aria-label={label} onClick={() => player.play(ms)}>
      {clock(ms)}
    </button>
  );
}

const SHOWN = 2;

/** Where an item was said. This stands in the margin of every list, so checking one is always the same press. */
function Sources({ lines, transcript }: { readonly lines: readonly Utterance[]; readonly transcript: Transcript }) {
  const { player } = useApp();
  const [all, setAll] = useState(false);
  const now = usePlayer(player, (s) => (s.playing ? transcript.utterances[lineAt(transcript.utterances, s.ms)]?.id : undefined));
  if (lines.length === 0) return <span className="sources by-hand">自己加的</span>;
  const shown = all ? lines : lines.slice(0, SHOWN);
  return (
    <span className="sources">
      {shown.map((u) => (
        <button
          key={u.id}
          type="button"
          className={cx("time", u.id === now && "playing")}
          title={`${nameOf(transcript.speakers, u.speaker_id)}：${u.text}`}
          aria-label={`聽原話，${clock(u.start_ms)}，${nameOf(transcript.speakers, u.speaker_id)}`}
          onClick={() => player.play(u.start_ms)}
        >
          {clock(u.start_ms)}
        </button>
      ))}
      {lines.length > shown.length && (
        <button type="button" className="time more" onClick={() => setAll(true)}>
          還有 {lines.length - shown.length} 處
        </button>
      )}
    </span>
  );
}

const NOBODY = "";
const SOMEBODY_ELSE = "other";
const ASK = "ask";

function ActionFields({ item, transcript, editing }: { readonly item: ActionItem; readonly transcript: Transcript; readonly editing: Editing }) {
  const [naming, setNaming] = useState(false);
  const { locked } = editing;
  const change = (c: Parameters<typeof editAction>[2]) => editing.minutes((m) => editAction(m, item.id, c));
  const value = item.owner ?? (item.owner_text ? SOMEBODY_ELSE : NOBODY);
  const pick = (v: string) => {
    if (v === ASK) setNaming(true);
    else change({ owner: transcript.speakers.find((s) => s.id === v)?.id ?? null, owner_text: null });
  };
  return (
    <div className="action-fields">
      <select aria-label="狀態" value={item.status} disabled={locked} className={`status-${item.status}`} onChange={(e) => change({ status: ACTION_STATUSES.find((s) => s === e.target.value) ?? "open" })}>
        {ACTION_STATUSES.map((s) => (
          <option key={s} value={s}>
            {STATUS[s]}
          </option>
        ))}
      </select>
      {naming ? (
        <TextEditor label="負責人" value={item.owner_text ?? ""} placeholder="負責人的名字" onSave={(name) => change({ owner: null, owner_text: name || null })} onClose={() => setNaming(false)} />
      ) : (
        <select aria-label="負責人" value={value} disabled={locked} className={cx(value === NOBODY && "unset")} onChange={(e) => pick(e.target.value)}>
          <option value={NOBODY}>沒有負責人</option>
          {transcript.speakers.map((s) => (
            <option key={s.id} value={s.id}>
              {speakerName(s)}
            </option>
          ))}
          {item.owner_text && <option value={SOMEBODY_ELSE}>{item.owner_text}</option>}
          <option value={ASK}>別人…</option>
        </select>
      )}
      <span className="due">
        期限
        <Editable label="期限" placeholder="沒有說" value={item.due ?? ""} locked={locked} onSave={(due) => change({ due: due || null })} />
      </span>
    </div>
  );
}

/** Adds an item. While something plays, the line that is heard is offered as its source. */
function Add({ label, place, transcript, editing }: { readonly label: string; readonly place: Place; readonly transcript: Transcript; readonly editing: Editing }) {
  const { player } = useApp();
  const [writing, setWriting] = useState(false);
  const [source, setSource] = useState<Utterance | null>(null);
  if (editing.locked) return null;
  if (!writing) {
    return (
      <Button
        look="quiet"
        className="add"
        onClick={() => {
          const { ms } = player.state.get();
          setSource(ms > 0 ? (transcript.utterances[lineAt(transcript.utterances, ms)] ?? null) : null);
          setWriting(true);
        }}
      >
        <Plus size={15} />
        {label}
      </Button>
    );
  }
  return (
    <div className="item adding">
      {source ? <Sources lines={[source]} transcript={transcript} /> : <span className="sources by-hand">自己加的</span>}
      <div className="item-body">
        <TextEditor
          label={label}
          value=""
          placeholder="寫好按 Enter"
          onSave={(text) => editing.minutes((m) => addItem(m, place, { id: readItemId(crypto.randomUUID(), "new item"), text, evidence: source ? [source.id] : [] }))}
          onClose={() => setWriting(false)}
        />
      </div>
      {source && (
        // The press must not take the focus, because that would end the writing.
        <Button look="quiet" onMouseDown={(e) => e.preventDefault()} onClick={() => setSource(null)}>
          不要附來源
        </Button>
      )}
    </div>
  );
}
