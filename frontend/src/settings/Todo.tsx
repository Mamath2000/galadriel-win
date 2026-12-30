import type { ReactNode } from "react";
import { useAuth } from "../auth/AuthProvider";
import { count } from "../format";
import { Icon, type IconName } from "../icons";
import type { ScanStatus } from "../library/api";
import { inHost, useHostLinked, useServerInbox, useServerProblem } from "../library/hostWindow";
import { toPublish, type Publication } from "../library/usePublication";
import { href, type Route } from "../router";

interface Item { key: string; icon: IconName; n?: number; title: string; text: ReactNode; go?: { label: string; route: Route }; tone?: "bad" | "quiet" }
interface Props {
  inbox: { photos: number; receiving: number };
  atelier: { lots: number; photos: number };
  scan: ScanStatus;
  publication: Publication | null; // null : ce compte ou cette fenêtre ne publie pas
}

const s = (n: number) => (n > 1 ? "s" : "");
const media = (n: number) => (n > 1 ? "photos ou vidéos" : "photo ou vidéo");

/** « À faire », en tête de l'écran État : ce qui est arrivé, ce qui n'est pas publié, ce qui ne va pas. Chaque carte mène
 * à l'écran qui s'en occupe ; rien ne se lance d'ici. */
export function Todo({ inbox, atelier, scan, publication }: Props) {
  const { canEdit } = useAuth();
  const linked = useHostLinked();
  const problem = useServerProblem();
  const server = useServerInbox(0);
  const items: Item[] = [];
  const open: Route = { name: "atelier" };

  if (problem) items.push({ key: "server", icon: "alert", tone: "bad", title: "Serveur injoignable", text: problem, go: { label: "Voir", route: { name: "settings", section: "server" } } });
  if (scan.error) items.push({ key: "scan", icon: "index", tone: "bad", title: "Index en erreur", text: scan.error, go: { label: "Journal", route: { name: "settings", section: "log" } } });

  if (inbox.photos > 0) {
    items.push({
      key: "inbox", icon: "received", n: inbox.photos, title: `${media(inbox.photos)} dans la boîte d'arrivée`,
      text: canEdit ? "À analyser pour les ranger dans l'Atelier" : "À traiter dans GalWin",
      go: canEdit ? { label: "Ouvrir", route: open } : undefined,
    });
  } else if (inbox.receiving > 0) {
    items.push({ key: "inbox", icon: "received", tone: "quiet", n: inbox.receiving, title: `fichier${s(inbox.receiving)} en réception`, text: "Dans la boîte d'arrivée, bientôt prêts" });
  }
  const coming = server ? server.receiving + server.waiting + server.sending : 0;
  if (coming > 0) {
    items.push({ key: "phones", icon: "received", tone: "quiet", n: coming, title: `fichier${s(coming)} des téléphones en route`, text: "Du serveur vers l'Atelier de ce PC", go: { label: "Suivre", route: open } });
  }
  if (canEdit && atelier.lots > 0) {
    items.push({ key: "atelier", icon: "atelier", n: atelier.photos, title: `${media(atelier.photos)} dans l'Atelier`, text: `${count(atelier.lots)} lot${s(atelier.lots)} à trier, retoucher ou exporter`, go: { label: "Reprendre", route: open } });
  }
  const publish = publishItem(publication);
  if (publish) items.push(publish);

  // « rien à faire » ne se dit qu'une fois tout vérifié : la liaison au serveur et le compte à publier arrivent après
  const checking = (inHost() && linked === null) || (!!publication && !publication.preview && !publication.error);
  return (
    <section className="td" aria-labelledby="td-title">
      <div className="ph-head">
        <h2 id="td-title">À faire</h2>
        {checking && <span className="hint" role="status">Vérification en cours…</span>}
      </div>
      {items.length > 0 ? (
        <ul className="td-list">
          {items.map((i) => (
            <li key={i.key} className={`td-item${i.tone ? ` ${i.tone}` : ""}`}>
              <span className="td-icon"><Icon name={i.icon} size={20} /></span>
              <div className="td-what">
                <strong>{i.n ? <><b>{count(i.n)}</b> {i.title}</> : i.title}</strong>
                <span>{i.text}</span>
              </div>
              {i.go && <a className={`btn${i.tone ? "" : " primary"}`} href={href(i.go.route)}>{i.go.label}</a>}
            </li>
          ))}
        </ul>
      ) : !checking && (
        <div className="td-item ok">
          <span className="td-icon"><Icon name="done" size={20} /></span>
          <div className="td-what">
            <strong>Tout est à jour</strong>
            <span>{publication ? "Aucune photo en attente, tout est publié" : "Aucune photo en attente"}</span>
          </div>
        </div>
      )}
    </section>
  );
}

function publishItem(publication: Publication | null): Item | null {
  if (!publication) return null;
  const { preview, status, error } = publication;
  const base = { key: "publish", icon: "publish" as const };
  const go = (label: string) => ({ label, route: { name: "publish" } as Route });
  if (status?.running) {
    return status.stuck
      ? { ...base, tone: "bad", title: "Envoi bloqué", text: "Le serveur ne reçoit plus les photos", go: go("Voir") }
      : { ...base, tone: "quiet", title: "Publication en cours", text: status.step === "send" && status.progress !== null ? `${Math.floor(status.progress)} % envoyés au serveur` : "Vers le serveur", go: go("Suivre") };
  }
  if (!preview) return error ? { ...base, tone: "bad", title: "Publication : vérification impossible", text: error, go: go("Voir") } : null;
  if (!preview.pending) return null;
  const n = toPublish(preview);
  return n
    ? { ...base, n, title: `${media(n)} à publier`, text: "Pas encore sur le serveur", go: go("Publier") }
    : { ...base, title: "Modifications à publier", text: "Favoris ou dossiers, pas encore sur le serveur", go: go("Publier") };
}
