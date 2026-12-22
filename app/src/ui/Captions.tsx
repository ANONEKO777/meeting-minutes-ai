import { memo } from "react";
import type { LiveCaption } from "../api/types";
import { clock } from "../logic/format";
import { cx } from "./kit";

const SIDE = { mic: "我方", system: "對方", mix: "" } as const;

const Row = memo(function Row({ caption: c, onJump }: { readonly caption: LiveCaption; readonly onJump: ((ms: number) => void) | undefined }) {
  const words = (
    <>
      <span className={`side side-${c.track}`}>{SIDE[c.track]}</span>
      <span className="said">{c.text}</span>
    </>
  );
  return (
    <li className={cx("caption", !c.final && "draft")}>
      <span className="time">{clock(c.start_ms)}</span>
      {onJump ? (
        <button type="button" className="as-text caption-words" onClick={() => onJump(c.start_ms)}>
          {words}
        </button>
      ) : (
        <span className="caption-words">{words}</span>
      )}
    </li>
  );
});

/** Live captions. They can be pressed once there is sound to jump to, which is what `onJump` says. */
export function Captions({ list, onJump }: { readonly list: readonly LiveCaption[]; readonly onJump?: (ms: number) => void }) {
  return (
    <ol className="captions" data-testid="captions">
      {list.map((c) => (
        <Row key={c.id} caption={c} onJump={onJump} />
      ))}
    </ol>
  );
}
