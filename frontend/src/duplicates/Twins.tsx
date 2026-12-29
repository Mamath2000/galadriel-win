import { useEffect, useRef, useState } from "react";
import { atelier, type AtelierPhoto } from "../atelier/api";
import { fmt, library } from "../library/api";
import { duplicates, type PrintJob, type Twin } from "./api";
import "./duplicates.css";

/** Photos de l'atelier peut-être déjà dans la bibliothèque (homelab#515) : un avertissement, qui ne bloque rien. */

const percent = (t: Twin) => `${Math.round(t.score * 100)} %`;
const folderOf = (t: Twin) => t.rel.split("/").slice(0, -1).join("/") || "racine de la bibliothèque";

/** Relit `read` en boucle, plus souvent pendant un calcul. Une lecture en échec garde la dernière réponse. */
export function usePoll<T>(read: () => Promise<T>, busy: (v: T) => boolean, fast: number, slow: number): [T | null, (v: T) => void] {
  const [value, setValue] = useState<T | null>(null);
  const args = useRef({ read, busy });
  args.current = { read, busy };
  useEffect(() => {
    let live = true;
    let timer = 0;
    const tick = async () => {
      const next = await args.current.read().catch(() => null);
      if (!live) return;
      if (next !== null) setValue(next);
      timer = window.setTimeout(tick, next !== null && args.current.busy(next) ? fast : slow);
    };
    void tick();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [fast, slow]);
  return [value, setValue];
}

export interface Twins {
  of: (photo: string) => Twin[];
  /** Aucun scan n'a encore calculé les empreintes : rien ne peut être signalé. */
  missing: boolean;
}

export function useTwins(): Twins {
  const [state] = usePoll(duplicates.atelier, (s) => s.job.running, 3000, 15000);
  return { of: (id) => state?.matches[id] ?? [], missing: state !== null && !state.job.started };
}

/** Sur une vignette de Trier et grouper. */
export function TwinBadge({ photo, twins, onOpen }: { photo: AtelierPhoto; twins: Twin[]; onOpen: () => void }) {
  if (!twins.length) return null;
  return (
    <button
      className="dup-badge"
      title={`Peut-être déjà dans la bibliothèque : ${twins[0].rel}`}
      aria-label={`${photo.name} est peut-être déjà dans la bibliothèque : comparer`}
      onClick={(e) => {
        e.stopPropagation();
        onOpen();
      }}
      onKeyDown={(e) => e.stopPropagation()}
    >
      Déjà là ?
    </button>
  );
}

/** Dans la colonne de droite de Retoucher. */
export function TwinNote({ twins, onOpen }: { twins: Twin[]; onOpen: () => void }) {
  if (!twins.length) return null;
  return (
    <button className="dup-note" onClick={onOpen}>
      <img src={library.thumb(twins[0].uid)} alt="" />
      <span>
        <strong>Peut-être déjà dans la bibliothèque</strong>
        <small>{folderOf(twins[0])}</small>
        <small>Cliquer pour comparer</small>
      </span>
    </button>
  );
}

/** La photo de l'atelier à côté de celle de la bibliothèque. Échap ou un clic à côté ferment ; l'écran dessous coupe ses
 * raccourcis tant qu'elle est ouverte. */
export function TwinDialog({ photo, twins, onClose, onAside }: { photo: AtelierPhoto; twins: Twin[]; onClose: () => void; onAside?: () => void }) {
  const [n, setN] = useState(0);
  const close = useRef(onClose);
  close.current = onClose;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close.current();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
  const twin = twins[n] ?? twins[0];
  if (!twin) return null;
  return (
    <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dialog dup" role="dialog" aria-modal="true" aria-labelledby="dup-title">
        <div className="tp-head">
          <div>
            <h2 id="dup-title">Peut-être déjà dans la bibliothèque</h2>
            <p className="dialog-sub">Ressemblance : {percent(twin)}. Un simple avertissement, rien n'est bloqué.</p>
          </div>
          <button type="button" className="icon-btn" aria-label="Fermer" autoFocus onClick={onClose}>×</button>
        </div>
        <div className="dup-cols">
          <figure>
            <img src={atelier.image(photo.id)} alt="Photo de l'atelier" />
            <figcaption><b>Dans l'atelier</b>{photo.name}</figcaption>
          </figure>
          <figure>
            <img src={library.thumb(twin.uid, 1280)} alt="Photo de la bibliothèque" />
            <figcaption><b>Dans la bibliothèque</b>{twin.rel}</figcaption>
          </figure>
        </div>
        {twins.length > 1 && (
          <div className="dup-others" role="group" aria-label="Photos ressemblantes de la bibliothèque">
            {twins.map((t, i) => (
              <button key={t.uid} aria-pressed={t === twin} aria-label={`${t.rel}, ${percent(t)}`} title={t.rel} onClick={() => setN(i)}>
                <img src={library.thumb(t.uid)} alt="" />
              </button>
            ))}
          </div>
        )}
        <div className="dialog-actions">
          {onAside && <button className="btn" onClick={onAside}>Mettre de côté</button>}
          <button className="btn primary" onClick={onClose}>Fermer</button>
        </div>
      </div>
    </div>
  );
}

/** Sous l'état du scan, dans la colonne de gauche. */
export function PrintsStatus() {
  const [job, setJob] = usePoll<PrintJob>(duplicates.job, (j) => j.running, 1500, 5000);
  if (!job) return null;
  if (job.error) return <span className="error">Recherche des doublons interrompue : {job.error}</span>;
  if (!job.running || job.phase === "atelier") return null;
  return (
    <>
      <span role="status">
        {job.phase === "models" ? "Doublons : préparation…" : `Doublons : ${fmt(job.done)} / ${fmt(job.total)} photos analysées`}
      </span>
      <button className="btn small" disabled={job.stopped} title="Reprendra à la prochaine mise à jour de l'index ou au prochain lancement"
        onClick={() => void duplicates.stop().then(setJob, () => undefined)}>
        {job.stopped ? "Arrêt…" : "Arrêter l'analyse"}
      </button>
    </>
  );
}
