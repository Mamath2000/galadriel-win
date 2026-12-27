import { useCallback, useEffect, useState } from "react";
import { library, type FoundPhoto, type PublishPhotos, type PublishPreview } from "./api";
import { FoundPhotos } from "./FoundPhotos";
import { hostPublisher, useHostLinked, useServerProblem, type PublishStatus } from "./hostWindow";

const STEPS: Record<PublishStatus["step"], string> = {
  "": "",
  check: "Le serveur est-il disponible ?",
  prepare: "Préparation de la bibliothèque…",
  send: "Envoi des photos au serveur…",
  scan: "Le serveur range les photos reçues…",
  done: "Dernières vérifications…",
};

/** « Publier » (GalWin, homelab#508) : ce qui partira vers le serveur depuis la dernière publication, et le bouton qui
 * l'envoie. Les personnes qui regardent les photos sur le serveur ne voient les changements qu'après. */
export function Publish() {
  const publisher = hostPublisher();
  const linked = useHostLinked();
  const problem = useServerProblem();
  const [preview, setPreview] = useState<PublishPreview | null>(null);
  const [listed, setListed] = useState<PublishPhotos | null>(null);
  const [status, setStatus] = useState<PublishStatus | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    const failed = (e: unknown) => setError((e as Error).message);
    library
      .publishPreview()
      .then((p) => {
        setPreview(p);
        setListed(null);
        if (p.pending) library.publishPhotos().then(setListed).catch(failed);
      })
      .catch(failed);
  }, []);

  useEffect(load, [load]);

  // suivi de la publication en cours (aussi après être revenu sur l'écran)
  useEffect(() => {
    if (!publisher) return;
    let stop = false;
    let t: number | undefined;
    const poll = () => {
      publisher
        .status()
        .then((s) => {
          if (stop) return;
          setStatus((before) => {
            if (before?.running && !s.running) load(); // finie : l'aperçu repart de la publication
            return s;
          });
          t = window.setTimeout(poll, s.running ? 1500 : 5000);
        })
        .catch(() => {
          if (!stop) t = window.setTimeout(poll, 5000);
        });
    };
    poll();
    return () => {
      stop = true;
      window.clearTimeout(t);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [load]);

  const start = () => {
    if (!publisher) return;
    setError(null);
    publisher.start().then(setStatus).catch((e) => setError(String(e)));
  };

  const running = !!status?.running;
  return (
    <main className="page">
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>Publier</h1>
          <div className="sub">
            Ce que vous faites ici reste sur ce PC jusqu'à la publication : elle envoie les changements au serveur, où
            votre famille regarde les photos.
          </div>
        </div>
        {publisher && linked !== false && (
          <button className="btn primary" onClick={start} disabled={running || !preview?.pending || !!problem} title={problem || undefined}>
            {running ? "Publication en cours…" : "Publier"}
          </button>
        )}
      </div>
      {!publisher && <p className="error">La publication se fait depuis GalWin, sur le PC du propriétaire.</p>}
      {publisher && linked === false && <p className="at-meta">Ce PC n'est pas relié à un serveur : il n'y a rien à publier.</p>}
      {problem && !running && <p className="error" role="status">{problem} La publication attend.</p>}
      {error && <p className="error">{error}</p>}
      {running && (
        <p className="at-meta" role="status">
          {STEPS[status!.step]}
          {status!.step === "send" && status!.progress !== null ? ` ${Math.floor(status!.progress)} %` : ""}
        </p>
      )}
      {!running && status?.message && (
        <p className={status.ok ? "at-meta" : "error"} role="status">
          {status.message}
        </p>
      )}
      {preview && linked !== false && <PreviewList preview={preview} listed={listed} />}
    </main>
  );
}

function PreviewList({ preview, listed }: { preview: PublishPreview; listed: PublishPhotos | null }) {
  const kept = preview.kept ?? 0;
  const unreadable = !!preview.unreadable?.length && (
    <p className="error" role="status">
      Illisible sur ce PC, donc laissé tel quel sur le serveur : {preview.unreadable.join(", ")}.
    </p>
  );
  if (!preview.pending) {
    return (
      <>
      {unreadable}
      <p className="at-meta">
        Rien de neuf depuis la dernière publication
        {preview.published_at ? ` (${new Date(preview.published_at).toLocaleString("fr-FR")})` : ""}.
      </p>
      </>
    );
  }
  const rows: { label: string; list?: FoundPhoto[]; n: number; note?: string; caption?: (p: FoundPhoto) => string }[] = [
    { label: `${preview.added} photo${preview.added > 1 ? "s ajoutées" : " ajoutée"}`, list: listed?.added, n: preview.added },
    { label: `${preview.modified} photo${preview.modified > 1 ? "s modifiées" : " modifiée"}`, list: listed?.modified, n: preview.modified },
    { label: `${preview.deleted} photo${preview.deleted > 1 ? "s supprimées" : " supprimée"}`, list: listed?.deleted, n: preview.deleted, note: "Retirées du serveur, qui les garde 30 jours dans sa propre corbeille." },
    { label: `${preview.moved} photo${preview.moved > 1 ? "s renommées ou déplacées" : " renommée ou déplacée"}`, list: listed?.moved, n: preview.moved, caption: (p: FoundPhoto) => `avant : ${p.from}` },
  ].filter((r) => r.n > 0);
  return (
    <section aria-label="Ce qui partira">
      {unreadable}
      {preview.first && <p className="at-meta">Première publication : toute la bibliothèque part vers le serveur, ce qui peut être long.</p>}
      <ul className="publish-list">
        {rows.map((r) => (
          <li key={r.label}>
            <strong>{r.label}</strong>
            {r.note && <div className="at-meta">{r.note}</div>}
            {r.list && <FoundPhotos list={r.list} total={r.n} caption={r.caption} />}
          </li>
        ))}
        {preview.renamed.map((r) => (
          <li key={r.from}>
            <strong>Dossier renommé</strong> : {r.from} → {r.to}
          </li>
        ))}
        {kept > 0 && (
          <li className="at-meta">
            {kept > 1 ? `${kept} fichiers du serveur ne viennent pas de ce PC : ils y restent.` : "Un fichier du serveur ne vient pas de ce PC : il y reste."}
          </li>
        )}
        {rows.length === 0 && preview.renamed.length === 0 && <li>Favoris ou informations des dossiers modifiés</li>}
      </ul>
    </section>
  );
}
