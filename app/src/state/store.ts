import { useSyncExternalStore } from "react";

/** A value that lives outside React and tells its readers when it changes. */
export class Store<T> {
  private readonly readers = new Set<() => void>();
  constructor(private value: T) {}
  get = (): T => this.value;
  set(next: T): void {
    if (Object.is(next, this.value)) return;
    this.value = next;
    for (const tell of [...this.readers]) tell();
  }
  subscribe = (tell: () => void): (() => void) => {
    this.readers.add(tell);
    return () => this.readers.delete(tell);
  };
}

export const useStore = <T>(store: Store<T>): T => useSyncExternalStore(store.subscribe, store.get);
/** Renders again only when what `pick` returns is another value. `pick` must return a primitive or a kept object. */
export const useStorePart = <T, P>(store: Store<T>, pick: (value: T) => P): P => useSyncExternalStore(store.subscribe, () => pick(store.get()));
