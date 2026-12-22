import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { Download, Maximize, ZoomIn, ZoomOut } from "lucide-react";
import { saveFileAs } from "../api/shell";
import type { MeetingDetail } from "../api/types";
import { clock, fileName } from "../logic/format";
import { type MapNode, layoutMindMap } from "../logic/mindmap";
import { useApp } from "../state/app";
import { Button, IconButton } from "../ui/kit";
import { toPng, toSvgFile } from "../ui/svgFile";

const PAD_X = 10;
const LINE = 18;
const BASELINE = 19;

export function MindMapTab({ detail }: { readonly detail: MeetingDetail }) {
  const { player, toast, fail } = useApp();
  const [points, setPoints] = useState(true);
  const [zoom, setZoom] = useState<number | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const svg = useRef<SVGSVGElement>(null);
  const { title } = detail.meeting;
  const map = useMemo(() => layoutMindMap({ title, transcript: detail.transcript, minutes: detail.minutes }, points), [title, detail.transcript, detail.minutes, points]);
  const [fit, setFit] = useState(1);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const measure = () => setFit(Math.min(1, el.clientWidth / map.width, el.clientHeight / map.height));
    measure();
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => watch.disconnect();
  }, [map]);
  /** Small text is worse than a scroll bar, so the first view stops shrinking at a readable size. */
  const scale = zoom ?? Math.max(0.7, fit);

  useLayoutEffect(() => {
    const el = box.current;
    if (el) el.scrollTo((el.scrollWidth - el.clientWidth) / 2, (el.scrollHeight - el.clientHeight) / 2);
  }, [map, fit]);

  const save = async (kind: "svg" | "png") => {
    if (!svg.current) return;
    try {
      const file = toSvgFile(svg.current);
      const bytes = kind === "svg" ? new TextEncoder().encode(file) : await toPng(file, map.width, map.height);
      if (await saveFileAs(fileName(`${title} 心智圖`, kind), bytes)) toast({ text: "已經匯出心智圖。", tone: "note" });
    } catch (e) {
      fail(e);
    }
  };
  const jump = (n: MapNode) => n.start_ms !== null && player.play(n.start_ms);
  return (
    <div className="map">
      <div className="map-tools">
        <label className="check">
          <input type="checkbox" checked={points} onChange={(e) => setPoints(e.target.checked)} />
          顯示討論重點
        </label>
        <IconButton label="縮小" onClick={() => setZoom(Math.max(0.25, scale / 1.25))}>
          <ZoomOut size={17} />
        </IconButton>
        <span className="zoom">{Math.round(scale * 100)}%</span>
        <IconButton label="放大" onClick={() => setZoom(Math.min(2.5, scale * 1.25))}>
          <ZoomIn size={17} />
        </IconButton>
        <IconButton label="看全圖" onClick={() => setZoom(fit)}>
          <Maximize size={16} />
        </IconButton>
        <span className="gap" />
        <Button onClick={() => void save("svg")} data-testid="map-svg">
          <Download size={15} />
          SVG
        </Button>
        <Button onClick={() => void save("png")} data-testid="map-png">
          <Download size={15} />
          PNG
        </Button>
      </div>
      <div className="map-box" ref={box} tabIndex={0} aria-label="心智圖">
        <svg ref={svg} className="mindmap" viewBox={`0 0 ${map.width} ${map.height}`} width={map.width * scale} height={map.height * scale} xmlns="http://www.w3.org/2000/svg">
          {map.links.map((d, i) => (
            <path key={i} className="mm-link" d={d} />
          ))}
          {map.nodes.map((n) => (
            <g
              key={n.id}
              className={`mm-node mm-${n.kind}`}
              transform={`translate(${n.x} ${n.y})`}
              data-testid={`node-${n.id}`}
              {...(n.start_ms === null
                ? {}
                : {
                    role: "button",
                    tabIndex: 0,
                    onClick: () => jump(n),
                    onKeyDown: (e: { key: string; preventDefault: () => void }) => {
                      if (e.key !== "Enter" && e.key !== " ") return;
                      e.preventDefault();
                      jump(n);
                    },
                  })}
            >
              <title>{n.start_ms === null ? n.full : `${n.full}（${clock(n.start_ms)}，按一下播放）`}</title>
              <rect width={n.w} height={n.h} rx={n.kind === "root" ? 8 : 4} />
              {n.lines.map((line, i) => (
                <text key={i} x={PAD_X} y={BASELINE + i * LINE}>
                  {line}
                </text>
              ))}
            </g>
          ))}
        </svg>
      </div>
    </div>
  );
}
