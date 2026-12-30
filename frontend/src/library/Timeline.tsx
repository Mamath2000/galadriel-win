import { useEffect, useMemo, useRef, useState } from "react";
import { href, type TimelineFilter } from "../router";
import { library, MONTHS, photos, type PhotoFilter, type PhotoItem, type YearDetail, type YearInfo } from "./api";
import { store } from "./folderParts";
import { useInfinite, usePager } from "./pager";
import { Tile } from "./Tile";
import { useViewer } from "./viewer";
import { Icon } from "../icons";
import { SidePanel } from "../SidePanel";

const ABBR = ["Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc"];
const ROW = 128; // hauteur d'une rangée de la grille (px), gap compris à part
const GAP = 4;
/** Hauteur du haut collant (barre et bandeaux), mesurée par App.tsx dans `--top`. */
function topOffset(): number {
  return parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--top")) || 61;
}
const FILTERS: { label: string; value?: TimelineFilter }[] = [
  { label: "Tout" },
  { label: "Avec lieu", value: "lieu" },
  { label: "Date à préciser", value: "a-preciser" },
  { label: "Favoris", value: "favoris" },
];

const toApi = (f?: TimelineFilter): PhotoFilter => ({
  place: f === "lieu" || undefined,
  imprecise: f === "a-preciser" || undefined,
  favorites: f === "favoris" || undefined,
});

const monthName = (m: number) => (m === 0 ? "Mois inconnu" : MONTHS[m - 1]);
const sectionId = (m: number) => `mois-${m}`;

/** Écran 3 : chronologie d'une année, groupée par mois puis par dossier, avec la frise des mois à droite. */
export function Timeline(props: { year?: number; month?: number; filter?: TimelineFilter; version: number }) {
  const [years, setYears] = useState<YearInfo[] | null>(null);
  const [detail, setDetail] = useState<YearDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [active, setActive] = useState<number | null>(null);
  const [desc, setDesc] = useState(() => store.get("gal.months") === "desc"); // décembre en premier

  useEffect(() => {
    library.years().then(setYears).catch((e) => setError((e as Error).message));
  }, [props.version]);

  const year = props.year ?? years?.at(-1)?.year;
  const apiFilter = useMemo(() => toApi(props.filter), [props.filter]);

  useEffect(() => {
    if (year === undefined) return;
    setDetail(null);
    setError(null);
    library
      .year(year, apiFilter)
      .then(setDetail)
      .catch((e) => setError((e as Error).message));
  }, [year, apiFilter, props.version]);

  // Frise : « mois inconnu » d'abord (ces photos sont rangées au début de l'année), puis les 12 mois ; ou l'inverse.
  const scrub = useMemo(() => {
    if (!detail) return [];
    const list = detail.months.map((m) => ({ month: m.month, count: m.count }));
    if (detail.undated_month.count) list.unshift({ month: 0, count: detail.undated_month.count });
    return desc ? list.reverse() : list;
  }, [detail, desc]);
  const sections = useMemo(() => scrub.filter((s) => s.count > 0), [scrub]);

  // Arrivée sur un mois (lien de l'Explorer, frise) : on s'y place une fois les sections connues.
  useEffect(() => {
    if (!detail) return;
    const target = props.month !== undefined ? document.getElementById(sectionId(props.month)) : null;
    if (target) window.scrollTo({ top: target.getBoundingClientRect().top + window.scrollY - topOffset(), behavior: "auto" });
    else window.scrollTo(0, 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail]);

  // Mois courant : la dernière section dont le haut est passé sous la barre du haut.
  useEffect(() => {
    if (!sections.length) return;
    let frame = 0;
    const on = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        let current = sections[0].month;
        for (const s of sections) {
          const el = document.getElementById(sectionId(s.month));
          if (el && el.getBoundingClientRect().top <= topOffset() + 80) current = s.month;
        }
        setActive(current);
      });
    };
    on();
    addEventListener("scroll", on, { passive: true });
    addEventListener("resize", on);
    return () => {
      cancelAnimationFrame(frame);
      removeEventListener("scroll", on);
      removeEventListener("resize", on);
    };
  }, [sections]);

  const jump = (m: number) => {
    const el = document.getElementById(sectionId(m));
    if (!el || year === undefined) return;
    window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - topOffset(), behavior: "smooth" });
    history.replaceState(null, "", href({ name: "timeline", year, month: m, filter: props.filter }));
  };

  // Sens des mois, mémorisé ; on repart du haut de l'année.
  const flip = () => {
    setDesc(!desc);
    store.set("gal.months", desc ? "asc" : "desc");
    window.scrollTo(0, 0);
    history.replaceState(null, "", href({ name: "timeline", year, filter: props.filter }));
  };

  const idx = years?.findIndex((y) => y.year === year) ?? -1;
  const prev = idx > 0 ? years![idx - 1].year : undefined;
  const next = years && idx >= 0 && idx < years.length - 1 ? years[idx + 1].year : undefined;
  const filled = detail?.months.filter((m) => m.count > 0).length ?? 0;
  const max = Math.max(1, ...(detail?.months.map((m) => m.count) ?? []), detail?.undated_month.count ?? 0);

  return (
    <div className="body tl">
      <SidePanel id="years" title="Années" label="Années" hint="Masquer les années" width={232}>
        <div className="year-chips">
          {years && [...years].reverse().map((y) => (
            <a
              key={y.year}
              className="year-chip"
              href={href({ name: "timeline", year: y.year, filter: props.filter })}
              aria-current={y.year === year ? "page" : undefined}
              aria-label={`${y.year}, ${photos(y.count).toLowerCase()}`}
            >
              {y.year}
            </a>
          ))}
        </div>
      </SidePanel>

      <main className="page tl-main">
        {error && <p className="error">{error}</p>}
        {years && years.length === 0 && <div className="notice">Aucune photo datée dans l'index.</div>}
        {year !== undefined && (
          <div className="tl-head">
            <YearLink year={prev} filter={props.filter} dir="prev" />
            <h1>{year}</h1>
            <YearLink year={next} filter={props.filter} dir="next" />
            <div className="tl-count">
              {detail ? photos(detail.count) : " "}
              <br />
              {detail ? `${filled} mois avec photos` : " "}
            </div>
            <div className="tl-filters" role="group" aria-label="Filtres">
              {FILTERS.map((f) => (
                <a
                  key={f.label}
                  className="pill"
                  href={href({ name: "timeline", year, filter: f.value })}
                  aria-current={props.filter === f.value ? "true" : undefined}
                >
                  {f.label}
                </a>
              ))}
            </div>
          </div>
        )}
        {detail && sections.length === 0 && <div className="notice">Aucune photo ne correspond à ce filtre en {year}.</div>}
        {detail &&
          year !== undefined &&
          sections.map((s) => (
            <MonthSection
              key={`${year}-${props.filter ?? ""}-${s.month}-${props.version}`}
              year={year}
              month={s.month}
              count={s.count}
              filter={apiFilter}
              desc={desc}
              eager={s.month === (props.month ?? sections[0].month)}
            />
          ))}
      </main>

      {detail && year !== undefined && (
        <nav className="frise" aria-label={`Frise des mois de ${year}`}>
          <div className="frise-title">
            Aller à
            <button
              className={`frise-flip ${desc ? "on" : ""}`}
              onClick={flip}
              aria-label="Inverser l'ordre des mois"
              title={desc ? "Remettre janvier en premier" : "Mettre décembre en premier"}
            >
              <Icon name="flip" size={16} />
            </button>
          </div>
          <div className="frise-track">
            {scrub.map((m) => {
              const on = m.month === active;
              const label = `${monthName(m.month)} ${year}, ${photos(m.count).toLowerCase()}`;
              return (
                <button
                  key={m.month}
                  className={`frise-month ${on ? "on" : ""}`}
                  onClick={() => jump(m.month)}
                  disabled={!m.count}
                  aria-label={label}
                  aria-current={on ? "true" : undefined}
                >
                  <span className="abbr">{m.month === 0 ? "?" : ABBR[m.month - 1]}</span>
                  <span className="bar" style={{ width: m.count ? Math.max(4, Math.round((m.count / max) * 64)) : 4 }} />
                  {on && (
                    <span className="bubble">
                      {monthName(m.month)} {year} · {photos(m.count)}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </nav>
      )}
    </div>
  );
}

function YearLink({ year, filter, dir }: { year?: number; filter?: TimelineFilter; dir: "prev" | "next" }) {
  const label = `${dir === "prev" ? "Année précédente" : "Année suivante"}${year ? `, ${year}` : ""}`;
  const icon = (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={dir === "prev" ? "M15 6l-6 6 6 6" : "M9 6l6 6-6 6"} />
    </svg>
  );
  if (year === undefined) {
    return (
      <span className="icon-btn disabled" aria-label={label} aria-disabled="true">
        {icon}
      </span>
    );
  }
  return (
    <a className="icon-btn" href={href({ name: "timeline", year, filter })} aria-label={label}>
      {icon}
    </a>
  );
}

interface Group {
  folderId: number;
  folder: string;
  items: PhotoItem[];
}

/** Un mois : chargé quand il approche de l'écran, par pages ; hauteur estimée tant qu'il n'est pas complet.
 * `desc` : dossiers du plus récent au plus ancien, chacun gardant ses photos dans l'ordre chronologique. */
function MonthSection(p: { year: number; month: number; count: number; filter: PhotoFilter; desc: boolean; eager: boolean }) {
  const ref = useRef<HTMLElement>(null);
  const sentinel = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(p.eager);
  const [width, setWidth] = useState(1000);
  const viewer = useViewer();
  const pager = usePager(
    (cursor) => library.photos({ ...p.filter, year: p.year, month: p.month }, cursor, 200),
    JSON.stringify([p.year, p.month, p.filter]),
    false,
  );
  const { items, next, loadMore } = pager;

  // Approche de l'écran (marge large) : premier chargement.
  useEffect(() => {
    const el = ref.current;
    if (!el || visible) return;
    const io = new IntersectionObserver((e) => e[0].isIntersecting && setVisible(true), { rootMargin: "1200px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [visible]);

  useEffect(() => {
    if (visible && !pager.started) loadMore();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible]);

  // Pages suivantes au défilement.
  useInfinite(sentinel, !!next && !p.desc, loadMore);

  // Sens inverse : le dernier dossier n'est connu qu'une fois tout le mois lu ; rien n'est affiché d'ici là.
  useEffect(() => {
    if (p.desc && next) void loadMore();
  }, [p.desc, next, loadMore]);

  // Largeur de la grille, pour estimer la hauteur du mois avant chargement complet.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver((e) => setWidth(e[0].contentRect.width));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const complete = next === null;
  const groups = useMemo(() => {
    if (p.desc && !complete) return [];
    const by = new Map<number, Group>();
    for (const it of items) {
      const g = by.get(it.folder_id) ?? { folderId: it.folder_id, folder: it.folder, items: [] };
      g.items.push(it);
      by.set(it.folder_id, g);
    }
    const list = [...by.values()];
    return p.desc ? list.reverse() : list;
  }, [items, p.desc, complete]);

  const cols = Math.max(1, Math.floor((width + GAP) / (ROW + GAP)));
  const estimate = Math.ceil((p.count * 1.25) / cols) * (ROW + GAP) + 60; // ~25 % de photos sur deux cases
  return (
    <section id={sectionId(p.month)} ref={ref} className="tl-month" style={complete ? undefined : { minHeight: estimate }}>
      <div className="tl-month-head">
        <h2>{monthName(p.month)}</h2>
        <span className="n">{photos(p.count)}</span>
      </div>
      {groups.map((g) => (
        <div key={g.folderId} className="tl-group">
          <div className="tl-group-head">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="var(--muted)" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M3 7a2 2 0 012-2h4l2 2h8a2 2 0 012 2v8a2 2 0 01-2 2H5a2 2 0 01-2-2z" />
            </svg>
            <a href={href({ name: "folder", id: g.folderId })}>{g.folder || "Bibliothèque"}</a>
            <span className="n">{groupMeta(g.items, p.month)}</span>
          </div>
          <div className="tl-grid">
            {g.items.map((it) => (
              <div key={it.uid} className="tl-cell" style={wide(it) ? { gridColumn: "span 2" } : undefined}>
                <Tile
                  uid={it.uid}
                  video={it.video}
                  label={`Ouvrir la photo, ${g.folder || "Bibliothèque"}`}
                  onOpen={() => viewer.open(it.uid, { items: groups.flatMap((x) => x.items), more: loadMore })}
                />
              </div>
            ))}
          </div>
        </div>
      ))}
      <div ref={sentinel} className="sentinel" />
    </section>
  );
}

const wide = (it: PhotoItem) => !!it.width && !!it.height && it.width / it.height > 1.3;

/** « du 3 au 19 juillet · 31 photos », « 14 juillet · 2 photos », ou le seul nombre si les jours ne sont pas connus. */
function groupMeta(items: PhotoItem[], month: number): string {
  const days = items
    .filter((i) => i.taken_at && (i.precision === "day" || i.precision === "time"))
    .map((i) => new Date(i.taken_at!).getDate());
  const count = photos(items.length).toLowerCase();
  if (!days.length || month === 0) return count;
  const m = MONTHS[month - 1].toLowerCase();
  const lo = Math.min(...days);
  const hi = Math.max(...days);
  const day = (d: number) => (d === 1 ? "1er" : String(d));
  return `${lo === hi ? `${day(lo)} ${m}` : `du ${day(lo)} au ${day(hi)} ${m}`} · ${count}`;
}

