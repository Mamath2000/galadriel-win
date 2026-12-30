import { useCallback, useEffect, useRef, useState } from "react";
import { fmt, formatDate, type PhotoItem } from "../library/api";
import { store } from "../library/folderParts";
import { ops } from "../library/ops";
import "../library/ops.css";
import { Tile } from "../library/Tile";
import { useViewer } from "../library/viewer";
import { href } from "../router";
import { duplicates, type Pair, type PairList, type PairPhoto } from "./api";
import { usePoll } from "./Twins";
import "./duplicates.css";

const STEP = 30; // paires montrées à la fois
// ressemblance minimale (%), gardée dans GalWin ; sous MIN, le moteur ne garde pas les paires (`THRESHOLD`)
const MIN = 40;
const MAX = 95;
const MIN_KEY = "galadriel.duplicates.min";
const savedMin = () => Math.min(MAX, Math.max(MIN, Number(store.get(MIN_KEY)) || 60));
const base = (rel: string) => rel.split("/").pop() ?? rel;
const parent = (rel: string) => rel.split("/").slice(0, -1).join("/") || "Bibliothèque";
const weight = (n: number) => (n >= 1e6 ? `${(n / 1e6).toFixed(1)} Mo` : `${Math.ceil(n / 1e3)} ko`).replace(".", ",");
const count = (n: number) => (n === 0 ? "Aucun doublon possible" : n === 1 ? "1 doublon possible" : `${fmt(n)} doublons possibles`);
const keyOf = (p: Pair) => p.photos.map((x) => x.uid).join("-");
const item = (p: PairPhoto): PhotoItem => ({ ...p, name: base(p.rel), folder: parent(p.rel) });

/** Doublons possibles de la bibliothèque (homelab#515, GalWin), par paires : en supprimer une (corbeille), ou répondre
 * « Pas un doublon ». Chaque réponse s'annule. */
export function Duplicates({ version, onChanged }: { version: number; onChanged: () => void }) {
  const viewer = useViewer();
  const [list, setList] = useState<PairList | null>(null);
  const [limit, setLimit] = useState(STEP);
  const [min, setMin] = useState(savedMin);
  const [error, setError] = useState<string | null>(null);
  const [toast, setToast] = useState<{ text: string; undo?: () => Promise<unknown> } | null>(null);
  const [busy, setBusy] = useState(false);
  const [job] = usePoll(duplicates.job, (j) => j.running, 1500, 5000);
  const running = job?.running ?? false;
  const last = useRef(0); // seule la dernière lecture demandée compte

  const load = useCallback(async () => {
    const n = ++last.current;
    try {
      const next = await duplicates.pairs(limit, min / 100);
      if (n === last.current) setList(next);
    } catch (e) {
      if (n === last.current) setError((e as Error).message);
    }
  }, [limit, min]);
  // relue aussi à la fin de l'analyse
  useEffect(() => void load(), [load, version, running]);

  const act = async (run: () => Promise<{ text: string; undo?: () => Promise<unknown> }>) => {
    setBusy(true);
    setError(null);
    setToast(null);
    try {
      setToast(await run());
    } catch (e) {
      setError((e as Error).message);
    }
    await load();
    setBusy(false);
  };
  const remove = (p: PairPhoto) =>
    act(async () => {
      const op = await ops.run({ kind: "delete_photos", uids: [p.uid] });
      onChanged();
      return { text: `« ${base(p.rel)} » est à la corbeille.`, undo: () => ops.undo(op.id).then(onChanged) };
    });
  const refuse = (pair: Pair) =>
    act(async () => {
      const uids = pair.photos.map((p) => p.uid);
      await duplicates.refuse(uids);
      return { text: "Pas un doublon : cette paire ne sera plus proposée.", undo: () => duplicates.refuse(uids, false) };
    });
  const undo = (run: () => Promise<unknown>) =>
    act(async () => {
      await run();
      return { text: "Annulé." };
    });

  const missing = job !== null && !job.started;
  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>Doublons</h1>
          <div className="sub">
            Les photos de la bibliothèque qui se ressemblent, deux par deux, les plus ressemblantes d'abord. Une photo supprimée va à la corbeille, avec
            son RAW et son XMP.
            {list && !missing && ` ${count(list.total)}.`}
          </div>
        </div>
        <label className="dup-min" title="Plus haut : moins de paires, plus sûres. Plus bas : plus de paires, plus de fausses.">
          Ressemblance minimale
          <input
            type="range"
            min={MIN}
            max={MAX}
            step={5}
            value={min}
            aria-valuetext={`${min} %`}
            onChange={(e) => {
              setMin(Number(e.target.value));
              setLimit(STEP);
              store.set(MIN_KEY, e.target.value);
            }}
          />
          <output>{min} %</output>
        </label>
      </div>
      {missing && (
        <div className="notice">Les photos n'ont pas encore été analysées : lancez « Mettre à jour l'index », dans la colonne de gauche d'Explorer.</div>
      )}
      {running && !missing && <div className="notice" role="status">Analyse en cours{job!.phase === "library" && ` (${fmt(job!.done)} / ${fmt(job!.total)} photos)`} : la liste sera complète à la fin.</div>}
      {toast && (
        <div className="toast dup-toast" role="status">
          {toast.text}
          {toast.undo && <button className="undo" onClick={() => void undo(toast.undo!)} disabled={busy}>Annuler</button>}
          <button aria-label="Fermer" onClick={() => setToast(null)}>×</button>
        </div>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      {!list && !error && <p className="muted" role="status">Recherche des doublons…</p>}
      <ol className="dup-pairs">
        {list?.pairs.map((pair) => (
          <li key={keyOf(pair)} className="dup-pair">
            <div className="dup-head">
              <strong>{pair.same ? "Même image" : `Ressemblance : ${Math.min(99, Math.round(pair.score * 100))} %`}</strong>
              <button className="btn small" onClick={() => void refuse(pair)} disabled={busy}>Pas un doublon</button>
            </div>
            <div className="dup-two">
              {pair.photos.map((p) => (
                <figure key={p.uid}>
                  <Tile uid={p.uid} size={1280} label={`Agrandir ${p.rel}`} onOpen={() => viewer.open(p.uid, { items: pair.photos.map(item) })} />
                  <figcaption>
                    <span className="dup-name" title={p.rel}>{base(p.rel)}</span>
                    <a href={href({ name: "folder", id: p.folder_id })}>{parent(p.rel)}</a>
                    <span className="muted">
                      {[formatDate(item(p)), p.width && p.height ? `${p.width} × ${p.height}` : "", weight(p.size)].filter(Boolean).join(" · ")}
                    </span>
                    <span className="muted">
                      {[p.favorite ? "favori" : "", p.tags > 1 ? `${p.tags} tags` : p.tags ? "1 tag" : "aucun tag", p.place].filter(Boolean).join(" · ")}
                    </span>
                  </figcaption>
                  <button className="btn small danger" aria-label={`Supprimer ${p.rel}`} onClick={() => void remove(p)} disabled={busy}>
                    Supprimer celle-ci
                  </button>
                </figure>
              ))}
            </div>
          </li>
        ))}
      </ol>
      {list && list.total > list.pairs.length && (
        <button className="btn" onClick={() => setLimit(limit + STEP)} disabled={busy}>
          Afficher la suite ({fmt(list.total - list.pairs.length)})
        </button>
      )}
    </>
  );
}
