import { useCallback, useEffect, useState } from "react";
import { href } from "../router";
import { DELETES, ops, type OpInfo, type UndoCheck } from "./ops";
import "./ops.css";

const KIND: Record<OpInfo["kind"], string> = {
  create_folder: "Dossier créé",
  rename_folder: "Dossier renommé",
  move_folder: "Dossier déplacé",
  merge_folders: "Dossiers fusionnés",
  delete_folder: "Dossier supprimé",
  delete_photos: "Photos supprimées",
  move_photos: "Photos déplacées",
  reorder: "Ordre modifié",
  edit: "Métadonnées modifiées",
  undo: "Annulation",
  missing: "Photos disparues",
};
const STATUS: Record<OpInfo["status"], string> = { running: "En cours", done: "Faite", failed: "Échouée", undone: "Annulée" };
const when = (iso: string) => new Date(iso).toLocaleString("fr-FR", { dateStyle: "medium", timeStyle: "short" });
const day = (iso: string) => new Date(iso).toLocaleDateString("fr-FR", { dateStyle: "long" });

/** Historique des opérations sur les fichiers, avec annulation et restauration depuis la corbeille (homelab#423). */
export function History(p: { folder?: number; photo?: string; version: number; onChanged: () => void }) {
  const [list, setList] = useState<OpInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [checking, setChecking] = useState<{ id: number; check: UndoCheck } | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    ops
      .history({ folder: p.folder, photo: p.photo })
      .then(setList)
      .catch((e) => setError((e as Error).message));
  }, [p.folder, p.photo]);
  useEffect(load, [load, p.version]);

  const ask = async (op: OpInfo) => {
    setNotice(null);
    setError(null);
    try {
      setChecking({ id: op.id, check: await ops.undoCheck(op.id) });
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const undo = async (id: number) => {
    setBusy(true);
    try {
      const r = await ops.undo(id);
      setNotice(`${r.summary} : fait.`);
      setChecking(null);
      load();
      p.onChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const scope = p.folder !== undefined ? "de ce dossier" : p.photo ? "de cette photo" : "";

  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>Historique {scope}</h1>
          <div className="sub">
            Opérations sur les fichiers et modifications de métadonnées, la plus récente d'abord. Une opération s'annule tant que ses
            fichiers n'ont pas changé depuis ; une suppression se restaure tant que vous n'avez pas vidé la{" "}
            <a href={href({ name: "trash" })}>corbeille</a>.
          </div>
        </div>
        {scope && (
          <a className="btn" href={href({ name: "history" })}>
            Tout l'historique
          </a>
        )}
      </div>
      {notice && (
        <div className="toast" role="status">
          {notice}
          <button aria-label="Fermer" onClick={() => setNotice(null)}>
            ×
          </button>
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
      {list && list.length === 0 && <div className="notice">Aucune opération pour l'instant.</div>}
      <ol className="history">
        {list?.map((op) => {
          const isDelete = DELETES.includes(op.kind);
          const c = checking?.id === op.id ? checking.check : null;
          return (
            <li key={op.id} className={`hist-item st-${op.status}`}>
              <div className="hist-main">
                <div className="hist-top">
                  <span className="hist-kind">{KIND[op.kind]}</span>
                  <span className={`hist-status st-${op.status}`}>{STATUS[op.status]}</span>
                  <span className="muted">
                    {when(op.created_at)}
                    {op.user ? ` · ${op.user}` : ""}
                  </span>
                </div>
                <div className="hist-summary">{op.summary}</div>
                <div className="muted small">
                  {[
                    op.files ? `${op.files} fichier${op.files > 1 ? "s" : ""}` : "",
                    op.photos ? `${op.photos} photo${op.photos > 1 ? "s" : ""}` : "",
                    op.undo_of ? `annule l'opération n° ${op.undo_of}` : "",
                    op.undone_by ? `annulée par l'opération n° ${op.undone_by}` : "",
                    isDelete && op.trash_until ? `corbeille jusqu'au ${day(op.trash_until)}` : "",
                    op.purged ? "corbeille vidée" : "",
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </div>
                {op.error && <div className="error small">{op.error}</div>}
                {c && !c.ok && (
                  <div className="hist-problems" role="alert">
                    Annulation impossible :
                    <ul>
                      {c.problems.map((m) => (
                        <li key={m}>{m}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
              <div className="hist-actions">
                {op.undoable && !c && (
                  <button className="btn small" onClick={() => ask(op)} disabled={busy}>
                    {isDelete ? "Restaurer…" : "Annuler…"}
                  </button>
                )}
                {c?.ok && (
                  <>
                    <span className="muted small">{isDelete ? "Remettre les fichiers en place ?" : "Revenir à l'état d'avant ?"}</span>
                    <button className="btn small primary" onClick={() => undo(op.id)} disabled={busy}>
                      {busy ? "…" : "Confirmer"}
                    </button>
                    <button className="btn small" onClick={() => setChecking(null)} disabled={busy}>
                      Non
                    </button>
                  </>
                )}
              </div>
            </li>
          );
        })}
      </ol>
    </>
  );
}
