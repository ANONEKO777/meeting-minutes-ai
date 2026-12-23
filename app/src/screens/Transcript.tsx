import { type KeyboardEvent, type MouseEvent, type RefObject, memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { ChevronDown, ChevronUp, Gavel, ListTodo, LocateFixed, Merge, Pencil, Scissors, Search, X } from "lucide-react";
import { COMMAND_KEY, OS, hasCommandKey } from "../api/platform";
import { type MeetingId, type Minutes, type Speaker, type SpeakerId, type Transcript, type Utterance, type UtteranceId, readItemId, readUtteranceId } from "../api/types";
import { type Cut, addItem, citeBothHalves, citeKeptLine, cutAt, editLine, joinLines, mergeOwner, mergeSpeakers, renameSpeaker, splitLine } from "../logic/edits";
import { clock, nameOf, slotOf, speakerName } from "../logic/format";
import { type Next, findLines, lineAt, nextOf, pieces } from "../logic/lines";
import { useApp } from "../state/app";
import { usePlayer } from "../state/player";
import { Button, Dialog, IconButton, type MenuEntry, type TextAction, TextEditor, composing, cx, openMenu } from "../ui/kit";
import type { Editing } from "./Meeting";
import { useNames } from "./Names";
import { Speakers } from "./Speakers";

interface Props {
  readonly id: MeetingId;
  readonly transcript: Transcript;
  readonly minutes: Minutes | null;
  readonly editing: Editing;
  readonly query: string;
  readonly onQuery: (query: string) => void;
  /** The tab stays in the page when another one shows, because building thousands of lines again takes too long. */
  readonly visible: boolean;
  readonly onShow: () => void;
}

/** Lines stand in blocks of this many, and a web view that can skips the work for blocks out of sight. */
const BLOCK = 50;

const rowId = (i: number) => `line-${i}`;

const QUOTE = 12;
const quote = (text: string) => {
  const chars = [...text.trim()];
  return `「${chars.length > QUOTE ? `${chars.slice(0, QUOTE).join("")}…` : chars.join("")}」`;
};

/** Two lines that a person has to look at before they become one. */
interface Joining {
  readonly line: Utterance;
  readonly next: Next;
}

export function TranscriptTab({ id, transcript, minutes, editing, query, onQuery, visible, onShow }: Props) {
  const { api, player, toast } = useApp();
  const names = useNames();
  const { speakers, utterances: lines } = transcript;
  const list = useRef<HTMLDivElement>(null);
  const current = usePlayer(player, (s) => (s.ms > 0 || s.playing ? lineAt(lines, s.ms) : -1));
  const playing = usePlayer(player, (s) => s.playing);
  const jumps = usePlayer(player, (s) => s.jumps);
  const [active, setActive] = useState(() => Math.max(0, current));
  const [writing, setWriting] = useState(-1);
  const [renaming, setRenaming] = useState<Speaker | null>(null);
  const [joining, setJoining] = useState<Joining | null>(null);
  const [follow, setFollow] = useState(true);
  const blocks = useMemo(() => Array.from({ length: Math.ceil(lines.length / BLOCK) }, (_, b) => b * BLOCK), [lines.length]);
  const hits = useMemo(() => findLines(lines, query), [lines, query]);
  const [hit, setHit] = useState(0);
  const hitSet = useMemo(() => new Set(hits), [hits]);

  const show = useCallback((i: number, block: ScrollLogicalPosition = "center") => document.getElementById(rowId(i))?.scrollIntoView({ block }), []);

  /** The line under the first press of a click. A double click is about that line only, so it must stay where it is, and a line that moves under the second press is not meant. */
  const pressed = useRef(-1);
  useEffect(() => {
    if (visible && current >= 0 && follow && writing < 0) show(current, current === pressed.current ? "nearest" : "center");
    // Following starts again with the next line, not when editing ends.
  }, [current, follow, show, visible]);
  useEffect(() => setFollow(true), [jumps]);
  useStopFollowing(list, setFollow);

  useEffect(() => {
    setHit(0);
    const first = hits[0];
    if (!visible || query.trim() === "" || first === undefined) return;
    setFollow(false);
    show(first);
    // The place moves for a new search only. An edit that changes the hits leaves it.
  }, [query, show, visible]);
  const toHit = (step: number) => {
    if (hits.length === 0) return;
    const next = (hit + step + hits.length) % hits.length;
    setHit(next);
    setFollow(false);
    show(hits[next] ?? 0);
  };

  const play = (i: number) => {
    const line = lines[i];
    if (!line) return;
    setActive(i);
    player.play(line.start_ms);
  };
  const setSpeaker = (line: Utterance, speaker_id: SpeakerId) => editing.transcript((t) => editLine(t, line.id, { speaker_id }), () => api.editLine(id, line.id, { speaker_id }));
  const rename = (speaker: SpeakerId, written: string) => {
    const name = written.trim();
    editing.transcript((t) => renameSpeaker(t, speaker, name), () => api.renameSpeaker(id, speaker, name));
    // Who speaks in a meeting is often spoken about in the next one.
    if (names.told && name.length > 1 && names.list?.includes(name) === false) {
      toast({ text: `要把「${name}」也加進詞彙表嗎？下次比較不會聽錯。`, tone: "note", action: { label: "加進詞彙表", run: () => names.add(name) } });
    }
  };
  const merge = (from: SpeakerId, into: SpeakerId) =>
    editing.transcript(
      (t) => mergeSpeakers(t, from, into),
      () => api.mergeSpeakers(id, from, into),
      (m) => mergeOwner(m, from, into),
    );
  const keep = (line: Utterance, place: "decisions" | "action_items") => {
    editing.minutes((m) => addItem(m, { list: place }, { id: readItemId(crypto.randomUUID(), "new item"), text: line.text, evidence: [line.id] }));
    toast({ text: place === "decisions" ? "已加進決議，可以到「會議紀錄」修改文字。" : "已加進待辦，可以到「會議紀錄」填負責人和期限。", tone: "note" });
  };

  const speakerMenu = (anchor: HTMLElement, i: number) => {
    const line = lines[i];
    if (!line || editing.locked) return;
    const said = speakers.find((s) => s.id === line.speaker_id);
    const entries: MenuEntry[] = [
      { heading: "這一句是誰說的" },
      ...speakers.map((s) => ({ label: speakerName(s), checked: s.id === line.speaker_id, run: () => s.id !== line.speaker_id && setSpeaker(line, s.id) })),
    ];
    if (said) entries.push("line", { label: `幫「${speakerName(said)}」改名…`, icon: <Pencil size={15} />, run: () => setRenaming(said) });
    openMenu(anchor, "說話者", entries);
  };
  const lineMenu = (anchor: HTMLElement, i: number) => {
    const line = lines[i];
    if (!line) return;
    const next = joinAction(i);
    openMenu(anchor, "這一句", [
      { label: "修改文字或切成兩句", icon: <Pencil size={15} />, disabled: editing.locked, run: () => setWriting(i) },
      { label: next?.label ?? "和下一句合併", icon: <Merge size={15} />, disabled: editing.locked || !next, run: () => next?.run(line.text) },
      { label: "加為決議", icon: <Gavel size={15} />, disabled: editing.locked || !minutes, run: () => keep(line, "decisions") },
      { label: "加為待辦", icon: <ListTodo size={15} />, disabled: editing.locked || !minutes, run: () => keep(line, "action_items") },
    ]);
  };

  const rowOf = (target: EventTarget) => {
    const row = target instanceof Element ? target.closest<HTMLElement>("[data-line]") : null;
    return row ? { row, i: Number(row.dataset["line"]) } : null;
  };
  const onClick = (e: MouseEvent) => {
    const at = rowOf(e.target);
    if (!at || !(e.target instanceof Element)) return;
    const button = e.target.closest<HTMLElement>("[data-do]");
    if (e.detail === 1) pressed.current = button ? at.i : -1;
    if (!button || (e.detail > 1 && pressed.current !== at.i)) return;
    setActive(at.i);
    switch (button.dataset["do"]) {
      case "play":
        // A drag over the text selects it for copying, and is not a jump.
        if (window.getSelection()?.isCollapsed ?? true) play(at.i);
        break;
      case "who":
        speakerMenu(button, at.i);
        break;
      case "more":
        lineMenu(button, at.i);
        break;
    }
  };
  const onDoubleClick = (e: MouseEvent) => {
    const at = rowOf(e.target);
    if (at && at.i === pressed.current && !editing.locked && e.target instanceof Element && e.target.closest(".said")) setWriting(at.i);
  };
  const focusRow = (i: number) => {
    const to = Math.min(lines.length - 1, Math.max(0, i));
    setActive(to);
    setFollow(false);
    show(to, "nearest");
    document.getElementById(rowId(to))?.focus({ preventScroll: true });
  };
  const onKeyDown = (e: KeyboardEvent) => {
    const at = rowOf(e.target);
    if (!at || at.row !== e.target || composing(e) || e.ctrlKey || e.metaKey || e.altKey) return;
    const moves: Readonly<Record<string, () => void>> = {
      ArrowDown: () => focusRow(at.i + 1),
      ArrowUp: () => focusRow(at.i - 1),
      Home: () => focusRow(0),
      End: () => focusRow(lines.length - 1),
      Enter: () => play(at.i),
      F2: () => !editing.locked && setWriting(at.i),
      e: () => !editing.locked && setWriting(at.i),
      s: () => speakerMenu(at.row.querySelector<HTMLElement>(".who") ?? at.row, at.i),
    };
    const move = moves[e.key];
    if (!move) return;
    e.preventDefault();
    move();
  };

  const saveText = useCallback(
    (line: Utterance, text: string) => {
      if (text !== "") editing.transcript((t) => editLine(t, line.id, { text }), () => api.editLine(id, line.id, { text }));
    },
    [api, id, editing],
  );
  /** The line that gets the focus once it is there. */
  const toFocus = useRef<UtteranceId | null>(null);
  const split = useCallback(
    (line: Utterance, { text, at }: Cut) => {
      const new_id = readUtteranceId(crypto.randomUUID(), "new line");
      const changed = text !== line.text.trim();
      toFocus.current = new_id;
      editing.transcript(
        (t) => splitLine(changed ? editLine(t, line.id, { text }) : t, line.id, at, new_id),
        async () => {
          if (changed) await api.editLine(id, line.id, { text });
          await api.splitLine(id, line.id, at, new_id);
        },
        (m) => citeBothHalves(m, line.id, new_id),
      );
    },
    [api, id, editing],
  );
  /** `text` is what stands in the open editor, or null when the line stays as it is. */
  const joinNow = (line: Utterance, next: Utterance, text: string | null) => {
    toFocus.current = line.id;
    editing.transcript(
      (t) => joinLines(text === null ? t : editLine(t, line.id, { text }), line.id, next.id),
      async () => {
        if (text !== null) await api.editLine(id, line.id, { text });
        await api.joinLines(id, line.id, next.id);
      },
      (m) => citeKeptLine(m, next.id, line.id),
    );
  };
  const joinAction = (i: number): TextAction | null => {
    const line = lines[i];
    const next = nextOf(lines, i);
    if (!line || !next) return null;
    const run = (written: string) => {
      const text = written.trim() === "" || written.trim() === line.text.trim() ? null : written.trim();
      if (line.speaker_id === next.line.speaker_id && next.passed === 0) return joinNow(line, next.line, text);
      if (text !== null) saveText(line, text);
      setJoining({ line, next });
    };
    return { label: `和下一句合併：${quote(next.line.text)}`, icon: <Merge size={15} />, run };
  };
  const stopJoining = () => {
    const i = lines.findIndex((l) => l.id === joining?.line.id);
    setJoining(null);
    window.setTimeout(() => document.getElementById(rowId(i))?.focus({ preventScroll: true }));
  };
  useEffect(() => {
    const i = lines.findIndex((l) => l.id === toFocus.current);
    if (i < 0) return;
    toFocus.current = null;
    focusRow(i);
  }, [lines]);
  useEffect(() => {
    if (writing >= 0) show(writing, "nearest");
  }, [writing, show]);
  const stopWriting = useCallback((i: number) => {
    setWriting(-1);
    window.setTimeout(() => {
      if (document.activeElement === document.body) document.getElementById(rowId(i))?.focus({ preventScroll: true });
    });
  }, []);

  return (
    <div className="transcript">
      <div className="transcript-main">
        <SearchBar onShow={onShow} query={query} onQuery={onQuery} hits={hits.length} at={hit} onStep={toHit} onCorrect={editing.locked ? null : () => editing.correct(query.trim())} />
        <div className="lines" ref={list} onClick={onClick} onDoubleClick={onDoubleClick} onKeyDown={onKeyDown} data-testid="lines" aria-label="逐字稿" role="group">
          {blocks.map((start) => (
            <ol key={start}>
              {lines.slice(start, start + BLOCK).map((line, k) => {
                const i = start + k;
                return (
                  <Row
                    key={line.id}
                    i={i}
                    line={line}
                    name={nameOf(speakers, line.speaker_id)}
                    slot={slotOf(speakers, line.speaker_id)}
                    first={i === 0 || lines[i - 1]?.speaker_id !== line.speaker_id}
                    current={i === current}
                    active={i === active}
                    query={hitSet.has(i) ? query : ""}
                    found={i === hits[hit]}
                    writing={i === writing}
                    also={i === writing ? joinAction(i) : null}
                    onSave={saveText}
                    onSplit={split}
                    onClose={stopWriting}
                  />
                );
              })}
            </ol>
          ))}
        </div>
        {!follow && current >= 0 && playing && (
          <Button look="main" className="to-end" onClick={() => setFollow(true)} data-testid="to-current">
            <LocateFixed size={15} />
            回到正在播的地方
          </Button>
        )}
      </div>
      <Speakers transcript={transcript} locked={editing.locked} onRename={rename} onMerge={merge} />
      {renaming && <RenameSpeaker speaker={renaming} onClose={() => setRenaming(null)} onSave={(name) => rename(renaming.id, name)} />}
      {joining && (
        <Dialog
          title="和下一句合併？"
          onClose={stopJoining}
          footer={
            <>
              <Button onClick={stopJoining}>取消</Button>
              <Button
                look="main"
                type="submit"
                data-testid="confirm-join"
                onClick={() => {
                  setJoining(null);
                  joinNow(joining.line, joining.next.line, null);
                }}
              >
                合併
              </Button>
            </>
          }
        >
          <p>下一句是{quote(joining.next.line.text)}。</p>
          {joining.line.speaker_id !== joining.next.line.speaker_id && (
            <p>
              這一句的說話者是「{nameOf(speakers, joining.line.speaker_id)}」，下一句是「{nameOf(speakers, joining.next.line.speaker_id)}」。合併後整句都算「{nameOf(speakers, joining.line.speaker_id)}」說的。
            </p>
          )}
          {joining.next.passed > 0 && <p>兩句中間還有另一方說的 {joining.next.passed} 句話，合併後會排到這一句後面。</p>}
        </Dialog>
      )}
    </div>
  );
}

/** A wheel, a finger, or a press on the scroll bar means that the person looks somewhere else. */
function useStopFollowing(ref: RefObject<HTMLElement | null>, setFollow: (on: boolean) => void) {
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const stop = () => setFollow(false);
    const onPress = (e: Event) => e.target === el && stop();
    el.addEventListener("wheel", stop, { passive: true });
    el.addEventListener("touchmove", stop, { passive: true });
    el.addEventListener("pointerdown", onPress);
    return () => {
      el.removeEventListener("wheel", stop);
      el.removeEventListener("touchmove", stop);
      el.removeEventListener("pointerdown", onPress);
    };
  }, [ref, setFollow]);
}

interface RowProps {
  readonly i: number;
  readonly line: Utterance;
  readonly name: string;
  readonly slot: number;
  /** Whether another person begins here, so the name shows. */
  readonly first: boolean;
  readonly current: boolean;
  readonly active: boolean;
  readonly query: string;
  readonly found: boolean;
  readonly writing: boolean;
  readonly also: TextAction | null;
  readonly onSave: (line: Utterance, text: string) => void;
  readonly onSplit: (line: Utterance, cut: Cut) => void;
  readonly onClose: (i: number) => void;
}

/** One of up to thousands, so it has few elements and no handlers of its own: the list reads `data-do`. */
const Row = memo(function Row({ i, line, name, slot, first, current, active, query, found, writing, also, onSave, onSplit, onClose }: RowProps) {
  return (
    <li id={rowId(i)} data-line={i} tabIndex={active ? 0 : -1} aria-current={current || undefined} className={cx("line", first && "first", current && "current", found && "found")}>
      <button type="button" className="time" data-do="play" tabIndex={-1} aria-label={`從 ${clock(line.start_ms)} 播放`}>
        {clock(line.start_ms)}
      </button>
      <button type="button" className={`who dot-${slot}`} data-do="who" tabIndex={active ? 0 : -1} aria-label={`說話者：${name}`} title="換說話者或改名">
        {name}
      </button>
      {writing ? (
        <TextEditor
          label="這一句的文字"
          value={line.text}
          onSave={(text) => onSave(line, text)}
          onClose={() => onClose(i)}
          also={also}
          action={{
            label: "從這裡切成兩句",
            hint: "這一句有兩個人說話？先把游標移到第二個人開始說的地方。",
            icon: <Scissors size={15} />,
            at: (text, caret) => {
              const cut = cutAt(text, caret);
              return cut && (() => onSplit(line, cut));
            },
          }}
        />
      ) : (
        <span className="said" data-do="play">
          {query === "" ? line.text : pieces(line.text, query).map((p, k) => (p.hit ? <mark key={k}>{p.text}</mark> : p.text))}
        </span>
      )}
      <button type="button" className="icon-btn line-more" data-do="more" tabIndex={active ? 0 : -1} aria-label="這一句的動作" />
    </li>
  );
});

function SearchBar({ onShow, query, onQuery, hits, at, onStep, onCorrect }: {
  readonly onShow: () => void;
  readonly query: string;
  readonly onQuery: (q: string) => void;
  readonly hits: number;
  readonly at: number;
  readonly onStep: (step: number) => void;
  /** Null while nothing can be changed. */
  readonly onCorrect: (() => void) | null;
}) {
  const input = useRef<HTMLInputElement>(null);
  // Before the first paint, so the shortcut works from the moment the text is there.
  useLayoutEffect(() => {
    const onKey = (e: globalThis.KeyboardEvent) => {
      if (e.key.toLowerCase() !== "f" || !hasCommandKey(e) || e.shiftKey || e.altKey) return;
      e.preventDefault();
      flushSync(onShow);
      input.current?.focus();
      input.current?.select();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onShow]);
  return (
    <div className="search" role="search">
      <Search size={15} aria-hidden="true" />
      <input
        ref={input}
        value={query}
        onChange={(e) => onQuery(e.target.value)}
        placeholder={`搜尋逐字稿（${COMMAND_KEY[OS]}F）`}
        aria-label="搜尋逐字稿"
        data-testid="search"
        onKeyDown={(e) => {
          if (composing(e)) return;
          if (e.key === "Enter") onStep(e.shiftKey ? -1 : 1);
          if (e.key === "Escape") onQuery("");
        }}
      />
      {query.trim() !== "" && (
        <>
          <span className="quiet" data-testid="hits" role="status">
            {hits === 0 ? "沒有找到" : `${at + 1} / ${hits}`}
          </span>
          <IconButton label="上一個" onClick={() => onStep(-1)} disabled={hits === 0}>
            <ChevronUp size={16} />
          </IconButton>
          <IconButton label="下一個" onClick={() => onStep(1)} disabled={hits === 0}>
            <ChevronDown size={16} />
          </IconButton>
          <Button look="quiet" disabled={hits === 0 || !onCorrect} onClick={() => onCorrect?.()}>
            全部更正…
          </Button>
          <IconButton label="清除搜尋" onClick={() => onQuery("")}>
            <X size={16} />
          </IconButton>
        </>
      )}
    </div>
  );
}

function RenameSpeaker({ speaker, onClose, onSave }: { readonly speaker: Speaker; readonly onClose: () => void; readonly onSave: (name: string) => void }) {
  const [name, setName] = useState(speaker.name ?? "");
  return (
    <Dialog
      title={`幫「${speakerName(speaker)}」改名`}
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose}>取消</Button>
          <Button
            look="main"
            type="submit"
            onClick={() => {
              onSave(name);
              onClose();
            }}
          >
            儲存
          </Button>
        </>
      }
    >
      <label className="field">
        名稱
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder={speaker.label} autoFocus data-testid="speaker-name" />
        <small>這個人說的每一句、待辦的負責人和心智圖都會一起改。</small>
      </label>
    </Dialog>
  );
}
