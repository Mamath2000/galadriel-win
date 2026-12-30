import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "./auth/AuthProvider";
import { PrintsStatus } from "./duplicates/Twins";
import { Icon, Logo, type IconName } from "./icons";
import { fmt, photos, type ScanStatus, type Summary } from "./library/api";
import { store } from "./library/folderParts";
import { ScanReport } from "./library/ScanReport";
import { toPublish, type Publication } from "./library/usePublication";
import { href, type Route } from "./router";
import { MEDIUM, NARROW, useMedia } from "./useMedia";
import "./menu.css";

type Entry = { label: string; icon: IconName; route: Route; match: Route["name"][]; n?: number };

interface Props {
  route: Route;
  summary: Summary | null;
  scan: ScanStatus | null;
  error: string | null;
  onScan: () => void;
  onIndex: () => void; // la bulle de l'index s'ouvre : son état est relu
  online: boolean; // relié à un serveur, ou sur le site
  publication: Publication | null; // null : ce compte ou cette fenêtre ne publie pas
  open: boolean; // tiroir, en fenêtre étroite
  onClose: () => void;
}

/** Menu de gauche, le même sur tous les écrans (homelab#536). En icônes à la demande, d'office en fenêtre moyenne ; un
 * tiroir en fenêtre étroite. Chaque entrée suit le rôle du compte, que le serveur vérifie aussi. */
export function Menu(p: Props) {
  const { canEdit, isOwner, editor } = useAuth();
  const narrow = useMedia(NARROW);
  const medium = useMedia(MEDIUM);
  // un choix par largeur de fenêtre : déplier le menu sur un petit écran ne change rien au grand
  const key = medium ? "gal.menu.medium" : "gal.menu";
  const [, redraw] = useState(0);
  const saved = store.get(key);
  const mini = !narrow && (saved ? saved === "mini" : medium);
  const fold = (on: boolean) => {
    store.set(key, on ? "mini" : "full");
    redraw((n) => n + 1);
  };

  const { route, onClose } = p;
  // le premier écran : État dans GalWin (comme au lancement, main.tsx), Explorer sur le site
  const home: Route = editor && isOwner ? { name: "status" } : { name: "years" };
  useEffect(() => onClose(), [route, onClose]);
  useEffect(() => {
    if (!p.open) return;
    const on = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  }, [p.open, onClose]);

  const groups: { title: string; entries: Entry[] }[] = [
    {
      title: "Regarder",
      entries: [
        { label: "Explorer", icon: "explorer", route: { name: "years" }, match: ["years", "year"], n: p.summary?.total },
        { label: "Chronologie", icon: "timeline", route: { name: "timeline" }, match: ["timeline"] },
        { label: "Dossiers", icon: "folders", route: { name: "folders" }, match: ["folders", "folder"] },
        ...(editor ? [] : [{ label: "Carte", icon: "map", route: { name: "map" }, match: ["map"] } satisfies Entry]),
        ...(canEdit ? [{ label: "Personnes", icon: "people", route: { name: "people" }, match: ["people"] } satisfies Entry] : []),
      ],
    },
    {
      title: "Travailler",
      entries: [
        ...(canEdit
          ? [{ label: "Atelier", icon: "atelier", route: { name: "atelier" }, match: ["atelier", "atelier-lot", "atelier-edit", "atelier-group", "atelier-review"] } satisfies Entry]
          : []),
        { label: "À dater", icon: "undated", route: { name: "undated" }, match: ["undated"], n: p.summary?.no_date },
        ...(canEdit
          ? ([
              { label: "Doublons", icon: "duplicates", route: { name: "duplicates" }, match: ["duplicates"] },
              { label: "Corbeille", icon: "trash", route: { name: "trash" }, match: ["trash"] },
              { label: "Historique", icon: "history", route: { name: "history" }, match: ["history"] },
            ] satisfies Entry[])
          : []),
      ],
    },
    {
      title: "Partager",
      entries: p.online
        ? [
            ...(isOwner ? [{ label: "Partages", icon: "shares", route: { name: "shares" }, match: ["shares", "share-form"] } satisfies Entry] : []),
            { label: "Partagés avec moi", icon: "received", route: { name: "my-shares" }, match: ["my-shares"] },
          ]
        : [],
    },
  ];

  const row = (e: Entry) => (
    <a key={e.label} className="menu-row" href={href(e.route)} onClick={onClose} title={mini ? e.label : undefined} aria-current={e.match.includes(route.name) ? "page" : undefined}>
      <Icon name={e.icon} />
      <span className="menu-label">{e.label}</span>
      {e.n !== undefined && <span className="menu-n">{fmt(e.n)}</span>}
    </a>
  );

  return (
    <>
      {narrow && p.open && <button className="drawer-backdrop" aria-label="Fermer le menu" onClick={onClose} />}
      <nav className={`menu${mini ? " icons" : ""}${p.open ? " open" : ""}`} aria-label="Menu principal">
        <div className="menu-head">
          {mini ? (
            <button className="menu-fold" onClick={() => fold(false)} aria-label="Déplier le menu" title="Déplier le menu">
              <Logo />
            </button>
          ) : (
            <>
              <a className="menu-brand" href={href(home)} onClick={onClose} aria-current={route.name === "status" ? "page" : undefined}>
                <Logo />
                Galadriel
              </a>
              <button className="menu-fold" onClick={() => (narrow ? onClose() : fold(true))} aria-label={narrow ? "Fermer le menu" : "Réduire le menu en icônes"} title={narrow ? "Fermer le menu" : "Réduire le menu"}>
                <Icon name="fold" size={16} />
              </button>
            </>
          )}
        </div>
        <div className="menu-list">
          {groups
            .filter((g) => g.entries.length)
            .map((g) => (
              <div key={g.title} className="menu-group" role="group" aria-label={g.title}>
                <div className="menu-title" aria-hidden="true">{g.title}</div>
                {g.entries.map(row)}
              </div>
            ))}
        </div>
        <div className="menu-foot">
          {p.publication && <PublishRow publication={p.publication} mini={mini} current={route.name === "publish"} onGo={onClose} />}
          <IndexRow {...p} mini={mini} />
          {isOwner && row({ label: "Paramètres", icon: "settings", route: { name: "settings", section: "about" }, match: ["settings"] })}
        </div>
      </nav>
    </>
  );
}

/** Ce qui attend d'être publié (GalWin relié, propriétaire). Le bouton ouvre l'écran Publier : rien ne part sans aperçu. */
function PublishRow({ publication, mini, current, onGo }: { publication: Publication; mini: boolean; current: boolean; onGo: () => void }) {
  const { preview, status } = publication;
  const link = { href: href({ name: "publish" }), onClick: onGo, "aria-current": current ? ("page" as const) : undefined };
  const n = preview ? toPublish(preview) : 0;

  if (status?.running) {
    const percent = status.step === "send" && status.progress !== null ? `${Math.floor(status.progress)} %` : "";
    return (
      <a className={`menu-row ${status.stuck ? "bad" : "busy"}`} {...link} title={mini ? `${status.stuck ? "Envoi bloqué" : "Publication en cours"} ${percent}` : undefined}>
        <Icon name="publish" />
        <span className="menu-label">{status.stuck ? "Envoi bloqué" : "Publication…"}</span>
        {percent && <span className="menu-n">{percent}</span>}
      </a>
    );
  }
  if (!preview?.pending) {
    const label = preview ? "Tout est publié" : "Publier";
    return (
      <a className={`menu-row${preview ? " ok" : ""}`} {...link} title={mini ? label : undefined}>
        <Icon name={preview ? "done" : "publish"} />
        <span className="menu-label">{label}</span>
      </a>
    );
  }
  const what = n ? `photo${n > 1 ? "s" : ""} à publier` : "Modifications à publier";
  if (mini) {
    return (
      <a className="menu-row" {...link} title={n ? `${fmt(n)} ${what}` : what}>
        <Icon name="publish" />
        <span className="menu-label">{n ? `${fmt(n)} ${what}` : what}</span>
        <span className="menu-badge" aria-hidden="true">{n > 999 ? "999+" : n || ""}</span>
      </a>
    );
  }
  return (
    <div className="menu-publish">
      <div className="menu-pending">
        {n > 0 && <span className="menu-count">{fmt(n)}</span>}
        <div>
          <strong>{what}</strong>
          <span>pas encore sur le serveur</span>
        </div>
      </div>
      <a className="btn primary" {...link}>
        <Icon name="publish" size={16} />
        Publier
      </a>
    </div>
  );
}

/** « 18:42 » aujourd'hui, « 28 déc. » sinon. */
function clock(iso: string): string {
  const d = new Date(iso);
  return d.toDateString() === new Date().toDateString()
    ? d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString("fr-FR", { day: "numeric", month: "short" });
}

/** État de l'index ; au clic, une bulle avec le détail, « Mettre à jour » et « Voir le rapport » (propriétaire). */
function IndexRow({ scan, summary, error, onScan, onIndex, route, mini }: Props & { mini: boolean }) {
  const { canEdit, isOwner, editor } = useAuth();
  const [open, setOpen] = useState(false);
  const [report, setReport] = useState(false);
  const closeReport = useCallback(() => setReport(false), []);
  const box = useRef<HTMLDivElement>(null);

  useEffect(() => setOpen(false), [route]);
  useEffect(() => {
    if (!open) return;
    const on = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !box.current?.contains(e.target as Node)) setOpen(false);
    };
    addEventListener("mousedown", on);
    addEventListener("keydown", on);
    return () => {
      removeEventListener("mousedown", on);
      removeEventListener("keydown", on);
    };
  }, [open]);

  const running = scan?.running ?? false;
  const st = scan?.stats;
  const at = scan?.scanned_at;
  const failed = !running && !!scan?.error;
  const label = running ? (scan?.waiting ? "Index en attente" : "Indexation…") : failed ? "Index en erreur" : at ? "Index à jour" : scan ? "Index à créer" : "Index";
  const side = running ? (st ? fmt(st.seen) : "") : at ? clock(at) : "";
  // le total est celui d'avant ce scan : une bonne approximation, sauf au premier
  const done = running && st && summary?.total ? Math.min(100, (st.seen / summary.total) * 100) : null;
  const changes = st
    ? [
        [st.added, "ajoutées"],
        [st.updated, "mises à jour"],
        [st.renamed, "renommées"],
        [st.removed, editor ? "disparues" : "retirées"],
      ].filter(([n]) => n)
    : [];

  return (
    <div className="menu-index" ref={box}>
      {open && (
        <div className="menu-bubble" role="dialog" aria-label="Index de la bibliothèque">
          <strong>{label}</strong>
          {running && scan?.waiting ? (
            <p role="status">Le serveur termine une autre tâche : l'indexation commencera ensuite.</p>
          ) : running ? (
            <p role="status">{st ? `${fmt(st.seen)} vues, ${fmt(st.added + st.updated)} lues, ${fmt(st.thumbs)} miniatures…` : "Lecture de la bibliothèque…"}</p>
          ) : (
            <p role="status">
              {at ? `Dernier scan le ${new Date(at).toLocaleString("fr-FR", { dateStyle: "long", timeStyle: "short" })}` : "La bibliothèque n'a pas encore été lue"}
              {st && `, ${photos(st.seen).toLowerCase()}`}
              {changes.length > 0 && ` : ${changes.map(([n, what]) => `${fmt(Number(n))} ${what}`).join(", ")}`}.
              {!!st?.errors.length && <span className="error"> {st.errors.length} erreur{st.errors.length > 1 ? "s" : ""}.</span>}
            </p>
          )}
          {(failed || error) && <p className="error">{failed ? scan?.error : error}</p>}
          {canEdit && <PrintsStatus />}
          {isOwner && (
            <div className="menu-acts">
              <button className="btn" onClick={onScan} disabled={running}>Mettre à jour</button>
              <button className="btn" onClick={() => { setOpen(false); setReport(true); }} disabled={running}>Voir le rapport</button>
            </div>
          )}
        </div>
      )}
      <button
        className={`menu-row${running ? " busy" : ""}${failed ? " bad" : ""}`}
        aria-expanded={open}
        title={mini ? [label, side].filter(Boolean).join(", ") : undefined}
        onClick={() => {
          if (!open) onIndex();
          setOpen(!open);
        }}
      >
        <Icon name="index" />
        <span className="menu-label">{label}</span>
        {side && <span className="menu-n">{side}</span>}
        {running && <span className={`menu-progress${done === null ? " unknown" : ""}`} aria-hidden="true"><span style={done === null ? undefined : { width: `${done}%` }} /></span>}
      </button>
      {report && <ScanReport onClose={closeReport} />}
    </div>
  );
}
