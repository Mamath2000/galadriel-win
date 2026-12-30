import { useCallback, useEffect, useState, type ReactNode } from "react";
import { ROLE_LABEL, type Profile } from "../auth/api";
import { bytes, count } from "../format";
import { Icon, type IconName } from "../icons";
import { call, type ScanStatus } from "../library/api";
import type { Publication } from "../library/usePublication";
import { href } from "../router";
import { Todo } from "./Todo";

interface InboxInfo { lots: number; photos: number; receiving: number; size: number }
interface UserRow { id: number | null; name: string | null; profile?: Profile; activated?: boolean; last_login_at?: string | null; phone?: string | null; phone_shares?: number; inbox: InboxInfo }
type Part = "library" | "inbox" | "atelier" | "archive" | "state";
interface StatusInfo {
  library: { photos: number; videos: number; videos_size: number; undated: number; favorites: number; folders: number; albums: number; indexed_at: string | null };
  scan: ScanStatus;
  shares: { total: number; active: number; links: number; accesses: number; last_access_at: string | null };
  users: UserRow[];
  atelier: { lots: number; photos: number };
  storage: { parts: Record<Part, number | null>; measuring: boolean; free: number | null; total: number | null };
  backup_running: boolean;
}

const PARTS: [Part, string, string][] = [
  ["library", "Bibliothèque", "corbeille comprise"],
  ["archive", "Archive", "originaux et RAW des lots exportés"],
  ["atelier", "Atelier", "lots ouverts"],
  ["inbox", "Boîte d'arrivée", "photos reçues, lots à ouvrir"],
  ["state", "Miniatures et index", ""],
];
const when = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : "Jamais");

function Figure({ icon, label, n, children }: { icon: IconName; label: string; n: number; children: ReactNode }) {
  return <div><dt><Icon name={icon} size={16} />{label}</dt><dd>{count(n)}</dd><span>{children}</span></div>;
}

/** Paramètres › État, et premier écran de GalWin (`#/etat`, sans le menu des paramètres) : ce qui attend, puis ce que contient l'instance, en nombres. */
export function Status({ publication }: { publication: Publication | null }) {
  const [data, setData] = useState<StatusInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(
    () => call<StatusInfo>("/api/settings/status").then((d) => { setData(d); setError(null); }).catch((e) => setError((e as Error).message)),
    [],
  );
  useEffect(() => void load(), [load]);
  // les tailles se mesurent en tâche de fond
  const measuring = data?.storage.measuring ?? false;
  useEffect(() => {
    const t = window.setInterval(() => void load(), measuring ? 2000 : 30_000);
    return () => window.clearInterval(t);
  }, [load, measuring]);

  if (!data) return error ? <p className="error" role="alert">{error}</p> : <p className="hint">Chargement…</p>;
  const { library: l, shares: s, storage, scan } = data;
  const waiting = data.users.reduce((n, u) => n + u.inbox.photos, 0);
  const receiving = data.users.reduce((n, u) => n + u.inbox.receiving, 0);
  const known = PARTS.map(([p]) => storage.parts[p]).filter((n): n is number => n !== null);
  const used = known.reduce((a, b) => a + b, 0);
  const largest = Math.max(1, ...known);
  const scanErrors = scan.stats?.errors.length ?? 0;
  return (
    <div className="st-stack st-status">
      {error && <p className="error" role="alert">{error}</p>}
      {data.backup_running && <div className="notice" role="status">Sauvegarde en cours : les modifications sont suspendues quelques minutes.</div>}
      <Todo inbox={{ photos: waiting, receiving }} atelier={data.atelier} scan={scan} publication={publication} />
      <dl className="st-tiles">
        <Figure icon="photo" label="Photos" n={l.photos}>{count(l.folders)} dossiers · {count(l.albums)} albums · {count(l.favorites)} favoris</Figure>
        <Figure icon="video" label="Vidéos" n={l.videos}>{l.videos ? bytes(l.videos_size) : "Aucune dans la bibliothèque"}</Figure>
        <Figure icon="undated" label="À dater" n={l.undated}>{l.undated ? <a href={href({ name: "undated" })}>Les dater</a> : "Tout est daté"}</Figure>
        <Figure icon="received" label="Boîte d'arrivée" n={waiting}>{receiving ? `${count(receiving)} fichiers en réception` : "photos et vidéos à ouvrir dans l'Atelier"}</Figure>
        <Figure icon="atelier" label="Atelier" n={data.atelier.photos}>{data.atelier.lots ? `photos et vidéos dans ${count(data.atelier.lots)} ${data.atelier.lots > 1 ? "lots" : "lot"}` : "Aucun lot ouvert"}</Figure>
        <Figure icon="shares" label="Partages actifs" n={s.active}>{count(s.links)} par lien secret · {count(s.accesses)} accès{s.last_access_at ? `, dernier le ${when(s.last_access_at)}` : ""}</Figure>
      </dl>
      <div className="st-cols">
        <section className="acc-list" aria-labelledby="st-users">
          <p className="acc-count" id="st-users">Boîte d'arrivée par utilisateur</p>
          <table className="acc-table">
            <thead><tr><th>Utilisateur</th><th>Téléphone</th><th className="num">Photos</th><th className="num">Lots</th><th className="num">Taille</th><th>Dernière connexion</th></tr></thead>
            <tbody>
              {data.users.map((u) => (
                <tr key={u.id ?? "other"}>
                  <td>
                    <div className="who">{u.name ?? "Autres dépôts"}</div>
                    <div className="hint">{u.profile ? ROLE_LABEL[u.profile] : "lots posés sans téléphone"}</div>
                  </td>
                  <td>{u.phone ? <>{u.phone}<div className="hint">{u.phone_shares} répertoire{(u.phone_shares ?? 0) > 1 ? "s" : ""}</div></> : <span className="hint">—</span>}</td>
                  <td className="num">{count(u.inbox.photos)}{u.inbox.receiving > 0 && <div className="hint">+ {count(u.inbox.receiving)} en réception</div>}</td>
                  <td className="num">{count(u.inbox.lots)}</td>
                  <td className="num">{u.inbox.size ? bytes(u.inbox.size) : "—"}</td>
                  <td>{u.id === null ? "—" : u.activated ? when(u.last_login_at) : "Invitation en attente"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
        <section className="ph-card" aria-labelledby="st-disk">
          <div className="ph-head"><h2 id="st-disk">Espace occupé</h2>{measuring && <span className="hint" role="status">Mesure en cours…</span>}</div>
          <ul className="st-parts">
            {PARTS.map(([p, label, hint]) => (
              <li key={p}>
                <div><span>{label}{hint && <span className="hint"> · {hint}</span>}</span><strong>{storage.parts[p] === null ? "…" : bytes(storage.parts[p]!)}</strong></div>
                <div className="st-bar"><span style={{ width: `${((storage.parts[p] ?? 0) / largest) * 100}%` }} /></div>
              </li>
            ))}
          </ul>
          <p className="hint">{bytes(used)} en tout{storage.free !== null && storage.total !== null ? ` · ${bytes(storage.free)} libres sur ${bytes(storage.total)}` : ""}</p>
          <h3>Index</h3>
          <p className="ph-text">
            {scan.running ? "Indexation en cours…" : `Dernière photo indexée : ${when(l.indexed_at)}`}
          </p>
          {scan.error && <p className="error">{scan.error}</p>}
          {scanErrors > 0 && <p className="error">{scanErrors} fichier{scanErrors > 1 ? "s" : ""} en erreur au dernier scan</p>}
        </section>
      </div>
    </div>
  );
}
