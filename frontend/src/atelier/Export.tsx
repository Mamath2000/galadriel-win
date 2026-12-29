import { useEffect, useRef, useState } from "react";
import { fmt, photos as nPhotos } from "../library/api";
import { href } from "../router";
import { atelier, missingText, type AtelierPhoto, type ExportGroup, type ExportPreview, type Group, type RunStatus } from "./api";
import { TileImage } from "./Mosaic";

/** Récapitulatif avant l'export (homelab#490) : dossier, fichiers et EXIF de chaque groupe ; ceux à qui il manque un nom ou
 * une année restent dans l'atelier. Les mises de côté des lots terminés partent à l'archive avec l'export. */
export function ExportDialog(p: {
  scope: Group[];
  waiting: number; // photos en zone d'attente
  photoOf: (id: string) => AtelierPhoto | undefined;
  onClose: () => void;
  onFix: (g: Group) => void;
  onStarted: (run: RunStatus) => void;
}) {
  const [ids] = useState(() => p.scope.filter((g) => !g.blocked.length).map((g) => g.id));
  const [preview, setPreview] = useState<ExportPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [starting, setStarting] = useState(false);
  const cancel = useRef<HTMLButtonElement>(null);
  const close = useRef(p.onClose);
  close.current = () => !starting && p.onClose();

  useEffect(() => {
    atelier
      .exportPreview(ids) // aucun groupe prêt : seules comptent les mises de côté
      .then(setPreview)
      .catch((e) => setError((e as Error).message));
  }, [ids]);
  useEffect(() => {
    cancel.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close.current();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);

  const made = preview?.groups.filter((g) => ids.includes(g.id)) ?? [];
  const total = made.reduce((n, g) => n + g.files.length, 0);
  const archived = preview?.discarded.reduce((n, d) => n + d.count, 0) ?? 0;
  const can = !!preview && preview.exiftool && !preview.running && (total > 0 || archived > 0);

  const execute = async () => {
    setStarting(true);
    setError(null);
    try {
      p.onStarted(await atelier.execute(ids));
    } catch (e) {
      setError((e as Error).message);
      setStarting(false);
    }
  };

  return (
    <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close.current()}>
      <div className="dialog at-export" role="dialog" aria-modal="true" aria-labelledby="at-export-title">
        <div>
          <h2 id="at-export-title">Exporter vers la bibliothèque</h2>
          <p className="dialog-sub">Chaque groupe devient un dossier. Les originaux et leurs JSON partent dans l'archive ; une vidéo est déplacée telle quelle, en un seul exemplaire.</p>
        </div>
        <div className="at-export-rows">
          {p.scope.map((g) => {
            const cover = p.photoOf(g.photos[0]);
            const x = made.find((m) => m.id === g.id);
            return (
              <div key={g.id} className="at-export-row">
                <span className="at-export-cover" aria-hidden="true">{cover && <TileImage photo={cover} />}</span>
                <div className="at-grow">
                  {g.path && !g.blocked.length ? <code>{g.path}/</code> : <span className="at-name">{g.name}</span>}
                  <span className="at-meta">{g.blocked.length ? `${nPhotos(g.photos.length)}, reste dans l'atelier` : x ? summary(x) : "…"}</span>
                  {x?.exists && <span className="at-meta">Dossier déjà dans la bibliothèque : la numérotation continue à {x.first}.</span>}
                  {x && x.skipped.length > 0 && (
                    <span className="at-warn">Restent dans l'atelier : {x.skipped.map((s) => `${s.name} (${s.reason})`).join(", ")}.</span>
                  )}
                  {g.blocked.length > 0 && !missingText(g) && <span className="at-warn">{g.blocked.join(" ; ")}.</span>}
                </div>
                {g.blocked.length > 0 && (
                  <button type="button" className="btn small at-fix" disabled={starting} onClick={() => p.onFix(g)}>
                    {missingText(g) ? `Compléter : ${missingText(g)}` : "Modifier"}
                  </button>
                )}
              </div>
            );
          })}
        </div>
        {p.waiting > 0 && (
          <p className="at-warn">
            {nPhotos(p.waiting)} en zone d'attente : {p.waiting > 1 ? "elles ne sont pas exportées et restent" : "elle n'est pas exportée et reste"} dans l'atelier.
          </p>
        )}
        {archived > 0 && (
          <p className="at-meta">
            Partent aussi à l'archive, sans être exportées : {nPhotos(archived).toLowerCase()} mises de côté (
            {preview!.discarded.map((d) => `${d.lot} : ${d.count}`).join(", ")}), dont le lot n'a plus rien à valider.
          </p>
        )}
        {preview && !preview.exiftool && <p className="error">exiftool est absent : l'export est impossible.</p>}
        {preview?.running && <p className="at-warn">Un export est déjà en cours.</p>}
        {error && <p className="error">{error}</p>}
        <div className="dialog-actions">
          <button ref={cancel} type="button" className="btn" disabled={starting} onClick={() => close.current()}>Annuler</button>
          <button type="button" className="btn primary" disabled={!can || starting} onClick={execute}>
            {starting ? "Démarrage…" : total || !archived ? `Exporter ${nPhotos(total).toLowerCase()}` : "Archiver les mises de côté"}
          </button>
        </div>
      </div>
    </div>
  );
}

/** « 12 photos, 001 à 012 · EXIF conservé, 3 copiées sans ré-encodage ». */
function summary(g: ExportGroup): string {
  const rank = (file: string) => file.split(" - ").pop()!.replace(/\.[^.]+$/, "");
  const n = g.files.length;
  const kept = g.files.filter((f) => f.phone).length;
  const copied = g.files.filter((f) => f.copied).length;
  return [
    n ? `${nPhotos(n)}, ${rank(g.files[0].file)}${n > 1 ? ` à ${rank(g.files[n - 1].file)}` : ""}` : "Aucune photo",
    kept === n ? "EXIF conservé" : kept ? `EXIF conservé pour ${fmt(kept)}, effacé pour ${fmt(n - kept)}` : "EXIF effacé, date et lieu écrits",
    copied ? `${fmt(copied)} sans ré-encodage` : null,
  ]
    .filter(Boolean)
    .join(" · ");
}

/** Export en cours, puis compte rendu du dernier (depuis le démarrage du serveur). */
export function RunReport({ run }: { run: RunStatus }) {
  const s = run.status;
  if (!s) return null;
  if (run.running)
    return (
      <section className="at-report" aria-live="polite">
        <div className="at-grow">
          <strong>Export en cours : {fmt(s.done)} sur {fmt(s.total)}</strong>
          <span>{s.current ?? "Préparation…"}</span>
          <div className="at-bar"><div style={{ width: `${(s.done / Math.max(1, s.total)) * 100}%` }} /></div>
        </div>
      </section>
    );
  const exported = s.groups.reduce((n, g) => n + g.exported.length, 0);
  const failed = s.groups.flatMap((g) => g.failed.map((f) => ({ ...f, group: g.name })));
  return (
    <section className={`at-report${s.error || failed.length ? " bad" : ""}`} role="status">
      <div className="at-grow">
        <strong>
          {s.error ? "Export interrompu" : "Dernier export"} : {nPhotos(exported).toLowerCase()} dans la bibliothèque
          {failed.length > 0 && `, ${fmt(failed.length)} en échec`}
          {s.discarded > 0 && `, ${fmt(s.discarded)} mise(s) de côté archivée(s)`}
        </strong>
        {s.error && <span className="error">{s.error}</span>}
        {s.groups.filter((g) => g.exported.length).map((g) => (
          <span key={g.id}>{g.path}/ : {nPhotos(g.exported.length).toLowerCase()}</span>
        ))}
        {failed.map((f) => (
          <span key={f.id} className="error">{f.group} · {f.name} : {f.error} (restée dans l'atelier)</span>
        ))}
        {s.lots_removed.length > 0 && <span>Lots terminés, retirés de l'atelier : {s.lots_removed.join(", ")}.</span>}
        {s.warnings.map((w, i) => <span key={i} className="at-warn">{w}</span>)}
      </div>
      <a className="btn" href={href({ name: "years" })}>Bibliothèque</a>
    </section>
  );
}
