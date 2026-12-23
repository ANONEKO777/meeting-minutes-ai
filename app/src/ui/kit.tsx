import { type ComponentProps, type KeyboardEvent, type ReactNode, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { ArrowLeft, Check, X } from "lucide-react";
import { COMMAND_KEY, OS, hasCommandKey } from "../api/platform";
import { Store, useStore } from "../state/store";
import type { Toast } from "../state/app";

/**
 * True while an input method still composes. WebKit sends the Enter that accepts a candidate after the
 * composition has ended, and marks it only with key code 229.
 */
export const composing = (e: KeyboardEvent): boolean => e.nativeEvent.isComposing || e.keyCode === 229;

export const cx = (...names: readonly (string | false | null | undefined)[]): string => names.filter(Boolean).join(" ");

export function Button({ look = "plain", className, ...rest }: ComponentProps<"button"> & { readonly look?: "plain" | "main" | "record" | "quiet" | "danger" }) {
  return <button type="button" className={cx("btn", `btn-${look}`, className)} {...rest} />;
}

export function IconButton({ label, className, ...rest }: Omit<ComponentProps<"button">, "aria-label" | "title"> & { readonly label: string }) {
  return <button type="button" className={cx("icon-btn", className)} aria-label={label} title={label} {...rest} />;
}

export function Top({ title, back, children }: { readonly title: ReactNode; readonly back?: () => void; readonly children?: ReactNode }) {
  return (
    <header className="top">
      {back && (
        <IconButton label="回到會議清單" onClick={back} data-testid="back">
          <ArrowLeft size={18} />
        </IconButton>
      )}
      <div className="top-title">{title}</div>
      <div className="top-actions">{children}</div>
    </header>
  );
}

export function Progress({ value, label }: { readonly value: number; readonly label: string }) {
  const percent = Math.round(Math.min(1, Math.max(0, value)) * 100);
  return (
    <div className="progress" role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
      <span style={{ width: `${percent}%` }} />
    </div>
  );
}

export function Empty({ title, children }: { readonly title: string; readonly children?: ReactNode }) {
  return (
    <div className="empty">
      <h2>{title}</h2>
      {children}
    </div>
  );
}

export function Notice({ tone, children, action }: { readonly tone: "note" | "warn" | "bad"; readonly children: ReactNode; readonly action?: ReactNode }) {
  return (
    <div className={`notice notice-${tone}`} role={tone === "bad" ? "alert" : "status"}>
      <div>{children}</div>
      {action}
    </div>
  );
}

/** A modal window. Escape and the browser's own close both end in `onClose`. */
export function Dialog({ title, onClose, children, footer }: { readonly title: string; readonly onClose: () => void; readonly children: ReactNode; readonly footer: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  const id = useId();
  useEffect(() => {
    const dialog = ref.current;
    dialog?.showModal();
    return () => dialog?.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-labelledby={id}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
    >
      <form
        onSubmit={(e) => e.preventDefault()}
        onKeyDown={(e) => {
          if (e.key === "Enter" && composing(e)) e.preventDefault();
        }}
      >
        <h2 id={id}>{title}</h2>
        {children}
        <footer>{footer}</footer>
      </form>
    </dialog>
  );
}

export interface MenuItem {
  readonly label: string;
  readonly run: () => void;
  readonly icon?: ReactNode;
  readonly checked?: boolean;
  readonly danger?: boolean;
  readonly disabled?: boolean;
}
export type MenuEntry = MenuItem | { readonly heading: string } | "line";

interface OpenMenu {
  readonly anchor: HTMLElement;
  readonly label: string;
  readonly entries: readonly MenuEntry[];
}

const menu = new Store<OpenMenu | null>(null);
let closed: { readonly anchor: HTMLElement; readonly at: number } | null = null;

/** Opens the window's one menu under `anchor`. A press on the anchor of the open menu closes it. */
export function openMenu(anchor: HTMLElement, label: string, entries: readonly MenuEntry[]): void {
  // The press that lands here has already closed the menu, because it was outside of it.
  if (closed?.anchor === anchor && performance.now() - closed.at < 300) return;
  menu.set({ anchor, label, entries });
}

export function MenuHost() {
  const open = useStore(menu);
  return open && <MenuPopup key={open.label} {...open} />;
}

function MenuPopup({ anchor, label, entries }: OpenMenu) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.showPopover();
    const at = anchor.getBoundingClientRect();
    const { width, height } = el.getBoundingClientRect();
    const below = at.bottom + 4;
    el.style.left = `${Math.max(8, Math.min(at.left, window.innerWidth - width - 8))}px`;
    el.style.top = `${below + height + 8 <= window.innerHeight ? below : Math.max(8, at.top - height - 4)}px`;
    el.querySelector<HTMLElement>("button:not(:disabled)")?.focus();
    const onToggle = (e: Event) => {
      if (!(e instanceof ToggleEvent) || e.newState !== "closed") return;
      closed = { anchor, at: performance.now() };
      menu.set(null);
    };
    el.addEventListener("beforetoggle", onToggle);
    return () => el.removeEventListener("beforetoggle", onToggle);
  }, [anchor]);

  const shut = () => {
    ref.current?.hidePopover();
    anchor.focus();
    closed = null;
  };
  const onKeyDown = (e: KeyboardEvent) => {
    if (e.key === "Escape" || e.key === "Tab") {
      e.preventDefault();
      shut();
      return;
    }
    const items = [...(ref.current?.querySelectorAll<HTMLElement>("button:not(:disabled)") ?? [])];
    const now = items.findIndex((i) => i === document.activeElement);
    const next = { ArrowDown: now + 1, ArrowUp: now - 1, Home: 0, End: items.length - 1 }[e.key];
    if (next === undefined) return;
    e.preventDefault();
    items[(next + items.length) % items.length]?.focus();
  };
  return (
    <div ref={ref} popover="auto" role="menu" aria-label={label} className="menu" onKeyDown={onKeyDown}>
      {entries.map((entry, i) => {
        if (entry === "line") return <hr key={i} />;
        if ("heading" in entry) {
          return (
            <div key={i} className="menu-heading">
              {entry.heading}
            </div>
          );
        }
        return (
          <button
            key={i}
            type="button"
            role={entry.checked === undefined ? "menuitem" : "menuitemradio"}
            aria-checked={entry.checked}
            disabled={entry.disabled}
            className={cx(entry.danger && "danger")}
            onClick={() => {
              shut();
              entry.run();
            }}
          >
            <span className="menu-icon">{entry.checked ? <Check size={15} /> : entry.icon}</span>
            {entry.label}
          </button>
        );
      })}
    </div>
  );
}

/** What else can be done with the text while it is open. */
export interface EditorAction {
  readonly label: string;
  /** What to do first, shown while the action is not possible. */
  readonly hint: string;
  readonly icon: ReactNode;
  /** The action for the text and the place of the cursor, or null where it is not possible. */
  readonly at: (text: string, caret: number) => (() => void) | null;
}

/** What can be done with the whole text while it is open, wherever the cursor is. */
export interface TextAction {
  readonly label: string;
  readonly icon: ReactNode;
  readonly run: (text: string) => void;
}

/**
 * A text box as tall as its text. Enter saves, Escape puts the old text back, and leaving it saves.
 * `action` runs with the command key and Enter, or with its button, and takes the place of saving. So does `also`.
 */
export function TextEditor(props: {
  readonly value: string;
  readonly label: string;
  readonly placeholder?: string;
  readonly onSave: (text: string) => void;
  readonly onClose: () => void;
  readonly action?: EditorAction;
  readonly also?: TextAction | null;
}) {
  const { action, also } = props;
  const [text, setText] = useState(props.value);
  const [caret, setCaret] = useState(props.value.length);
  const box = useRef<HTMLTextAreaElement>(null);
  const done = useRef(false);
  const finish = (save: boolean) => {
    if (done.current) return;
    done.current = true;
    const next = text.trim();
    if (save && next !== props.value.trim()) props.onSave(next);
    props.onClose();
  };
  const act = (run: (() => void) | null | undefined) => {
    if (done.current || !run) return;
    done.current = true;
    run();
    props.onClose();
  };
  const atCursor = () => act(action?.at(text, box.current?.selectionStart ?? 0));
  const possible = action?.at(text, caret) != null;
  return (
    <>
      <span className="grow" data-text={`${text} `}>
        <textarea
          ref={box}
          rows={1}
          autoFocus
          aria-label={props.label}
          placeholder={props.placeholder}
          value={text}
          onFocus={(e) => e.target.setSelectionRange(text.length, text.length)}
          onChange={(e) => setText(e.target.value.replace(/\n/g, " "))}
          onSelect={(e) => setCaret(e.currentTarget.selectionStart)}
          onBlur={() => finish(true)}
          onKeyDown={(e) => {
            e.stopPropagation();
            if (composing(e)) return;
            if (e.key === "Enter" || e.key === "Escape") {
              e.preventDefault();
              if (action && e.key === "Enter" && hasCommandKey(e)) atCursor();
              else finish(e.key === "Enter");
            }
          }}
        />
      </span>
      {action && (
        // A press must not take the focus, because that would end the writing. `disabled` would let it through to the row.
        <div className="editor-action" onMouseDown={(e) => e.preventDefault()}>
          <Button aria-disabled={!possible} onClick={atCursor}>
            {action.icon}
            {action.label}
            <kbd>{COMMAND_KEY[OS]}Enter</kbd>
          </Button>
          {also && (
            <Button onClick={() => act(() => also.run(text))}>
              {also.icon}
              {also.label}
            </Button>
          )}
          {!possible && <span className="hint">{action.hint}</span>}
        </div>
      )}
    </>
  );
}

/** Text that turns into a `TextEditor` when it is pressed. */
export function Editable(props: {
  readonly value: string;
  readonly label: string;
  readonly placeholder?: string;
  readonly locked?: boolean;
  readonly className?: string;
  readonly onSave: (text: string) => void;
}) {
  const [editing, setEditing] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const wasEditing = useRef(false);
  useEffect(() => {
    if (wasEditing.current && !editing && document.activeElement === document.body) button.current?.focus();
    wasEditing.current = editing;
  }, [editing]);
  if (editing) {
    return (
      <span className={cx("editable", props.className)}>
        <TextEditor value={props.value} label={props.label} placeholder={props.placeholder} onSave={props.onSave} onClose={() => setEditing(false)} />
      </span>
    );
  }
  return (
    <button
      ref={button}
      type="button"
      className={cx("editable", "as-text", props.value === "" && "blank", props.className)}
      disabled={props.locked}
      title={props.locked ? undefined : "按一下修改"}
      aria-label={`${props.label}：${props.value || (props.placeholder ?? "")}`}
      onClick={() => setEditing(true)}
    >
      {props.value || props.placeholder}
    </button>
  );
}

const TOAST_MS = 6000;

export function ToastHost({ toast, onClose }: { readonly toast: (Toast & { readonly key: number }) | null; readonly onClose: () => void }) {
  const key = toast?.key;
  const bad = toast?.tone === "bad";
  const stays = bad || toast?.stays === true;
  useEffect(() => {
    if (key === undefined || stays) return;
    const timer = window.setTimeout(onClose, TOAST_MS);
    return () => window.clearTimeout(timer);
  }, [key, stays, onClose]);
  return (
    <div className="toasts" role={bad ? "alert" : "status"}>
      {toast && (
        <div className={`toast toast-${toast.tone}`} key={toast.key}>
          <span>{toast.text}</span>
          {toast.action && (
            <button
              type="button"
              className="toast-action"
              onClick={() => {
                toast.action?.run();
                onClose();
              }}
            >
              {toast.action.label}
            </button>
          )}
          <IconButton label="關閉訊息" onClick={onClose}>
            <X size={15} />
          </IconButton>
        </div>
      )}
    </div>
  );
}

/** Copies text. The clipboard API is missing where the page does not count as secure, as in some web views. */
export async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
  } catch {
    const box = document.createElement("textarea");
    box.value = text;
    box.style.position = "fixed";
    document.body.append(box);
    box.select();
    const copied = document.execCommand("copy");
    box.remove();
    if (!copied) throw "沒辦法複製，請自己選取文字後複製。";
  }
}
