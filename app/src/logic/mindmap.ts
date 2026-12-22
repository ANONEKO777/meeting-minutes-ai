/** Places the mind map: the title in the middle, chapters on both sides, their contents outside. */
import type { ActionItem, MeetingDetail, Minutes, Transcript, UtteranceId } from "../api/types";
import { clock, nameOf } from "./format";

export type MapKind = "root" | "chapter" | "point" | "decision" | "action";

export interface MapNode {
  readonly id: string;
  readonly kind: MapKind;
  readonly lines: readonly string[];
  readonly full: string;
  readonly x: number;
  readonly y: number;
  readonly w: number;
  readonly h: number;
  /** Where the node was said, or null when nothing in the recording backs it. */
  readonly start_ms: number | null;
}

export interface MindMap {
  readonly width: number;
  readonly height: number;
  readonly nodes: readonly MapNode[];
  readonly links: readonly string[];
}

interface Branch {
  readonly id: string;
  readonly kind: MapKind;
  readonly text: string;
  readonly start_ms: number | null;
  readonly children: readonly Branch[];
}

const FONT = 13;
const LINE = 18;
const PAD_X = 10;
const PAD_Y = 6;
const GAP_X = 44;
const GAP_Y = 8;
const MARGIN = 24;
const MAX_LINES = 3;
const MAX_WIDTH: Readonly<Record<MapKind, number>> = { root: 200, chapter: 170, point: 250, decision: 250, action: 250 };

/** Text is measured by rule, so the picture is the same in every web view and in a test. */
export const textWidth = (s: string): number =>
  [...s].reduce((w, c) => w + (c > "\u2e7f" ? 1 : c === " " ? 0.3 : c >= "A" && c <= "Z" ? 0.72 : 0.58), 0) * FONT;

export function wrap(text: string, width: number): string[] {
  const tokens = text.match(/[\u0021-\u2e7f]+|\s+|./gu) ?? [];
  const lines: string[] = [];
  let line = "";
  const push = (part: string) => {
    if (line !== "" && textWidth(line + part) > width) {
      lines.push(line.trimEnd());
      line = part.trimStart();
    } else line += part;
  };
  for (const token of tokens) {
    if (textWidth(token) <= width) push(token);
    else for (const c of token) push(c);
  }
  if (line.trim() !== "") lines.push(line.trimEnd());
  if (lines.length <= MAX_LINES) return lines;
  return [...lines.slice(0, MAX_LINES - 1), `${[...(lines[MAX_LINES - 1] ?? "")].slice(0, -1).join("")}…`];
}

/** Decisions and action items go under the chapter in which they were said. */
function branches(m: Minutes, t: Transcript | null, showPoints: boolean): Branch[] {
  const starts = new Map<UtteranceId, number>(t?.utterances.map((u) => [u.id, u.start_ms]));
  const task = (a: ActionItem) => {
    const owner = a.owner ? nameOf(t?.speakers ?? [], a.owner) : a.owner_text;
    return { ...a, text: owner ? `${owner}：${a.text}` : a.text };
  };
  const leaf = (kind: MapKind) => (n: { id: string; text: string; evidence: readonly UtteranceId[] }): Branch => {
    const said = n.evidence.flatMap((e) => starts.get(e) ?? []);
    return { id: n.id, kind, text: n.text, start_ms: said.length > 0 ? Math.min(...said) : null, children: [] };
  };
  const loose = [...m.decisions.map(leaf("decision")), ...m.action_items.filter((a) => a.status !== "cancelled").map(task).map(leaf("action"))];
  const inside = (b: Branch, c: { start_ms: number; end_ms: number }) => b.start_ms !== null && b.start_ms >= c.start_ms && b.start_ms < c.end_ms;
  const chapters = m.chapters.map((c): Branch => {
    const items = loose.filter((b) => inside(b, c) && m.chapters.find((x) => inside(b, x)) === c);
    return { id: c.id, kind: "chapter", text: c.title, start_ms: c.start_ms, children: [...(showPoints ? c.points.map(leaf("point")) : []), ...items] };
  });
  const gaps = m.gaps.map((g): Branch => ({ id: `gap-${g.start_ms}`, kind: "chapter", text: `${clock(g.start_ms)} 到 ${clock(g.end_ms)} 沒有整理成功`, start_ms: g.start_ms, children: [] }));
  const inOrder = [...chapters, ...gaps].sort((a, b) => (a.start_ms ?? 0) - (b.start_ms ?? 0));
  const rest = loose.filter((b) => !m.chapters.some((c) => inside(b, c)));
  return rest.length > 0 ? [...inOrder, { id: "rest", kind: "chapter", text: "其他", start_ms: null, children: rest }] : inOrder;
}

const size = (b: Branch) => {
  const text = b.kind === "decision" ? `決議　${b.text}` : b.kind === "action" ? `待辦　${b.text}` : b.text;
  const tight = wrap(text, MAX_WIDTH[b.kind]);
  // One or two characters alone on the last line read badly, and a slightly wider box takes them in.
  const lines = tight.length > 1 && textWidth(tight.at(-1) ?? "") <= 2 * FONT ? wrap(text, MAX_WIDTH[b.kind] + 2 * FONT) : tight;
  return { lines, w: Math.ceil(Math.max(...lines.map(textWidth), FONT)) + 2 * PAD_X, h: Math.max(1, lines.length) * LINE + 2 * PAD_Y };
};
const stack = (hs: readonly number[]) => hs.reduce((a, b) => a + b, 0) + GAP_Y * Math.max(0, hs.length - 1);
const treeHeight = (b: Branch): number => Math.max(size(b).h, stack(b.children.map(treeHeight)));

export function layoutMindMap(detail: Pick<MeetingDetail, "transcript" | "minutes"> & { readonly title: string }, showPoints = true): MindMap {
  const all = detail.minutes ? branches(detail.minutes, detail.transcript, showPoints) : [];
  const total = stack(all.map(treeHeight));
  let used = 0;
  const cut = all.findIndex((b) => (used += treeHeight(b) + GAP_Y) >= total / 2) + 1;
  const right = all.slice(0, cut || all.length);
  const left = all.slice(cut || all.length);

  const nodes: MapNode[] = [];
  const links: string[] = [];
  const add = (b: Branch, x: number, middle: number, side: 1 | -1) => {
    const s = size(b);
    const node = { id: b.id, kind: b.kind, full: b.text, start_ms: b.start_ms, ...s, x: side === 1 ? x : x - s.w, y: middle - s.h / 2 };
    nodes.push(node);
    return node;
  };
  const link = (x1: number, y1: number, x2: number, y2: number) => {
    const bend = (x1 + x2) / 2;
    links.push(`M${x1} ${y1}C${bend} ${y1} ${bend} ${y2} ${x2} ${y2}`);
  };
  /** Each child is centred on its own share of the height, so nothing overlaps. */
  const grow = (children: readonly Branch[], edge: number, middle: number, side: 1 | -1) => {
    let y = middle - stack(children.map(treeHeight)) / 2;
    for (const child of children) {
      const h = treeHeight(child);
      const x = edge + side * GAP_X;
      const node = add(child, x, y + h / 2, side);
      link(edge, middle, x, y + h / 2);
      grow(child.children, x + side * node.w, y + h / 2, side);
      y += h + GAP_Y;
    }
  };

  const root = add({ id: "root", kind: "root", text: detail.title, start_ms: null, children: [] }, 0, 0, 1);
  grow(right, root.w, 0, 1);
  grow(left, 0, 0, -1);

  const x0 = Math.min(...nodes.map((n) => n.x)) - MARGIN;
  const y0 = Math.min(...nodes.map((n) => n.y)) - MARGIN;
  return {
    width: Math.max(...nodes.map((n) => n.x + n.w)) + MARGIN - x0,
    height: Math.max(...nodes.map((n) => n.y + n.h)) + MARGIN - y0,
    nodes: nodes.map((n) => ({ ...n, x: n.x - x0, y: n.y - y0 })),
    links: links.map((d) => d.replace(/([-\d.]+) ([-\d.]+)/g, (_, x: string, y: string) => `${Number(x) - x0} ${Number(y) - y0}`)),
  };
}
