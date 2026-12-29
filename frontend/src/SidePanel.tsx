import { createContext, useContext, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Icon } from "./icons";
import { store } from "./library/folderParts";
import { NARROW, useMedia } from "./useMedia";
import "./menu.css";

/** Où App place le panneau (entre le menu et l'écran) et le bouton qui le rouvre (barre du haut). */
export const PanelSlots = createContext<{ panel: HTMLElement | null; button: HTMLElement | null }>({ panel: null, button: null });

const MIN = 200;
const MAX = 620;
const STEP = 20;
/** Jamais plus de la moitié de la fenêtre (même limite dans menu.css). */
const clamp = (w: number) => Math.round(Math.max(MIN, Math.min(MAX, window.innerWidth / 2, w)));

/** Panneau d'un écran (dossiers, années, personnes) : largeur réglable, masquable, un tiroir en fenêtre étroite. Largeur
 * et masquage sont gardés écran par écran, sous `id`. */
export function SidePanel({ id, title, label, hint, width, onClick, children }: { id: string; title: string; label: string; hint: string; width: number; onClick?: () => void; children: React.ReactNode }) {
  const slots = useContext(PanelSlots);
  const narrow = useMedia(NARROW);
  const [w, setW] = useState(() => Number(store.get(`gal.panel.${id}.width`)) || width);
  const [hidden, setHidden] = useState(() => store.get(`gal.panel.${id}.hidden`) === "1");
  const [drawer, setDrawer] = useState(false);
  const panel = useRef<HTMLElement>(null);
  const body = useRef<HTMLDivElement>(null);
  const drag = useRef<{ x: number; w: number } | null>(null);
  const shown = narrow ? drawer : !hidden;

  const show = (on: boolean) => {
    if (narrow) return setDrawer(on);
    setHidden(!on);
    store.set(`gal.panel.${id}.hidden`, on ? "0" : "1");
  };
  const keep = (next: number) => {
    setW(clamp(next));
    store.set(`gal.panel.${id}.width`, String(clamp(next)));
  };
  /** La largeur qui montre les noms en entier : celle que le contenu prendrait sans contrainte. */
  const fit = () => {
    const el = panel.current;
    if (!el || !body.current) return;
    const bar = body.current.offsetWidth - body.current.clientWidth;
    const before = el.style.cssText;
    el.style.width = "max-content";
    el.style.maxWidth = "none";
    const natural = el.offsetWidth;
    el.style.cssText = before;
    keep(natural + bar + 2);
  };

  // tiroir : refermé une fois le dossier, l'année ou la personne choisis
  useEffect(() => {
    if (!drawer) return;
    const close = (e: Event) => (!(e instanceof KeyboardEvent) || e.key === "Escape") && setDrawer(false);
    addEventListener("hashchange", close);
    addEventListener("keydown", close);
    return () => {
      removeEventListener("hashchange", close);
      removeEventListener("keydown", close);
    };
  }, [drawer]);

  return (
    <>
      {!shown &&
        slots.button &&
        createPortal(
          <button className="btn panel-open" onClick={() => show(true)} aria-expanded={false}>
            <Icon name="panel" />
            {title}
          </button>,
          slots.button,
        )}
      {shown &&
        slots.panel &&
        createPortal(
          <>
            {narrow && <button className="drawer-backdrop" aria-label={hint} onClick={() => show(false)} />}
            <aside className="panel" aria-label={label} ref={panel} style={narrow ? undefined : { width: w }}>
              <div className="panel-head">
                {title}
                <button onClick={() => show(false)} aria-label={hint} title={hint}>
                  <Icon name="panel" />
                </button>
              </div>
              <div className="panel-body" ref={body} onClick={onClick}>{children}</div>
              {!narrow && (
                <div
                  className="panel-grip"
                  role="separator"
                  tabIndex={0}
                  aria-orientation="vertical"
                  aria-label="Largeur du panneau : flèches gauche et droite, Entrée pour voir les noms en entier"
                  aria-valuenow={w}
                  aria-valuemin={MIN}
                  aria-valuemax={MAX}
                  title="Glisser pour élargir, double-clic pour voir les noms en entier"
                  onMouseDown={(e) => e.preventDefault()} // ni sélection de texte, ni glisser de cette sélection
                  onDoubleClick={fit}
                  onKeyDown={(e) => {
                    if (e.key === "ArrowLeft") keep(w - STEP);
                    else if (e.key === "ArrowRight") keep(w + STEP);
                    else if (e.key === "Enter") fit();
                    else return;
                    e.preventDefault();
                  }}
                  onPointerDown={(e) => {
                    if (e.button !== 0) return;
                    e.currentTarget.setPointerCapture(e.pointerId);
                    drag.current = { x: e.clientX, w: panel.current?.offsetWidth ?? w };
                  }}
                  onPointerMove={(e) => drag.current && setW(clamp(drag.current.w + e.clientX - drag.current.x))}
                  onPointerUp={(e) => {
                    if (drag.current && e.clientX !== drag.current.x) keep(drag.current.w + e.clientX - drag.current.x);
                    drag.current = null;
                  }}
                  onPointerCancel={() => (drag.current = null)}
                />
              )}
            </aside>
          </>,
          slots.panel,
        )}
    </>
  );
}
