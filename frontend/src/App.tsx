import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Account } from "./auth/Account";
import { ROLE_LABEL } from "./auth/api";
import { useAuth } from "./auth/AuthProvider";
import { BACKUP_IN_PROGRESS } from "./auth/http";
import { GroupReview } from "./atelier/GroupReview";
import { Lots } from "./atelier/Lots";
import { Groups } from "./atelier/Groups";
import { Sort } from "./atelier/Sort";
import { Retouch } from "./atelier/Retouch";
import { library, type ScanStatus, type Summary } from "./library/api";
import { YearsView, YearView } from "./library/Explorer";
import { Undated } from "./library/Undated";
import { Folders } from "./library/Folders";
import { History } from "./library/History";
import { Trash } from "./library/Trash";
import { hostPublisher, inHost, useHostReady, useHostUpdate, useSharing } from "./library/hostWindow";
import { PhotoMap } from "./library/PhotoMap";
import { People } from "./people/People";
import { Publish } from "./library/Publish";
import { SearchPage, TagPage } from "./library/Results";
import { Timeline } from "./library/Timeline";
import { ViewerProvider } from "./library/viewer";
import { ShareForm } from "./shares/ShareForm";
import { Shares } from "./shares/Shares";
import { href, useRoute, type Route } from "./router";
import { Duplicates } from "./duplicates/Duplicates";
import { MyShares } from "./gallery/MyShares";
import { Settings } from "./settings/Settings";
import { Status } from "./settings/Status";
import { SlideshowProvider } from "./library/Slideshow";
import { usePublication } from "./library/usePublication";
import { Icon } from "./icons";
import { Menu } from "./Menu";
import { PanelSlots } from "./SidePanel";

/** Écrans du seul propriétaire. */
const OWNER_ROUTES: Route["name"][] = ["shares", "share-form", "settings", "status", "publish"];

/** Pourquoi un écran n'est pas ouvert à ce compte, s'il ne l'est pas. Les albums sont désactivés (homelab#509) ; l'atelier
 *, l'historique et la corbeille n'existent que dans GalWin, le serveur n'étant qu'un visualiseur. */
function closedBecause(route: Route, canEdit: boolean, isOwner: boolean, editor: boolean): string | null {
  if (route.name === "albums" || route.name === "album") return "Les albums sont désactivés : rangez les photos en dossiers.";
  if (route.name === "map" && editor) return "La carte est sur le site, pas dans GalWin.";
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
  // la fenêtre de GalWin peut s'annoncer après le premier rendu (`pywebviewready`)
  useHostReady();
  const publisher = hostPublisher() !== null;
  // GalWin : relier le PC au serveur est une option ; sans elle, ni partages ni publication (l'atelier, lui, reste)
  const online = useSharing();
  const publishes = isOwner && editor && publisher && online;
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
  const publication = usePublication(publishes, version);
  const [drawer, setDrawer] = useState(false); // le menu, en fenêtre étroite
  const closeDrawer = useCallback(() => setDrawer(false), []);
  const [panelSlot, setPanelSlot] = useState<HTMLElement | null>(null);
  const [buttonSlot, setButtonSlot] = useState<HTMLElement | null>(null);
  const slots = useMemo(() => ({ panel: panelSlot, button: buttonSlot }), [panelSlot, buttonSlot]);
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

  // un scan a pu être lancé d'ailleurs (serveur, fin de publication) : relu aussi à l'ouverture de la bulle Index
  const readScan = useCallback(() => {
    library
      .scanStatus()
      .then((s) => {
        setScan(s);
        if (s.running) watch();
      })
      .catch(() => undefined);
  }, [watch]);

  useEffect(() => {
    refresh();
    readScan();
    return () => window.clearInterval(poll.current);
  }, [refresh, readScan]);

  const startScan = async () => {
    setError(null);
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
    <PanelSlots.Provider value={slots}>
    <div className="app">
    <Menu route={route} summary={summary} scan={scan} error={error} onScan={startScan} onIndex={readScan} online={online} publication={publishes ? publication : null} open={drawer} onClose={closeDrawer} />
    <div className="panel-slot" ref={setPanelSlot} />
    <div className="shell">
      <div className="top" ref={top}>
      <header className="topbar app-bar">
        <button className="btn menu-open" onClick={() => setDrawer(true)} aria-label="Ouvrir le menu" aria-expanded={drawer}>
          <Icon name="menu" />
        </button>
        <div className="panel-button" ref={setButtonSlot} />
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
        {instance && <span className="instance-name" title="Votre photothèque"><span aria-hidden="true">{[...instance][0]?.toUpperCase()}</span>{instance}</span>}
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
        <Publish publication={publication} />
      ) : route.name === "account" ? (
        <main className="page">
          <Account />
        </main>
      ) : route.name === "status" ? (
        <main className="page">
          <div className="page-head"><h1>État</h1></div>
          <Status publication={publishes ? publication : null} />
        </main>
      ) : route.name === "settings" ? (
        <Settings key={route.section} section={route.section} publication={publishes ? publication : null} />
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
      ) : route.name === "map" ? (
        <PhotoMap year={route.year} version={version} />
      ) : route.name === "timeline" ? (
        <Timeline year={route.year} month={route.month} filter={route.filter} version={version} />
      ) : route.name === "folders" || route.name === "folder" ? (
        <Folders id={route.name === "folder" ? route.id : undefined} version={version} onChanged={changed} />
      ) : (
        <main className="page">
          {error && <p className="error">{error}</p>}
          {!canEdit && summary?.total === 0 && (
            <p className="viewer-empty" role="status">
              La photothèque est vide pour l'instant : les photos apparaîtront ici dès leur {editor ? "import" : "publication depuis GalWin"}.
            </p>
          )}
          <Page route={route} version={version} onScan={isOwner ? startScan : undefined} onChanged={changed} />
        </main>
      )}
    </div>
    </div>
    </PanelSlots.Provider>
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
