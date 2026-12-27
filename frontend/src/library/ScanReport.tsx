import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useAuth } from "../auth/AuthProvider";
import { href } from "../router";
import { fmt, library, photos, type FoundPhoto, type ScanReport as Report } from "./api";
import { FoundPhotos } from "./FoundPhotos";

const when = (iso: string) => new Date(iso).toLocaleString("fr-FR", { dateStyle: "long", timeStyle: "short" });

/** Rapport du dernier scan : ce qu'il a trouvé de changé dans les fichiers, avec les miniatures. */
export function ScanReport({ onClose }: { onClose: () => void }) {
  const { editor } = useAuth();
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState<string | null>(null);
  const close = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    library.scanReport().then(setReport).catch((e) => setError((e as Error).message));
    close.current?.focus();
  }, []);
  useEffect(() => {
    // la visionneuse, ouverte par-dessus (`?photo=`), a sa propre touche Échap
    const on = (e: KeyboardEvent) => e.key === "Escape" && !location.hash.includes("photo=") && onClose();
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  }, [onClose]);

  const found = report?.found ?? null;
  const fresh = !!found && found.at === report?.scanned_at;
  const missing: FoundPhoto[] = found?.missing.map((p) => ({ ...p, trash: found.trash })) ?? [];
  const sections: { title: string; list: FoundPhoto[]; total: number; note?: React.ReactNode; caption?: (p: FoundPhoto) => string }[] = found
    ? [
        {
          title: "Disparues",
          list: missing,
          total: found.counts.missing,
          note: editor ? (
            <>
              Supprimées hors de GalWin : il n'y a plus de fichier à restaurer. Leur fiche est dans la{" "}
              <a href={href({ name: "trash" })} onClick={onClose}>corbeille</a>, sauf si vous l'avez vidée.
            </>
          ) : (
            "Elles ne sont plus dans la bibliothèque reçue."
          ),
        },
        { title: "Ajoutées", list: found.added, total: found.counts.added },
        { title: "Modifiées", list: found.updated, total: found.counts.updated },
        { title: "Renommées ou déplacées", list: found.renamed, total: found.counts.renamed, caption: (p: FoundPhoto) => `avant : ${p.from}` },
      ].filter((s) => s.total > 0)
    : [];

  // hors de la barre latérale, dont l'empilement laisserait la page passer par-dessus
  return createPortal(
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog report" role="dialog" aria-modal="true" aria-labelledby="report-title" onClick={(e) => e.stopPropagation()}>
        <h2 id="report-title">Rapport de scan</h2>
        {error && <p className="error" role="alert">{error}</p>}
        {report && (
          <p className="dialog-sub">
            {!report.scanned_at
              ? "Aucun rapport pour l'instant : lancez « Mettre à jour l'index »."
              : fresh
                ? `Scan du ${when(report.scanned_at)} : ${photos(report.seen).toLowerCase()} vues.`
                : `Scan du ${when(report.scanned_at)} : ${photos(report.seen).toLowerCase()} vues, rien de changé.${found ? ` Voici ce qu'avait trouvé celui du ${when(found.at)}.` : ""}`}
          </p>
        )}
        <div className="report-body">
          {!!report?.errors.length && (
            <section>
              <h3>Erreurs ({report.errors.length})</h3>
              <ul className="report-errors">
                {report.errors.map((e, i) => <li key={i}>{e}</li>)}
              </ul>
            </section>
          )}
          {sections.map((s) => (
            <section key={s.title}>
              <h3>{s.title} ({fmt(s.total)})</h3>
              {s.note && <p className="muted small">{s.note}</p>}
              <FoundPhotos list={s.list} total={s.total} caption={s.caption} />
            </section>
          ))}
          {!!found?.folders.length && (
            <section>
              <h3>Dossiers renommés ou déplacés ({fmt(found.counts.folders)})</h3>
              <ul className="report-errors">
                {found.folders.map((f) => <li key={f.from}>{f.from} → {f.to}</li>)}
              </ul>
            </section>
          )}
        </div>
        <div className="dialog-actions">
          <button ref={close} type="button" className="btn" onClick={onClose}>Fermer</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
