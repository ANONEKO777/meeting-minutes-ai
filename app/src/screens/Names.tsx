import { useState } from "react";
import { useApp } from "../state/app";
import { useStore } from "../state/store";
import { Button } from "../ui/kit";

/** The list of names, and what this computer does with it. */
export function useNames() {
  const { names, setup, toast, fail } = useApp();
  const list = useStore(names.list);
  const told = setup?.profile.uses_terms ?? false;
  const add = (name: string) => {
    const effect = told ? "下一次錄音的字幕和下一場整理的會議開始使用。" : "這台電腦的模型不會參考它，所以還是可能聽錯。";
    void names.add(name).then(() => toast({ text: `已把「${name}」加進詞彙表。${effect}`, tone: "note" }), fail);
  };
  return { list, told, add };
}

const asText = (list: readonly string[]) => list.join("\n");

export function NameList() {
  const { names, online, fail } = useApp();
  const { list, told } = useNames();
  /** What is in the box while it differs from the kept list. */
  const [typed, setTyped] = useState<string | null>(null);
  if (!list) return <p className="quiet">正在讀取詞彙表…</p>;

  const changed = typed !== null && typed !== asText(list);
  const save = async () => {
    if (!changed) return;
    try {
      await names.change(() => [typed]);
      setTyped((now) => (now === typed ? null : now));
    } catch (e) {
      fail(e);
    }
  };
  return (
    <>
      <p>把常出現的人名、專案、產品和公司名稱寫在這裡。{told ? "字幕、逐字稿和會議紀錄會比較不容易寫錯。" : "這台電腦用的辨識模型（Whisper）不會參考詞彙表，所以名字還是可能聽錯。聽對的時候，會統一用你在這裡的寫法，例如「于」不會寫成「於」。"}</p>
      <textarea
        className="names"
        aria-label="詞彙表"
        aria-describedby="names-hint"
        rows={8}
        spellCheck={false}
        disabled={!online}
        placeholder={"王小明\n青鳥計畫\nKubernetes"}
        value={typed ?? asText(list)}
        onChange={(e) => setTyped(e.target.value)}
        onBlur={() => void save()}
        data-testid="names"
      />
      <div className="names-foot">
        <Button disabled={!changed || !online} onClick={() => void save()} data-testid="save-names">
          儲存
        </Button>
        <span className="quiet" role="status" data-testid="names-state">
          {changed ? "還沒儲存" : list.length === 0 ? "還沒有詞" : `已儲存 ${list.length} 個詞`}
        </span>
      </div>
      <p className="hint" id="names-hint">
        一行一個，或用逗號、頓號分開，可以整份貼上。{told && "寫常出現的就好，太多反而會比較不準。"}下一次錄音的字幕和下一場整理的會議開始使用，已經整理好的會議不會變。
        {told && "想讓舊的會議也用新的詞彙表，請打開那場會議，在右上角的「⋯」選「用詞彙表重新辨識」。"}
      </p>
    </>
  );
}
