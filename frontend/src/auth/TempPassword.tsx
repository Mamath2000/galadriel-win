import { useEffect, useState } from "react";
import { copyText } from "./clipboard";

/** Mot de passe temporaire, affiché une seule fois. */
export function TempPassword({ username, password, onClose }: { username: string; password: string; onClose: () => void }) {
  const [copied, setCopied] = useState<"ok" | "failed" | null>(null);
  // Nouveau mot de passe (autre réinitialisation) : le bouton redevient « Copier ».
  useEffect(() => setCopied(null), [username, password]);
  const copy = async () => {
    try {
      await copyText(password);
      setCopied("ok");
    } catch {
      setCopied("failed"); // le mot de passe reste affiché, à recopier
    }
  };
  return (
    <div className="temp-pw" role="status">
      <div>
        Mot de passe temporaire de <strong>{username}</strong> :
        <code>{password}</code>
      </div>
      <div className="hint">Il n'est affiché qu'une seule fois. À la première connexion, l'utilisateur doit en choisir un nouveau.</div>
      <div className="row">
        <button className="btn small" onClick={copy}>{copied === "ok" ? "Copié" : copied === "failed" ? "Copie impossible : à recopier" : "Copier"}</button>
        <button className="btn small" onClick={onClose}>Fermer</button>
      </div>
    </div>
  );
}
