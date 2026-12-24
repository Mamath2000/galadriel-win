import { useEffect, useRef, useState } from "react";
import type { Point } from "./api";
import { clamp, FULL, frameView, fromView, insideImage, isFull, orderCorners, rotateView, toFrame, toView, viewSize, type Frame } from "./crop";

const LABELS = ["Coin haut gauche", "Coin haut droit", "Coin bas droit", "Coin bas gauche"];
const MIN = 0.03; // plus petit cadre, en part de l'image affichée
const TILT = (0.5 * Math.PI) / 180 / 100; // Maj + molette : 0,5° par cran (~100 px)

/** Image de l'original tournée à l'affichage, avec son cadre de recadrage.
 *
 * - libre : 4 coins déplaçables indépendamment (souris, doigt, flèches) ;
 * - `locked` : rectangle de proportion fixe (celle du cadre reçu), éventuellement incliné ; glisser l'intérieur le
 *   déplace, un coin le redimensionne depuis le coin opposé, la molette l'agrandit ou le réduit autour de son centre ;
 * - Maj + molette : fait tourner le cadre autour de son centre (redresse la photo à l'export), réduit au besoin pour
 *   rester dans l'image.
 *
 * Les coins restent dans le repère de l'original : tourner l'image ne les change pas. */
export function CropTool(p: {
  src: string;
  rotate: number;
  flip?: boolean; // miroir horizontal : effet d'affichage sur toute la zone (les coins restent ceux de l'original)
  bw: boolean;
  corners: Point[] | null;
  locked?: boolean;
  onChange?: (corners: Point[] | null) => void; // absent : image seule, sans cadre
  onSize?: (natural: [number, number]) => void;
  children?: React.ReactNode; // posé sur l'image affichée (visages)
}) {
  const stage = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const drag = useRef<{ from: Point; frame: Frame | null } | null>(null);
  const [room, setRoom] = useState<[number, number]>([0, 0]);
  const [loaded, setLoaded] = useState<{ src: string; size: [number, number] } | null>(null);
  const natural = loaded?.src === p.src ? loaded.size : null; // taille de l'image affichée, pas de la précédente

  useEffect(() => {
    const el = stage.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setRoom([e.contentRect.width, e.contentRect.height]));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  // Taille affichée : l'image tournée tient dans la place disponible.
  const [nw, nh] = natural ?? [4, 3];
  const size = viewSize([nw, nh], p.rotate); // pixels de l'image affichée (taille d'origine)
  const [dw, dh] = size;
  const scale = Math.min(room[0] / dw, room[1] / dh) || 0;
  const [bw, bh] = [dw * scale, dh * scale];
  const [iw, ih] = [nw * scale, nh * scale];

  const corners = p.corners ?? FULL;
  const view = corners.map((c) => toView(c, p.rotate));
  const frame = p.locked ? toFrame(view, size) : null;
  const pts = view.map(([u, v]) => `${u * 100},${v * 100}`).join(" ");
  // Poignées : coins de l'original affichés (libre), ou coins HG HD BD BG du cadre fixe.
  const handles: Point[] = frame ? frameView(frame, size) : view;
  const editable = !!p.onChange;

  /** Coins affichés → coins de l'original, dans l'ordre HG HD BD BG ; image entière = null. */
  const emitView = (v: Point[]) => {
    const cs = orderCorners(v.map((pt) => fromView([clamp(pt[0]), clamp(pt[1])], p.rotate)));
    p.onChange?.(isFull(cs) ? null : cs);
  };
  const setPoint = (i: number, [u, v]: Point) => emit(corners.map((c, k) => (k === i ? fromView([clamp(u), clamp(v)], p.rotate) : c)));
  const emit = (cs: Point[]) => p.onChange?.(isFull(cs) ? null : cs);

  /** Va de `from` vers `to` aussi loin que possible sans sortir de l'image (le cadre glisse le long d'un bord). */
  const reach = (from: Frame, to: Frame): Frame => {
    const mix = (t: number): Frame => ({
      cx: from.cx + (to.cx - from.cx) * t,
      cy: from.cy + (to.cy - from.cy) * t,
      w: from.w + (to.w - from.w) * t,
      h: from.h + (to.h - from.h) * t,
      a: to.a,
    });
    if (insideImage(frameView(to, size))) return to;
    let [lo, hi] = [0, 1];
    for (let n = 0; n < 18; n++) {
      const t = (lo + hi) / 2;
      if (insideImage(frameView(mix(t), size))) lo = t;
      else hi = t;
    }
    return mix(lo);
  };
  const setFrame = (f: Frame) => emitView(frameView(f, size));

  /** Cadre fixe déplacé de (dx, dy) en part de l'image : d'abord en largeur, puis en hauteur (glisse le long des bords). */
  const moveFrame = (from: Frame, dx: number, dy: number) => {
    const x = reach(from, { ...from, cx: from.cx + dx * dw });
    setFrame(reach(x, { ...x, cy: x.cy + dy * dh }));
  };

  /** Cadre fixe redimensionné : le coin `i` va vers `pt`, le coin opposé ne bouge pas, la proportion est gardée. */
  const resize = (f: Frame, i: number, [u, v]: Point) => {
    const corner = frameView(f, size).map(([x, y]) => [x * dw, y * dh]);
    const [ax, ay] = corner[(i + 2) % 4];
    const [c, s2] = [Math.cos(f.a), Math.sin(f.a)];
    const su = i === 1 || i === 2 ? 1 : -1;
    const sv = i >= 2 ? 1 : -1;
    const [px, py] = [u * dw - ax, v * dh - ay];
    const du = Math.max(0, (px * c + py * s2) * su);
    const dv = Math.max(0, (-px * s2 + py * c) * sv);
    const ratio = f.w / (f.h || 1);
    const w = Math.max(du, dv * ratio, MIN * Math.min(dw, dh));
    const h = w / ratio;
    const to: Frame = { cx: ax + (c * su * w - s2 * sv * h) / 2, cy: ay + (s2 * su * w + c * sv * h) / 2, w, h, a: f.a };
    setFrame(reach(f, to));
  };

  /** Molette : agrandir / réduire le cadre fixe ; avec Maj : faire tourner le cadre (fixe ou libre). */
  const wheel = (e: WheelEvent) => {
    if (!p.onChange || !natural) return;
    const raw = e.deltaY || e.deltaX; // Maj + molette : certains navigateurs passent en défilement horizontal
    const px = clamp(e.deltaMode === 1 ? raw * 33 : e.deltaMode === 2 ? raw * 400 : raw, -300, 300);
    if (e.shiftKey) {
      e.preventDefault();
      emitView(rotateView(view, (p.flip ? -px : px) * TILT, size)); // même sens à l'écran, retournée ou non
    } else if (frame) {
      e.preventDefault();
      // Pas fin : 1,5 % par cran de molette (~100 px), proportionnel au défilement d'un pavé tactile.
      const k = Math.exp(-px * 0.00015);
      if (Math.min(frame.w * k / dw, frame.h * k / dh) < MIN) return;
      setFrame(reach(frame, { ...frame, w: frame.w * k, h: frame.h * k }));
    }
  };
  const onWheel = useRef(wheel);
  onWheel.current = wheel;
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const on = (e: WheelEvent) => onWheel.current(e);
    el.addEventListener("wheel", on, { passive: false }); // passif par défaut : la page défilerait
    return () => el.removeEventListener("wheel", on);
  }, []);

  const at = (e: React.PointerEvent): Point => {
    const r = box.current!.getBoundingClientRect();
    const u = clamp((e.clientX - r.left) / r.width);
    return [p.flip ? 1 - u : u, clamp((e.clientY - r.top) / r.height)]; // zone retournée : gauche et droite inversées
  };
  const grab = (e: React.PointerEvent<HTMLElement>) => {
    e.currentTarget.setPointerCapture(e.pointerId);
    e.preventDefault();
    drag.current = { from: at(e), frame };
  };
  const handleMove = (i: number) => (e: React.PointerEvent<HTMLElement>) => {
    if (!e.currentTarget.hasPointerCapture(e.pointerId) || !box.current) return;
    if (frame) resize(frame, i, at(e));
    else setPoint(i, at(e));
  };
  const bodyMove = (e: React.PointerEvent<HTMLElement>) => {
    const d = drag.current;
    if (!e.currentTarget.hasPointerCapture(e.pointerId) || !box.current || !d?.frame) return;
    const [u, v] = at(e);
    moveFrame(d.frame, u - d.from[0], v - d.from[1]);
  };
  const arrow = (e: React.KeyboardEvent): Point | null => {
    const step = e.shiftKey ? 0.02 : 0.004;
    const x = p.flip ? -step : step; // zone retournée : la flèche droite va vers la droite de l'écran
    const d: Record<string, Point> = { ArrowLeft: [-x, 0], ArrowRight: [x, 0], ArrowUp: [0, -step], ArrowDown: [0, step] };
    const delta = d[e.key];
    if (!delta) return null;
    e.preventDefault();
    e.stopPropagation(); // les flèches ne changent pas de photo quand le cadre a le focus
    return delta;
  };
  const handleKey = (i: number) => (e: React.KeyboardEvent) => {
    const d = arrow(e);
    if (!d) return;
    const [u, v] = handles[i];
    if (frame) resize(frame, i, [u + d[0], v + d[1]]);
    else setPoint(i, [u + d[0], v + d[1]]);
  };

  return (
    <div className="at-stage" ref={stage}>
      <div
        className="at-crop"
        ref={box}
        style={{ width: bw, height: bh, visibility: natural ? "visible" : "hidden", transform: p.flip ? "scaleX(-1)" : undefined }}
      >
        <img
          key={p.src}
          src={p.src}
          alt=""
          draggable={false}
          onLoad={(e) => {
            const size: [number, number] = [e.currentTarget.naturalWidth, e.currentTarget.naturalHeight];
            setLoaded({ src: p.src, size });
            p.onSize?.(size);
          }}
          style={{
            width: iw,
            height: ih,
            left: (bw - iw) / 2,
            top: (bh - ih) / 2,
            transform: `rotate(${p.rotate}deg)`,
            filter: p.bw ? "grayscale(1)" : undefined,
          }}
        />
        {editable && (
          <>
            <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">
              {p.corners && <path d={`M0,0H100V100H0Z M${pts.split(" ").join(" L")}Z`} fillRule="evenodd" className="mask" />}
              <polygon points={pts} />
            </svg>
            {frame && (
              <div
                className="at-frame"
                role="button"
                tabIndex={0}
                aria-label="Cadre : glisser ou flèches pour le déplacer"
                style={{
                  left: `${(frame!.cx / dw) * 100}%`,
                  top: `${(frame!.cy / dh) * 100}%`,
                  width: `${(frame!.w / dw) * 100}%`,
                  height: `${(frame!.h / dh) * 100}%`,
                  transform: `translate(-50%, -50%) rotate(${frame!.a}rad)`,
                }}
                onPointerDown={grab}
                onPointerMove={bodyMove}
                onKeyDown={(e) => {
                  const d = arrow(e);
                  if (d && frame) moveFrame(frame, d[0], d[1]);
                }}
              />
            )}
            {handles.map(([u, v], i) => (
              <button
                key={i}
                className="at-handle"
                aria-label={`${LABELS[i]} (flèches pour ${p.locked ? "redimensionner" : "déplacer"})`}
                style={{ left: `${u * 100}%`, top: `${v * 100}%` }}
                onPointerDown={grab}
                onPointerMove={handleMove(i)}
                onKeyDown={handleKey(i)}
              />
            ))}
          </>
        )}
        {p.children}
      </div>
      {!natural && <div className="at-loading">Chargement…</div>}
    </div>
  );
}
