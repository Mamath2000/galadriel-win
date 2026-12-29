import { useCallback, useEffect, useRef, useState } from "react";
import { Account } from "./auth/Account";
import { ROLE_LABEL } from "./auth/api";
import { useAuth } from "./auth/AuthProvider";
import { BACKUP_IN_PROGRESS } from "./auth/http";
import { GroupReview } from "./atelier/GroupReview";
import { Lots } from "./atelier/Lots";
import { Groups } from "./atelier/Groups";
import { Sort } from "./atelier/Sort";
import { Retouch } from "./atelier/Retouch";
import { fmt, library, photos, type ScanStatus, type Summary } from "./library/api";
import { YearsView, YearView } from "./library/Explorer";
import { Undated } from "./library/Undated";
import { Folders } from "./library/Folders";
import { History } from "./library/History";
import { ScanReport } from "./library/ScanReport";
import { Trash } from "./library/Trash";
import { hostPublisher, inHost, useHostReady, useHostUpdate, useSharing } from "./library/hostWindow";
import { People } from "./people/People";
import { Publish } from "./library/Publish";
import { SearchPage, TagPage } from "./library/Results";
import { Timeline } from "./library/Timeline";
import { ViewerProvider } from "./library/viewer";
import { ShareForm } from "./shares/ShareForm";
import { Shares } from "./shares/Shares";
import { href, useRoute, type Route } from "./router";
import { Duplicates } from "./duplicates/Duplicates";
import { PrintsStatus } from "./duplicates/Twins";
import { MyShares } from "./gallery/MyShares";
import { Settings } from "./settings/Settings";
import { SlideshowProvider } from "./library/Slideshow";

type View = { label: string; route: Route; match: Route["name"][] };
const ATELIER_VIEW: View = {
  label: "Atelier",
  route: { name: "atelier" },
  match: ["atelier", "atelier-lot", "atelier-edit", "atelier-group", "atelier-review"],
};
const PEOPLE_VIEW: View = { label: "Personnes", route: { name: "people" }, match: ["people"] };
const VIEWS: View[] = [
  { label: "Explorer", route: { name: "years" }, match: ["years", "year"] },
  { label: "Chronologie", route: { name: "timeline" }, match: ["timeline"] },
  { label: "Dossiers", route: { name: "folders" }, match: ["folders", "folder"] },
  PEOPLE_VIEW,
  ATELIER_VIEW,
];
const SHARES_VIEW: View = { label: "Partages", route: { name: "shares" }, match: ["shares", "share-form"] };

const MY_SHARES_VIEW: View = { label: "Partagés avec moi", route: { name: "my-shares" }, match: ["my-shares"] };
// publication vers le serveur (homelab#508) : montrée seulement quand la fenêtre de GalWin la propose
const PUBLISH_VIEW: View = { label: "Publier", route: { name: "publish" }, match: ["publish"] };
/** Écrans du seul propriétaire. */
const OWNER_ROUTES: Route["name"][] = ["shares", "share-form", "settings", "publish"];

/** Pourquoi un écran n'est pas ouvert à ce compte, s'il ne l'est pas. Les albums sont désactivés (homelab#509) ; l'atelier
 *, l'historique et la corbeille n'existent que dans GalWin, le serveur n'étant qu'un visualiseur. */
function closedBecause(route: Route, canEdit: boolean, isOwner: boolean, editor: boolean): string | null {
  if (route.name === "albums" || route.name === "album") return "Les albums sont désactivés : rangez les photos en dossiers.";
  if (!isOwner && OWNER_ROUTES.includes(route.name)) return "Cette page est réservée au propriétaire de la photothèque.";
  if (route.name.startsWith("atelier") || route.name === "history" || route.name === "trash" || route.name === "duplicates" || route.name === "publish" || route.name === "people") {
    if (!editor) return "L'atelier et les modifications se font dans GalWin, sur le PC du propriétaire.";
    if (!canEdit) return "Cette page est réservée au propriétaire et aux opérateurs.";
  }
  return null;
}

/** GalWin : une version plus récente est publiée (homelab#511). Rien ne s'installe sans le clic. Caché dans
 * Paramètres › À propos, qui propose la même chose. */
function UpdateNotice({ hidden }: { hidden: boolean }) {
  const update = useHostUpdate();
  const [later, setLater] = useState<string | null>(null);
  if (hidden || !update?.state.latest || later === update.state.latest) return null;
  const { current, latest, page, running, progress, message } = update.state;
  return (
    <div className="notice" role="status">
      {running ? (
        <span>Téléchargement de GalWin {latest}… {progress ?? 0} %. GalWin va se fermer, puis se rouvrir tout seul.</span>
      ) : (
        <>
          <span>GalWin {latest} est disponible (version installée : {current}).{page && <> <a href={page} target="_blank" rel="noreferrer">Nouveautés</a></>}</span>
          {message && <span className="error">{message}</span>}
          <button className="btn small primary" onClick={update.install}>Installer et rouvrir</button>
          <button className="btn small" onClick={() => setLater(latest)}>Plus tard</button>
        </>
      )}
    </div>
  );
}

export default function App() {
  const route = useRoute();
  const { user, canEdit, isOwner, editor, instance, logout } = useAuth();
  // selon le rôle : Personnes et l'Atelier demandent de pouvoir éditer, Partages et les paramètres sont au propriétaire (le serveur vérifie aussi)
  // la fenêtre de GalWin peut s'annoncer après le premier rendu (`pywebviewready`)
  useHostReady();
  const publisher = hostPublisher() !== null;
  // GalWin : relier le PC au serveur est une option ; sans elle, ni partages ni publication (l'atelier, lui, reste)
  const online = useSharing();
  const views = [
    ...VIEWS.filter((v) => canEdit || (v !== ATELIER_VIEW && v !== PEOPLE_VIEW)),
    ...(!online ? [] : isOwner ? [SHARES_VIEW, MY_SHARES_VIEW] : [MY_SHARES_VIEW]),
    ...(isOwner && editor && publisher && online ? [PUBLISH_VIEW] : []),
  ];
  const closed = closedBecause(route, canEdit, isOwner, editor);
  const [summary, setSummary] = useState<Summary | null>(null);
  const [scan, setScan] = useState<ScanStatus | null>(null);
  const [version, setVersion] = useState(0); // incrémenté après un scan : les vues rechargent leurs données
  const [error, setError] = useState<string | null>(null);
  // Sauvegarde en cours (homelab#462) : les modifications sont refusées quelques minutes, la consultation continue.
  const [backup, setBackup] = useState(false);
  useEffect(() => {
    let t: number | undefined;
    const on = () => {
      setBackup(true);
      window.clearTimeout(t);
      t = window.setTimeout(() => setBackup(false), 120_000);
    };
    addEventListener(BACKUP_IN_PROGRESS, on);
    return () => {
      removeEventListener(BACKUP_IN_PROGRESS, on);
      window.clearTimeout(t);
    };
  }, []);
  const poll = useRef<number>();
  const top = useTopHeight();

  const refresh = useCallback(() => {
    library.summary().then(setSummary).catch((e) => setError((e as Error).message));
  }, []);

  const watch = useCallback(() => {
    window.clearInterval(poll.current);
    poll.current = window.setInterval(async () => {
      const s = await library.scanStatus().catch(() => null);
      if (!s) return;
      setScan(s);
      if (!s.running) {
        window.clearInterval(poll.current);
        refresh();
        setVersion((v) => v + 1);
      }
    }, 1500);
  }, [refresh]);

  useEffect(() => {
    refresh();
    library.scanStatus().then((s) => {
      setScan(s);
      if (s.running) watch();
    });
    return () => window.clearInterval(poll.current);
  }, [refresh, watch]);

  const startScan = async () => {
    try {
      setScan(await library.scan());
      watch();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const changed = useCallback(() => {
    refresh();
    setVersion((v) => v + 1);
  }, [refresh]);

  return (
    <SlideshowProvider>
    <ViewerProvider onChanged={changed}>
    <div className="shell">
      <div className="top" ref={top}>
      <header className="topbar">
        <a className="brand" href={href({ name: "years" })}>
          <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="9" fill="none" stroke="var(--accent)" strokeWidth="1.6" />
            <circle cx="12" cy="12" r="3" fill="var(--accent)" />
          </svg>
          Galadriel
        </a>
        {instance && <span className="instance-name" title="Votre photothèque"><span aria-hidden="true">{[...instance][0]?.toUpperCase()}</span>{instance}</span>}
        <nav className="views" aria-label="Vues">
          {views.map((v) => (
            <a key={v.label} href={href(v.route)} aria-current={v.match.includes(route.name) ? "page" : undefined}>
              {v.label}
            </a>
          ))}
        </nav>
        <form
          className="search"
          role="search"
          onSubmit={(e) => {
            e.preventDefault();
            const q = new FormData(e.currentTarget).get("q")?.toString().trim();
            if (q) location.hash = href({ name: "search", q });
          }}
        >
          <label>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="var(--muted)" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-3.5-3.5" />
            </svg>
            <input
              name="q"
              aria-label="Rechercher"
              placeholder="Une date, un lieu, un tag, un dossier…"
              defaultValue={route.name === "search" ? route.q : ""}
              key={route.name === "search" ? route.q : ""}
            />
          </label>
        </form>
        {/* GalWin : un seul utilisateur, le propriétaire de ce PC, toujours connecté */}
        {!inHost() && (
          <div className="user-menu">
            <a className="who" href={href({ name: "account" })} title="Mon compte" aria-current={route.name === "account" ? "page" : undefined}>
              {user.name || user.username} · {ROLE_LABEL[user.profile]}
            </a>
            <button className="btn small" onClick={logout}>
              Déconnexion
            </button>
          </div>
        )}
      </header>

      <UpdateNotice hidden={route.name === "settings" && route.section === "about"} />
      {backup && (
        <div className="notice" role="status">
          Sauvegarde de la photothèque en cours : la consultation continue, les modifications reprennent dans quelques minutes.
          <button className="btn small" onClick={() => setBackup(false)}>Fermer</button>
        </div>
      )}
      </div>
      {closed ? (
        <main className="page">
          <div className="notice">{closed}</div>
        </main>
      ) : route.name === "my-shares" ? (
        <MyShares />
      ) : route.name === "history" ? (
        <main className="page">
          <History key={`${route.folder}-${route.photo}`} folder={route.folder} photo={route.photo} version={version} onChanged={changed} />
        </main>
      ) : route.name === "trash" ? (
        <main className="page">
          <Trash version={version} onChanged={changed} />
        </main>
      ) : route.name === "duplicates" ? (
        <main className="page">
          <Duplicates version={version} onChanged={changed} />
        </main>
      ) : route.name === "shares" ? (
        <Shares />
      ) : route.name === "share-form" ? (
        <ShareForm key={`${route.id ?? "new"}-${route.folder ?? ""}`} id={route.id} folder={route.folder} />
      ) : route.name === "people" ? (
        <People view={route.view} />
      ) : route.name === "publish" ? (
        <Publish />
      ) : route.name === "account" ? (
        <main className="page">
          <Account />
        </main>
      ) : route.name === "settings" ? (
        <Settings key={route.section} section={route.section} />
      ) : route.name === "atelier" ? (
        <Lots />
      ) : route.name === "atelier-lot" ? (
        <Sort key={route.id} id={route.id} group={route.group} />
      ) : route.name === "atelier-edit" ? (
        <Retouch key={route.id} id={route.id} group={route.group} n={route.n} />
      ) : route.name === "atelier-group" ? (
        <Groups onDone={changed} />
      ) : route.name === "atelier-review" ? (
        <GroupReview key={route.id} id={route.id} />
      ) : route.name === "timeline" ? (
        <Timeline year={route.year} month={route.month} filter={route.filter} version={version} />
      ) : route.name === "folders" || route.name === "folder" ? (
        <Folders id={route.name === "folder" ? route.id : undefined} version={version} onChanged={changed} />
      ) : (
        <div className="body">
          <Sidebar route={route} summary={summary} scan={scan} onScan={startScan} canEdit={canEdit} isOwner={isOwner} />
          <main className="page">
            {error && <p className="error">{error}</p>}
            {!canEdit && summary?.total === 0 && (
              <p className="viewer-empty" role="status">
                La photothèque est vide pour l'instant : les photos apparaîtront ici dès leur {editor ? "import" : "publication depuis GalWin"}.
              </p>
            )}
            <Page route={route} version={version} onScan={isOwner ? startScan : undefined} onChanged={changed} />
          </main>
        </div>
      )}
    </div>
    </ViewerProvider>
    </SlideshowProvider>
  );
}

/** Hauteur du haut collant (barre et bandeaux, qui passe sur deux lignes en fenêtre étroite), publiée dans `--top` :
 * les colonnes collantes et les écrans pleine hauteur s'y calent, sans barre de défilement superflue. */
function useTopHeight() {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const root = document.documentElement;
    const set = () => root.style.setProperty("--top", `${Math.ceil(el.getBoundingClientRect().height)}px`);
    set();
    const ro = new ResizeObserver(set);
    ro.observe(el);
    return () => {
      ro.disconnect();
      root.style.removeProperty("--top");
    };
  }, []);
  return ref;
}

function Page({ route, version, onScan, onChanged }: { route: Route; version: number; onScan?: () => void; onChanged: () => void }) {
  switch (route.name) {
    case "years":
      return <YearsView version={version} onScan={onScan} />;
    case "year":
      return <YearView year={route.year} version={version} />;
    case "undated":
      return <Undated version={version} onChanged={onChanged} />;
    case "search":
      return <SearchPage q={route.q} version={version} />;
    case "tag":
      return <TagPage id={route.id} version={version} />;
    default:
      return null;
  }
}

function Sidebar({ route, summary, scan, onScan, canEdit, isOwner }: { route: Route; summary: Summary | null; scan: ScanStatus | null; onScan: () => void; canEdit: boolean; isOwner: boolean }) {
  const running = scan?.running ?? false;
  const st = scan?.stats;
  const { editor } = useAuth();
  const [report, setReport] = useState(false);
  const closeReport = useCallback(() => setReport(false), []);
  return (
    <aside className="side" aria-label="Bibliothèque">
      <div className="side-list">
        <h2>Bibliothèque</h2>
        <a className="side-item" href={href({ name: "years" })} aria-current={route.name === "years" || route.name === "year" ? "page" : undefined}>
          <span>Toutes les photos</span>
          <span className="n">{summary ? fmt(summary.total) : "…"}</span>
        </a>
        <div className="side-item">
          <span>Favoris</span>
          <span className="n">{summary ? fmt(summary.favorites) : "…"}</span>
        </div>
        <a className="side-item accent" href={href({ name: "undated" })} aria-current={route.name === "undated" ? "page" : undefined}>
          <span>À dater</span>
          <span className="n">{summary ? fmt(summary.no_date) : "…"}</span>
        </a>
        {canEdit && (
          <a className="side-item" href={href({ name: "history" })}>
            Historique
          </a>
        )}
        {canEdit && (
          <a className="side-item" href={href({ name: "trash" })}>
            Corbeille
          </a>
        )}
        {canEdit && (
          <a className="side-item" href={href({ name: "duplicates" })}>
            Doublons
          </a>
        )}
      </div>
      <div className="side-foot">
        {running && scan?.waiting ? (
          <span role="status">Indexation en attente : le serveur termine une autre tâche…</span>
        ) : running && st ? (
          <span role="status">
            Indexation : {fmt(st.seen)} vues, {fmt(st.added + st.updated)} lues, {fmt(st.thumbs)} miniatures…
          </span>
        ) : running ? (
          <span role="status">Indexation en cours…</span>
        ) : st ? (
          <span role="status">
            Dernier scan : {photos(st.seen).toLowerCase()}
            {st.added + st.updated + st.renamed + st.removed > 0 &&
              `, ${fmt(st.added)} ajoutées, ${fmt(st.updated)} mises à jour, ${fmt(st.renamed)} renommées, ${fmt(st.removed)} ${editor ? "disparues" : "retirées"}`}
            {st.errors.length > 0 && `, ${st.errors.length} erreur(s)`}
          </span>
        ) : scan?.error ? (
          <span className="error">{scan.error}</span>
        ) : null}
        {canEdit && <PrintsStatus />}
        {isOwner && (
          <button className="btn small" onClick={() => setReport(true)} disabled={running}>
            Rapport de scan
          </button>
        )}
        {report && <ScanReport onClose={closeReport} />}
        {isOwner && (
          <button className="btn small" onClick={onScan} disabled={running}>
            Mettre à jour l'index
          </button>
        )}
        {isOwner && (
          <a className="icon-btn side-gear" href={href({ name: "settings", section: "about" })} title="Paramètres de la photothèque" aria-label="Paramètres de la photothèque">
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.9 2.9l-.1-.1a1.7 1.7 0 00-2.8 1.2V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-2.9-1.1l-.1.1a2 2 0 11-2.8-2.9l.1-.1a1.7 1.7 0 00-1.2-2.8H3a2 2 0 110-4h.1a1.7 1.7 0 001.1-2.9l-.1-.1a2 2 0 112.9-2.8l.1.1a1.7 1.7 0 001.8.3 1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 002.9 1.2l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 001.2 2.9h.2a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z" />
            </svg>
          </a>
        )}
      </div>
    </aside>
  );
}

