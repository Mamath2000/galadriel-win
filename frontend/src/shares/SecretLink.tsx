import { useState } from "react";
import { linkOf, shares, type Share } from "./api";
import { copyText } from "./copy";

/** Le lien secret d'un partage, masqué par défaut (homelab#520) : « Afficher le lien » et « Copier » le relisent par sa
 * route dédiée, sans le changer. Il n'est relu qu'au clic, donc toujours celui en cours. */
export function SecretLink({ id, secret }: { id: string; secret: Share["secret"] }) {
  const [link, setLink] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  if (!secret.enabled) return null;
  if (!secret.readable)
    return (
      <span className="hint">
        Ce lien a été créé avant que Galadriel ne garde les liens : il marche toujours, mais ne peut pas être réaffiché. « Nouveau lien » en
        crée un autre ; l'ancien cesse alors de marcher chez ceux qui l'ont reçu.
      </span>
    );

  const read = async (then: (link: string) => Promise<void> | void) => {
    setBusy(true);
    setNote(null);
    try {
      await then(linkOf((await shares.readSecret(id)).link_token));
    } catch (e) {
      const code = (e as Error).message;
      setLink(null);
      setNote(
        code === "no_link" || code === "link_not_kept" || code === "partage introuvable"
          ? "Ce lien vient d'être changé ou supprimé : rouvrez l'écran."
          : `Lien non lu : ${code}`,
      );
    } finally {
      setBusy(false);
    }
  };
  const copy = () =>
    read(async (l) => {
      const ok = await copyText(l);
      if (!ok) setLink(l); // à recopier à la main
      setNote(ok ? "Lien copié." : "Copie impossible : recopiez le lien affiché.");
    });

  return (
    <div className="share-secret-link">
      <div className="row">
        <button type="button" className="btn small" disabled={busy} aria-expanded={link !== null} onClick={() => (link === null ? void read(setLink) : setLink(null))}>
          {link === null ? "Afficher le lien" : "Masquer le lien"}
        </button>
        <button type="button" className="btn small" disabled={busy} onClick={() => void copy()}>Copier</button>
        {note && <span className="hint" role="status">{note}</span>}
      </div>
      {link !== null && <code>{link}</code>}
    </div>
  );
}
