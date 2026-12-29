import { useEffect, useState } from "react";
import { library, type FoundPhoto, type PublishPhotos, type PublishPreview } from "./api";
import { FoundPhotos } from "./FoundPhotos";
import { hostPublisher, useHostLinked, useServerProblem, type PublishStatus, type PublishStuck } from "./hostWindow";
import type { Publication } from "./usePublication";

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
export function Publish({ publication }: { publication: Publication }) {
  const publisher = hostPublisher();
  const linked = useHostLinked();
  const problem = useServerProblem();
  const { preview, status, error, reload, start } = publication;
  const [listed, setListed] = useState<PublishPhotos | null>(null);
  const [listError, setListError] = useState<string | null>(null);

  // à l'ouverture, recompté : des fichiers ont pu changer hors de GalWin ; les photos sont nommées ensuite
  const [fresh, setFresh] = useState(false);
  useEffect(() => {
    void reload().then(() => setFresh(true));
  }, [reload]);
  useEffect(() => {
    setListed(null);
    setListError(null);
    if (!fresh || !preview?.pending) return;
    let live = true;
    library
      .publishPhotos()
      .then((l) => live && setListed(l))
      .catch((e) => live && setListError((e as Error).message));
    return () => {
      live = false;
    };
  }, [fresh, preview]);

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
      {(error || listError) && <p className="error">{error || listError}</p>}
      {running && (
        <p className="at-meta" role="status">
          {STEPS[status!.step]}
          {status!.step === "send" && status!.progress !== null ? ` ${Math.floor(status!.progress)} %` : ""}
        </p>
      )}
      {running && status!.stuck && <Stuck stuck={status!.stuck} />}
      {!running && status?.message && (
        <p className={status.ok ? "at-meta" : "error"} role="status">
          {status.message}
        </p>
      )}
      {preview && linked !== false && <PreviewList preview={preview} listed={listed} />}
    </main>
  );
}

/** L'envoi n'avance plus : ce qui attend et pourquoi. Rien à annuler d'ici : c'est sur le serveur que cela se règle. */
function Stuck({ stuck }: { stuck: PublishStuck }) {
  const { waiting, names, causes } = stuck;
  const more = waiting - names.length;
  return (
    <section role="status">
      <p className="error">
        <strong>L'envoi n'avance plus.</strong>
        {waiting > 0 && ` Le serveur attend encore ${waiting > 1 ? `${waiting.toLocaleString("fr-FR")} éléments` : "un élément"}.`}
      </p>
      {causes.map((c) => (
        <p key={c} className="error">{c}</p>
      ))}
      {!causes.length && <p className="error">Le serveur ne signale pas de cause : voir l'interface de Syncthing sur le serveur.</p>}
      {names.length > 0 && (
        <ul className="publish-stuck">
          {names.map((n) => (
            <li key={n}>{n}</li>
          ))}
          {more > 0 && <li>et {more.toLocaleString("fr-FR")} autre{more > 1 ? "s" : ""}</li>}
        </ul>
      )}
      <p className="at-meta">L'envoi reprend seul dès que le serveur peut recevoir ; sinon, il s'arrête au bout de 15 minutes. Rien n'est perdu.</p>
    </section>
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
