import type { Api } from "../api/client";
import { Store } from "./store";

/** The person's list of names. The backend tidies it and is the only one who knows its limits. */
export class Names {
  /** Null until it is read. */
  readonly list = new Store<readonly string[] | null>(null);
  private api: Api | null = null;
  private last: Promise<unknown> = Promise.resolve();

  async use(api: Api): Promise<void> {
    this.api = api;
    this.list.set(await api.terms());
  }

  /** Changes come one after the other and each starts from what is kept, so none loses another's. Throws when the list is refused. */
  change(edit: (kept: readonly string[]) => readonly string[]): Promise<void> {
    const next = this.last.then(async () => {
      if (!this.api) return;
      this.list.set(await this.api.saveTerms(edit(await this.api.terms())));
    });
    this.last = next.catch(() => undefined);
    return next;
  }

  add = (name: string): Promise<void> => this.change((kept) => [...kept, name]);
  remove = (name: string): Promise<void> => this.change((kept) => kept.filter((n) => n !== name));
}
