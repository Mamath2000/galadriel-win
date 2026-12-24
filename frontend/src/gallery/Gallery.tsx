/** Ce que voit la personne qui reçoit un partage (homelab#428) : une consultation en lecture seule, limitée au périmètre
 * du partage. Les écrans sont ceux de la bibliothèque, branchés sur le partage par `SourceContext`. */
import { useEffect, useMemo, useState } from "react";
import { MONTHS, photos, sharedClient, type FolderDetail, type FolderInfo, type Summary } from "../library/api";
import { YearsView, YearView } from "../library/Explorer";
import { dateRange, FolderSortSelect, SIZES, store, Subfolders, Tree, useFolderSort } from "../library/folderParts";
import { PhotoGrid } from "../library/PhotoGrid";
import { SourceContext, useSource, type Source } from "../library/source";
import { ViewerProvider } from "../library/viewer";
import { SlideshowProvider, useSlideshow } from "../library/Slideshow";
import { shares, type PublicShare } from "../shares/api";
import { screenHref, useScreen, type Screen } from "./routes";
import "./gallery.css";

export interface Account {
  name: string;
  logout: () => void;
}

const nothingChanges = () => {};

/** `account` : compte connecté (galerie nommée) ; absent avec un lien secret. */
export function Gallery({ info, base, account }: { info: PublicShare; base: string; account?: Account }) {
  const source = useMemo<Source>(() => {
    const client = sharedClient(info.id);
    return {
      client,
      links: {
        years: () => screenHref(base, { name: "years" }),
        year: (year) => screenHref(base, { name: "year", year }),
        month: (year, month) => screenHref(base, { name: "month", year, month }),
        folder: (id) => screenHref(base, { name: "folder", id }),
      },
      share: {
        name: info.name,
        hideGps: info.hide_gps,
        download: info.allow_download ? client.download : null,
        copy: info.can_copy ? (uids: string[]) => shares.copy(info.id, uids) : null,
      },
    };
  }, [info, base]);
  return (
    <SourceContext.Provider value={source}>
      <SlideshowProvider>
        <ViewerProvider onChanged={nothingChanges}>
          <Shell info={info} base={base} account={account} />
        </ViewerProvider>
      </SlideshowProvider>
    </SourceContext.Provider>
  );
}

function Shell({ info, base, account }: { info: PublicShare; base: string; account?: Account }) {
  const { client } = useSource();
  const { screen, key } = useScreen();
  const [folders, setFolders] = useState<FolderInfo[] | null>(null);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [drawer, setDrawer] = useState(false); // téléphone : le menu

  useEffect(() => {
    client.folders().then(setFolders).catch((e) => setError((e as Error).message));
    client.summary().then(setSummary).catch((e) => setError((e as Error).message));
  }, [client]);
  useEffect(() => setDrawer(false), [key]);
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && setDrawer(false);
    addEventListener("keydown", esc);
    return () => removeEventListener("keydown", esc);
  }, []);

  const root = folders?.find((f) => f.rel_path === "");
  const inFolders = screen.name === "folder";
  const current = screen.name === "folder" ? (screen.id ?? root?.id) : undefined;
  const byYear = screen.name === "years" || screen.name === "year" || screen.name === "month" || screen.name === "undated";

  const tabs = (
    <nav className="views" aria-label="Parcours du partage">
      <a href={screenHref(base, { name: "folder" })} aria-current={inFolders ? "page" : undefined}>
        Dossiers
      </a>
      <a href={screenHref(base, { name: "years" })} aria-current={byYear ? "page" : undefined}>
        Années
      </a>
    </nav>
  );
  const search = <SearchForm base={base} screen={screen} />;
  const user = account && (
    <div className="gl-user">
      <span>{account.name}</span>
      <button className="btn small" onClick={account.logout}>
        Déconnexion
      </button>
    </div>
  );

  return (
    <div className="shell">
      <header className="topbar gl-top">
        <button className="gl-burger" aria-label="Ouvrir le menu" aria-expanded={drawer} onClick={() => setDrawer(true)}>
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
            <path d="M4 7h16M4 12h16M4 17h16" />
          </svg>
        </button>
        <span className="gl-brand gl-wide">
          <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="9" fill="none" stroke="var(--accent)" strokeWidth="1.6" />
            <circle cx="12" cy="12" r="3" fill="var(--accent)" />
          </svg>
          Galadriel
        </span>
        <div className="gl-name">
          {account && (
            <>
              <a className="gl-wide" href="#/mes-partages">Partagés avec moi</a>
              <span className="gl-wide" aria-hidden="true">›</span>
            </>
          )}
          <span className="t">{info.name}</span>
          <span className="gl-narrow s">Lecture seule</span>
        </div>
        <div className="gl-wide gl-tools">
          {tabs}
          {search}
          {user}
        </div>
      </header>

      {info.owner_preview && <div className="gl-preview">Aperçu du propriétaire : voici ce que voient les destinataires.</div>}

      <div className="body">
        {drawer && <button className="gl-backdrop" aria-label="Fermer le menu" onClick={() => setDrawer(false)} />}
        <aside className={`side tree-side gl-side${inFolders ? "" : " gl-no-tree"}${drawer ? " open" : ""}`} aria-label="Dans ce partage">
          <div className="gl-narrow gl-menu">
            {tabs}
            {search}
          </div>
          <div>
            <h2>Dossiers</h2>
            <a className="side-item" href={screenHref(base, { name: "folder" })} aria-current={inFolders && current === root?.id ? "page" : undefined}>
              <span>Tout le partage</span>
              <span className="n">{summary ? summary.total.toLocaleString("fr-FR") : "…"}</span>
            </a>
            {folders && root && <Tree folders={folders} root={root.id} current={current} />}
          </div>
          <div className="gl-note">
            <strong>Lecture seule.</strong> Vous voyez les photos partagées avec vous.
            {info.expires_on && ` Partage ouvert jusqu'au ${day(info.expires_on)}.`}
          </div>
          <div className="gl-narrow">
            {account && <a className="side-item accent" href="#/mes-partages">Partagés avec moi</a>}
            {user}
          </div>
        </aside>

        <main className="page gl-main">
          {error && <p className="error" role="alert">{error}</p>}
          {screen.name === "folder" ? (
            summary?.total === 0 ? (
              <div className="notice">Ce partage ne contient aucune photo pour l'instant.</div>
            ) : (
              current !== undefined && <FolderScreen id={current} info={info} />
            )
          ) : screen.name === "years" ? (
            <>
              <YearsView version={0} />
              {!!summary?.no_date && (
                <p>
                  <a className="chip" href={screenHref(base, { name: "undated" })}>
                    Sans date <span className="n">{summary.no_date}</span>
                  </a>
                </p>
              )}
            </>
          ) : screen.name === "year" ? (
            <YearView year={screen.year} version={0} />
          ) : screen.name === "month" ? (
            <Photos
              back={{ href: screenHref(base, { name: "year", year: screen.year }), label: String(screen.year) }}
              title={screen.month ? `${MONTHS[screen.month - 1]} ${screen.year}` : `${screen.year} · mois inconnu`}
            >
              <PhotoGrid filter={{ year: screen.year, month: screen.month }} version={0} />
            </Photos>
          ) : screen.name === "undated" ? (
            <Photos back={{ href: screenHref(base, { name: "years" }), label: "Toutes les années" }} title="Sans date">
              <PhotoGrid filter={{ undated: true }} version={0} />
            </Photos>
          ) : (
            <Photos title={screen.q}>
              <PhotoGrid search={screen.q} version={0} empty="Aucune photo trouvée dans ce partage." />
            </Photos>
          )}
        </main>
      </div>
    </div>
  );
}

function SearchForm({ base, screen }: { base: string; screen: Screen }) {
  const q = screen.name === "search" ? screen.q : "";
  return (
    <form
      className="search"
      role="search"
      onSubmit={(e) => {
        e.preventDefault();
        const value = new FormData(e.currentTarget).get("q")?.toString().trim();
        if (value) location.hash = screenHref(base, { name: "search", q: value });
      }}
    >
      <label>
        <input name="q" type="search" aria-label="Rechercher dans ce partage" placeholder="Une date, un lieu, un dossier…" defaultValue={q} key={q} />
      </label>
    </form>
  );
}

function FolderScreen({ id, info }: { id: number; info: PublicShare }) {
  const { client, links, share } = useSource();
  const slideshow = useSlideshow();
  const [detail, setDetail] = useState<FolderDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [size, setSize] = useState(() => Number(store.get("gal.size") ?? 2));
  const [sort, setSort] = useFolderSort();

  useEffect(() => {
    let live = true;
    setDetail(null);
    setError(null);
    client
      .folder(id)
      .then((d) => live && setDetail(d))
      .catch((e) => live && setError((e as Error).message));
    return () => {
      live = false;
    };
  }, [client, id]);

  if (error) return <p className="error" role="alert">{error}</p>;
  if (!detail) return null;
  const subs = detail.children.length;
  return (
    <>
      <nav className="breadcrumb" aria-label="Fil d'Ariane">
        {detail.breadcrumb.map((b) => (
          <span key={b.id}>
            <a href={links.folder(b.id)}>{b.name || "Partage"}</a>
            <span aria-hidden="true"> › </span>
          </span>
        ))}
        <span aria-current="page">{detail.name || "Partage"}</span>
      </nav>
      <div className="fd-head">
        <div className="fd-title">
          <h1>{detail.name || info.name}</h1>
          <div className="sub">
            {[dateRange(detail), photos(detail.total), subs ? `${subs} sous-dossier${subs > 1 ? "s" : ""}` : ""].filter(Boolean).join(" · ")}
          </div>
          {info.description && <p className="gl-desc">{info.description}</p>}
        </div>
        <div className="fd-tools">
          {detail.total > 0 && (
            <button className="btn" onClick={() => void slideshow.start(detail.id, detail.name || info.name)}>
              Présentation
            </button>
          )}
          {share?.copy && detail.total > 0 && <CopyFolder id={detail.id} copy={share.copy} />}
          <label className="size gl-wide">
            Taille
            <input
              type="range"
              min={0}
              max={SIZES.length - 1}
              value={size}
              onChange={(e) => {
                setSize(Number(e.target.value));
                store.set("gal.size", e.target.value);
              }}
            />
          </label>
          <label>
            <span className="sr-only">Tri</span>
            <FolderSortSelect value={sort} onChange={setSort} />
          </label>
        </div>
      </div>
      <Subfolders folders={detail.children} />
      <PhotoGrid key={`${id}-${sort}`} filter={{ folder: id, sort }} version={0} tile={SIZES[size] ?? SIZES[2]} empty="Aucune photo dans ce dossier." />
    </>
  );
}

const COPY_MAX = 500; // comme le serveur : au-delà, copier dossier par dossier

/** Copie les photos de ce dossier (sous-dossiers compris, comme dans la grille) dans sa propre boîte d'arrivée. */
function CopyFolder({ id, copy }: { id: number; copy: (uids: string[]) => Promise<{ lot: string; photos: number }> }) {
  const { client } = useSource();
  const [state, setState] = useState<{ busy?: boolean; done?: string; error?: string }>({});
  const run = async () => {
    setState({ busy: true });
    try {
      const page = await client.photos({ folder: id }, null, COPY_MAX);
      if (page.next) throw new Error(`Plus de ${COPY_MAX} photos : copiez les sous-dossiers un par un.`);
      const r = await copy(page.items.map((p) => p.uid));
      setState({ done: `${photos(r.photos)} copiée${r.photos > 1 ? "s" : ""} dans votre boîte d'arrivée : lot « ${r.lot} ».` });
    } catch (e) {
      setState({ error: (e as Error).message });
    }
  };
  return (
    <>
      <button className="btn" onClick={() => void run()} disabled={state.busy} title="Une copie, à ranger depuis l'Atelier de votre photothèque">
        {state.busy ? "Copie…" : "Copier dans ma photothèque"}
      </button>
      {(state.done || state.error) && (
        <span className={state.error ? "error" : "hint"} role="status">
          {state.done ?? state.error}
        </span>
      )}
    </>
  );
}

function Photos({ title, back, children }: { title: string; back?: { href: string; label: string }; children: React.ReactNode }) {
  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">{back ? <a className="btn small gl-back" href={back.href}>‹ {back.label}</a> : "Recherche"}</div>
          <h1>{title}</h1>
        </div>
      </div>
      {children}
    </>
  );
}

export const day = (iso: string) => new Date(`${iso.slice(0, 10)}T00:00`).toLocaleDateString("fr-FR", { day: "numeric", month: "long", year: "numeric" });
