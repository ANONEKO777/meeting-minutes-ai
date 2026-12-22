/** Turns the mind map on the screen into a file that other programs can open. */

const COPIED = ["fill", "stroke", "stroke-width", "font-family", "font-size", "font-weight"] as const;
const SCALE = 2;
/** WebKit and older graphics drivers refuse larger canvases without an error. */
const MAX_SIDE = 8192;
const MAX_AREA = 16_777_216;

/**
 * The look comes from the page's style sheet, which other programs do not have, so each shape gets its values as
 * attributes. Office and Inkscape read those, and they read neither CSS variables nor every style sheet.
 */
export function toSvgFile(source: SVGSVGElement): string {
  const { width, height } = source.viewBox.baseVal;
  // A file is mostly read on white paper, so it has the light colours also when the window is dark.
  const root = document.documentElement;
  const theme = root.dataset["theme"];
  root.dataset["theme"] = "light";
  const copy = source.cloneNode(true) as SVGSVGElement;
  try {
    const from = source.querySelectorAll<SVGElement>("path, rect, text");
    const to = copy.querySelectorAll<SVGElement>("path, rect, text");
    from.forEach((el, i) => {
      const style = getComputedStyle(el);
      for (const name of COPIED) to[i]?.setAttribute(name, style.getPropertyValue(name));
    });
  } finally {
    if (theme === undefined) delete root.dataset["theme"];
    else root.dataset["theme"] = theme;
  }
  for (const el of [copy, ...copy.querySelectorAll("*")]) for (const name of ["class", "role", "tabindex", "data-testid"]) el.removeAttribute(name);
  copy.setAttribute("width", String(width));
  copy.setAttribute("height", String(height));
  const paper = document.createElementNS("http://www.w3.org/2000/svg", "rect");
  paper.setAttribute("width", String(width));
  paper.setAttribute("height", String(height));
  paper.setAttribute("fill", "#ffffff");
  copy.prepend(paper);
  return new XMLSerializer().serializeToString(copy);
}

export async function toPng(svg: string, width: number, height: number): Promise<Uint8Array> {
  const scale = Math.min(SCALE, MAX_SIDE / Math.max(width, height), Math.sqrt(MAX_AREA / (width * height)));
  const image = new Image();
  // A `data:` address keeps the canvas readable in WebKit, where a `blob:` one may not.
  await new Promise<void>((resolve, reject) => {
    image.onload = () => resolve();
    image.onerror = () => reject("畫不出心智圖的圖片。可以改匯出 SVG。");
    image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
  });
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  canvas.getContext("2d")?.drawImage(image, 0, 0, canvas.width, canvas.height);
  const blob = await new Promise<Blob | null>((resolve) => canvas.toBlob(resolve, "image/png"));
  if (!blob) throw "這張心智圖太大，存不成 PNG。可以改匯出 SVG。";
  return new Uint8Array(await blob.arrayBuffer());
}
