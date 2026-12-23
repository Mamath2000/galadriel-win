import { useEffect, useState } from "react";
import { authMessage } from "../auth/api";
import { hosting, type InstanceInfo } from "./api";
import { count } from "../format";

/** Suppression d'une instance désactivée : alerte s'il y a des photos, à confirmer en recopiant l'identifiant. */
export function DeletePanel({ instance, onDeleted, onClose }: { instance: InstanceInfo; onDeleted: (told: string) => void; onClose: () => void }) {
  const [files, setFiles] = useState<number | null>(null);
  const [typed, setTyped] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    hosting.content(instance.id).then((c) => setFiles(c.files)).catch((e) => setError(authMessage(e)));
  }, [instance.id]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await hosting.remove(instance.id, typed);
      onDeleted(`Instance « ${instance.name} » supprimée. Ses fichiers sont mis de côté dans ${r.moved_to}/, sous les dossiers des instances, des boîtes d'arrivée et des archives.`);
    } catch (err) {
      setError(authMessage(err));
      setBusy(false);
    }
  };

  return (
    <aside className="cs-panel cs-form" aria-label={`Supprimer ${instance.name}`}>
      <form className="auth-form" onSubmit={submit}>
        <h2>Supprimer « {instance.name} »</h2>
        {files === null && !error && <p className="hint">Recherche de photos…</p>}
        {!!files && (
          <p className="error" role="alert">
            Attention : cette instance contient {count(files)} {files > 1 ? "fichiers de photos" : "fichier de photo"}.
          </p>
        )}
        <p className="notice cs-note">
          {count(instance.accounts)} {instance.accounts > 1 ? "comptes seront supprimés" : "compte sera supprimé"}, avec les partages et
          la synchro du téléphone. Les fichiers ne sont pas effacés : ils sont déplacés dans .deleted/, sous les dossiers des
          instances, des boîtes d'arrivée et des archives.
        </p>
        {!!files && (
          <label>
            Recopiez « {instance.id} » pour confirmer
            <input value={typed} onChange={(e) => setTyped(e.target.value)} autoCapitalize="none" autoComplete="off" spellCheck={false} autoFocus />
          </label>
        )}
        {error && <p className="error" role="alert">{error}</p>}
        <div className="cs-foot">
          <button className="btn" type="button" onClick={onClose}>Annuler</button>
          <button className="btn danger" type="submit" disabled={busy || files === null || (files > 0 && typed !== instance.id)}>
            {busy ? "Suppression…" : "Supprimer l'instance"}
          </button>
        </div>
      </form>
    </aside>
  );
}
