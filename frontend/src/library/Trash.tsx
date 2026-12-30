import { useCallback, useEffect, useState } from "react";
import { useAuth } from "../auth/AuthProvider";
import { formatDate, photos, type FoundPhoto, type PhotoItem } from "./api";
import { FoundPhotos } from "./FoundPhotos";
import { ops, type TrashEntry, type TrashPhoto } from "./ops";
import "./ops.css";

const when = (iso: string) => new Date(iso).toLocaleString("fr-FR", { dateStyle: "medium", timeStyle: "short" });
const weight = (n: number) => (n >= 1e9 ? `${(n / 1e9).toFixed(1)} Go` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} Mo` : `${Math.ceil(n / 1e3)} ko`).replace(".", ",");
const total = (list: TrashEntry[]) => list.reduce((n, e) => n + e.count, 0);

/** Le dossier d'où vient une photo, et la fiche d'une disparue. */
const folder = (p: TrashPhoto) => p.rel.split("/").slice(0, -1).join("/") || "Bibliothèque";
const card = (p: TrashPhoto) =>
  p.taken_at === undefined
    ? folder(p)
    : [folder(p), formatDate(p as unknown as PhotoItem), p.favorite ? "favori" : "", p.place, p.description, p.tags?.join(", ")].filter(Boolean).join(" · ");

/** Corbeille de la bibliothèque (GalWin) : ce qui a été supprimé ou a disparu. Elle n'est vidée que d'ici. */
export function Trash({ version, onChanged }: { version: number; onChanged: () => void }) {
  const { isOwner } = useAuth();
  const [list, setList] = useState<TrashEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [asking, setAsking] = useState<TrashEntry[] | null>(null); // à supprimer pour de bon
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    ops.trash().then(setList).catch((e) => setError((e as Error).message));
  }, []);
  useEffect(load, [load, version]);

  const act = async (run: () => Promise<string>) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      setNotice(await run());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setAsking(null);
      load();
    }
  };
  const restore = (e: TrashEntry) =>
    act(async () => {
      const r = await ops.undo(e.id);
      onChanged();
      return `${r.summary} : fait.`;
    });
  const empty = (entries: TrashEntry[]) =>
    act(async () => {
      await ops.emptyTrash(entries.map((e) => e.id));
      return "Corbeille : supprimé pour de bon.";
    });

  const size = list?.reduce((n, e) => n + e.size, 0) ?? 0;
  const files = asking?.filter((e) => e.restorable) ?? [];
  const cards = asking?.filter((e) => !e.restorable) ?? [];
  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>Corbeille</h1>
          <div className="sub">
            Les photos supprimées dans GalWin, à restaurer quand vous voulez, et la fiche de celles qui ont disparu du PC sans passer
            par GalWin. Rien ne s'efface tout seul : vous seul videz la corbeille.
            {!!list?.length && ` ${photos(total(list))}, ${weight(size)}.`}
          </div>
        </div>
        {isOwner && !!list?.length && (
          <button className="btn danger" onClick={() => setAsking(list)} disabled={busy}>
            Vider la corbeille…
          </button>
        )}
      </div>
      {notice && (
        <div className="toast" role="status">
          {notice}
          <button aria-label="Fermer" onClick={() => setNotice(null)}>×</button>
        </div>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      {list?.length === 0 && <div className="notice">La corbeille est vide.</div>}
      <ol className="history trash">
        {list?.map((e) => (
          <li key={e.id} className={e.photos.length > 2 ? "hist-item wide" : "hist-item"}>
            <div className="hist-main">
              <div className="hist-top">
                <span className="hist-kind">{e.restorable ? "Supprimées dans GalWin" : "Disparues du PC"}</span>
                <span className="muted">{[when(e.created_at), e.user].filter(Boolean).join(" · ")}</span>
              </div>
              <div className="hist-summary">{e.summary}</div>
              <div className="muted small">
                {photos(e.count)}
                {e.restorable ? `, ${weight(e.size)}` : " : leur fichier a été supprimé hors de GalWin, il n'y a rien à restaurer ici."}
              </div>
            </div>
            <div className="hist-actions">
              {e.restorable && (
                <button className="btn small" onClick={() => restore(e)} disabled={busy}>Restaurer</button>
              )}
              {isOwner && (
                <button className="btn small" onClick={() => setAsking([e])} disabled={busy}>
                  {e.restorable ? "Supprimer pour de bon…" : "Oublier…"}
                </button>
              )}
            </div>
            <div className="trash-photos">
              <FoundPhotos
                list={e.photos.map((p) => ({ ...p, trash: e.id }))}
                total={e.count}
                caption={(p: FoundPhoto) => card(p as TrashPhoto)}
              />
            </div>
          </li>
        ))}
      </ol>
      {asking && (
        <div className="dialog-backdrop" onClick={() => !busy && setAsking(null)}>
          <div className="dialog" role="alertdialog" aria-modal="true" aria-labelledby="empty-title" onClick={(e) => e.stopPropagation()}>
            <h2 id="empty-title">Supprimer pour de bon ?</h2>
            {files.length > 0 && (
              <p className="dialog-sub">
                {photos(total(files))} et leurs fichiers (RAW compris) effacés de ce PC. Impossible à annuler.
              </p>
            )}
            {cards.length > 0 && (
              <p className="dialog-sub">
                Fiche et miniature de {photos(total(cards)).toLowerCase()} disparue(s) : effacées aussi.
              </p>
            )}
            <div className="dialog-actions">
              <button className="btn" onClick={() => setAsking(null)} disabled={busy} autoFocus>Annuler</button>
              <button className="btn danger" onClick={() => empty(asking)} disabled={busy}>
                {busy ? "En cours…" : "Supprimer pour de bon"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
