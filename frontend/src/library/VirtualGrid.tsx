import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

/** Premier rendu, avant la mesure : de quoi remplir l'écran et lire la grille calculée par le CSS. */
const PROBE = 60;
/** Rangées gardées au-dessus et au-dessous de l'écran. */
const OVERSCAN = 4;

interface Metrics {
  cols: number;
  stride: number; // hauteur d'une rangée, intervalle compris
}

/** Grille à fenêtrage : seules les rangées proches de l'écran existent dans la page, le reste est un espace vide de la
 * bonne hauteur. À 50 000 photos la page garde quelques dizaines de cases, pas 50 000.
 *
 * La mise en page reste celle du CSS (`.grid` : colonnes et hauteur de rangée) : le nombre de colonnes et la hauteur d'une
 * rangée sont **lus** dans la grille calculée, jamais recalculés ici, pour que le visuel reste celui de la grille
 * d'origine. Le défilement est celui de la page, ou d'un panneau qui contient la grille.
 *
 * Limite connue : une case hors de l'écran n'existe pas, donc la navigation au clavier (Tab) ne la rejoint pas avant
 * qu'on y défile.
 */
export function VirtualGrid<T>({
  items,
  render,
  getKey,
  style,
}: {
  items: T[];
  render: (item: T, index: number) => React.ReactNode;
  getKey: (item: T) => string;
  style?: React.CSSProperties;
}) {
  const outer = useRef<HTMLDivElement>(null);
  const grid = useRef<HTMLDivElement>(null);
  const [metrics, setMetrics] = useState<Metrics | null>(null);
  const [range, setRange] = useState<[number, number]>([0, 0]); // rangées affichées : [première, dernière]

  const measure = useCallback(() => {
    const g = grid.current;
    if (!g || !g.firstElementChild) return;
    const cs = getComputedStyle(g);
    const cols = cs.gridTemplateColumns.split(" ").filter(Boolean).length;
    const rows = cs.gridTemplateRows.split(" ").filter(Boolean);
    const gap = parseFloat(cs.rowGap) || 0;
    const row = parseFloat(rows[0] ?? "") || g.firstElementChild.getBoundingClientRect().height;
    if (!cols || !row) return;
    setMetrics((m) => (m && m.cols === cols && m.stride === row + gap ? m : { cols, stride: row + gap }));
  }, []);

  // Mesure au premier rendu, puis à chaque changement de largeur (colonnes) ou de réglage de taille.
  useLayoutEffect(measure, [measure, style, items.length > 0]);
  useEffect(() => {
    const el = outer.current;
    if (!el) return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [measure]);

  const total = metrics ? Math.ceil(items.length / metrics.cols) : 0;

  const update = useCallback(() => {
    const el = outer.current;
    if (!el || !metrics) return;
    const top = -el.getBoundingClientRect().top; // distance entre le haut de la grille et celui de l'écran
    const first = Math.max(0, Math.floor(top / metrics.stride) - OVERSCAN);
    const last = Math.min(Math.max(total - 1, 0), Math.ceil((top + innerHeight) / metrics.stride) + OVERSCAN);
    setRange((r) => (r[0] === first && r[1] === last ? r : [first, last]));
  }, [metrics, total]);

  useLayoutEffect(update, [update]);
  useEffect(() => {
    let frame = 0;
    const onScroll = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(update);
    };
    addEventListener("scroll", onScroll, { passive: true, capture: true }); // `capture` : aussi celui d'un panneau
    addEventListener("resize", onScroll);
    return () => {
      cancelAnimationFrame(frame);
      removeEventListener("scroll", onScroll, { capture: true });
      removeEventListener("resize", onScroll);
    };
  }, [update]);

  let from = 0;
  let to = Math.min(items.length, PROBE);
  let before = 0;
  let after = 0;
  if (metrics) {
    from = range[0] * metrics.cols;
    to = Math.min(items.length, (range[1] + 1) * metrics.cols);
    before = range[0] * metrics.stride;
    after = Math.max(0, total - 1 - range[1]) * metrics.stride;
  }

  return (
    <div ref={outer} style={{ paddingTop: before, paddingBottom: after }}>
      <div ref={grid} className="grid" style={style}>
        {items.slice(from, to).map((it, i) => (
          <Fragment key={getKey(it)}>{render(it, from + i)}</Fragment>
        ))}
      </div>
    </div>
  );
}
