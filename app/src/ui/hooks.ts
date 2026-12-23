import { type RefObject, useCallback, useEffect, useRef, useState } from "react";

/** `Date.now()`, renewed twice a second while `on`. */
export function useNow(on: boolean): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!on) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(timer);
  }, [on]);
  return now;
}

export type Loaded<T> = { readonly kind: "loading" } | { readonly kind: "failed"; readonly error: unknown } | { readonly kind: "loaded"; readonly value: T };

/** Whether the list stays at its newest line. It stops when the person scrolls up and starts again at the end. */
export function useStickToEnd(ref: RefObject<HTMLElement | null>, content: unknown) {
  const [stuck, setStuck] = useState(true);
  const last = useRef(0);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const onScroll = () => {
      const fromEnd = el.scrollHeight - el.clientHeight - el.scrollTop;
      if (fromEnd < 32) setStuck(true);
      else if (el.scrollTop < last.current - 2) setStuck(false);
      last.current = el.scrollTop;
    };
    el.addEventListener("scroll", onScroll, { passive: true });
    return () => el.removeEventListener("scroll", onScroll);
  }, [ref]);
  useEffect(() => {
    const el = ref.current;
    if (!el || !stuck) return;
    // The browser reports a scroll one frame late, so the person may have scrolled up already.
    if (el.scrollTop < last.current - 2 && el.scrollHeight - el.clientHeight - el.scrollTop >= 32) {
      setStuck(false);
      return;
    }
    el.scrollTop = el.scrollHeight;
    last.current = el.scrollTop;
  }, [ref, content, stuck]);
  return { stuck, toEnd: useCallback(() => setStuck(true), []) };
}
