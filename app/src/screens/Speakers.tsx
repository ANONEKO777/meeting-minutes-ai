import { useMemo, useState } from "react";
import { MoreHorizontal } from "lucide-react";
import type { Speaker, SpeakerId, Transcript } from "../api/types";
import { percent, slotOf, speakerName } from "../logic/format";
import { speakerShares } from "../logic/stats";
import { Button, Dialog, Editable, IconButton, openMenu } from "../ui/kit";

/** Everybody who speaks, beside the transcript. Pressing a name changes it everywhere. */
export function Speakers(props: {
  readonly transcript: Transcript;
  readonly locked: boolean;
  readonly onRename: (id: SpeakerId, name: string) => void;
  readonly onMerge: (from: SpeakerId, into: SpeakerId) => void;
}) {
  const { transcript, locked } = props;
  const { speakers } = transcript;
  const shares = useMemo(() => new Map(speakerShares(transcript).map((s) => [s.speaker_id, s.share])), [transcript]);
  const [merging, setMerging] = useState<{ readonly from: Speaker; readonly into: Speaker } | null>(null);
  const unnamed = speakers.some((s) => s.name === null);
  return (
    <aside className="speakers" aria-label="說話者">
      <h2>說話者</h2>
      {unnamed && !locked && <p className="hint">按名稱就能改成真名，整份紀錄會一起改。</p>}
      <ul>
        {speakers.map((s) => (
          <li key={s.id} className={`dot-${slotOf(speakers, s.id)}`} data-testid={`speaker-${s.id}`}>
            <Editable label="說話者名稱" value={s.name ?? ""} placeholder={s.label} locked={locked} onSave={(name) => props.onRename(s.id, name)} />
            <span className="quiet">{percent(shares.get(s.id) ?? 0)}</span>
            <IconButton
              label={`${speakerName(s)}和另一個人是同一人`}
              disabled={locked || speakers.length < 2}
              onClick={(e) =>
                openMenu(e.currentTarget, `合併 ${speakerName(s)}`, [
                  { heading: `「${speakerName(s)}」和誰是同一個人？` },
                  ...speakers.filter((o) => o.id !== s.id).map((o) => ({ label: speakerName(o), run: () => setMerging({ from: s, into: o }) })),
                ])
              }
            >
              <MoreHorizontal size={16} />
            </IconButton>
          </li>
        ))}
      </ul>
      {merging && (
        <Dialog
          title={`把「${speakerName(merging.from)}」併入「${speakerName(merging.into)}」？`}
          onClose={() => setMerging(null)}
          footer={
            <>
              <Button onClick={() => setMerging(null)}>取消</Button>
              <Button
                look="main"
                type="submit"
                data-testid="confirm-merge"
                onClick={() => {
                  props.onMerge(merging.from.id, merging.into.id);
                  setMerging(null);
                }}
              >
                合併
              </Button>
            </>
          }
        >
          <p>
            「{speakerName(merging.from)}」說的 {transcript.utterances.filter((u) => u.speaker_id === merging.from.id).length} 句都會變成「{speakerName(merging.into)}」說的。合併後不能拆開，只能一句一句改。
          </p>
        </Dialog>
      )}
    </aside>
  );
}
