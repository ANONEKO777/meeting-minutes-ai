(() => {
  if (!("__TAURI_INTERNALS__" in window)) return "no app page";
  const ID = "confirm-close-while-recording";
  if (document.getElementById(ID)) return "asked";

  const make = (tag, text, style) => {
    const element = document.createElement(tag);
    element.textContent = text;
    Object.assign(element.style, style);
    return element;
  };
  const button = { font: "inherit", padding: "8px 16px", borderRadius: "6px", cursor: "pointer", border: "1px solid GrayText" };

  const dialog = make("dialog", "", {
    font: "16px/1.6 system-ui, sans-serif",
    maxWidth: "26em",
    padding: "24px",
    border: "1px solid GrayText",
    borderRadius: "12px",
    background: "Canvas",
    color: "CanvasText",
  });
  dialog.id = ID;
  const title = make("h2", "正在錄音", { font: "inherit", fontWeight: "600", fontSize: "18px", margin: "0 0 8px" });
  title.id = `${ID}-title`;
  dialog.setAttribute("aria-labelledby", title.id);
  const text = make("p", "要停止錄音並關閉視窗嗎？已經錄到的內容會保留在這台電腦上。", { margin: "0 0 20px" });
  text.setAttribute("role", "status");
  const row = make("div", "", { display: "flex", gap: "12px", justifyContent: "flex-end" });
  const stay = make("button", "繼續錄音", button);
  const close = make("button", "停止並關閉", { ...button, background: "#b3261e", borderColor: "#b3261e", color: "#fff" });

  let saving = false;
  stay.onclick = () => dialog.close();
  dialog.oncancel = (event) => {
    if (saving) event.preventDefault();
  };
  dialog.onclose = () => dialog.remove();
  close.onclick = async () => {
    saving = stay.disabled = close.disabled = true;
    text.textContent = "正在儲存錄音…";
    try {
      await window.__TAURI_INTERNALS__.invoke("stop_and_close");
    } catch (failure) {
      title.textContent = "錄音沒有正常結束";
      text.textContent = `${failure?.message ?? failure}\n已經錄到的內容還在這台電腦上。`;
      text.style.whiteSpace = "pre-line";
      close.textContent = "關閉視窗";
      stay.textContent = "先不要關閉";
      saving = stay.disabled = close.disabled = false;
    }
  };

  row.append(stay, close);
  dialog.append(title, text, row);
  document.body.append(dialog);
  dialog.showModal();
  stay.focus();
  return "asked";
})();
