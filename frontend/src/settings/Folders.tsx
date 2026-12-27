import { useEffect, useState, type FormEvent } from "react";
import { hostFolders, type FoldersAnswer, type FoldersStatus, type SetupValues } from "../library/hostWindow";
import { FOLDERS, FolderFields, type Folder } from "./FolderFields";

// À faire avant d'enregistrer : GalWin ne déplace aucune photo, il vérifie le nouveau dossier.
const BEFORE: Record<Folder, string> = {
  library: "Copiez-y d'abord toute la bibliothèque, dossiers cachés compris (copier, pas déplacer) : GalWin vérifie que rien ne manque.",
  inbox: "Les photos encore dans l'ancienne boîte d'arrivée ne suivent pas.",
  atelier: "Un dossier vide, et aucun lot en cours dans l'atelier.",
  archive: "Copiez-y d'abord toute l'archive (copier, pas déplacer) : GalWin vérifie que rien ne manque.",
};

/** Paramètres › Dossiers (GalWin, homelab#517) : voir et changer les dossiers de ce PC et le mode d'archive. */
export function Folders() {
  const host = hostFolders();
  const [saved, setSaved] = useState<FoldersStatus | null>(null);
  const [values, setValues] = useState<SetupValues | null>(null);
  const [answer, setAnswer] = useState<FoldersAnswer | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = () =>
    host!
      .status()
      .then((s) => {
        setSaved(s);
        setValues(s);
      })
      .catch((e: unknown) => setError(String(e)));
  useEffect(() => {
    if (host) void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!host) return <p className="hint">Cette page sert dans GalWin, sur le PC du propriétaire.</p>;
  if (error) return <p className="error" role="alert">{error}</p>;
  if (!saved || !values) return <p className="hint" role="status">Chargement…</p>;

  const changed = values.archive_mode !== saved.archive_mode || FOLDERS.some((f) => values[f.key] !== saved[f.key]);
  const confirm = answer?.confirm ?? [];
  const change = (v: SetupValues) => {
    setValues(v);
    setAnswer(null); // la réponse portait sur d'autres choix
  };
  const save = async (confirmed: boolean) => {
    setBusy(true);
    const a = await host.save(values, confirmed);
    if (a.ok) await load();
    setAnswer(a);
    setBusy(false);
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void save(false);
  };

  return (
    <form className="in-form" onSubmit={submit}>
      <FolderFields
        values={values}
        errors={answer?.errors ?? {}}
        busy={busy}
        pick={host.pick}
        onChange={change}
        hint={(key) => values[key] !== saved[key] && <p className="hint">{BEFORE[key]}</p>}
        locked={saved.paired || saved.archive_mode === "remote" ? [] : ["remote"]}
      />
      {answer?.message && (
        <p className={answer.ok ? "ph-text" : "error"} role={answer.ok ? "status" : "alert"}>{answer.message}</p>
      )}
      {confirm.length > 0 ? (
        <div className="sv-unlink-ask" role="group" aria-label="Confirmer le changement">
          <p className="ph-text"><strong>À savoir avant de changer :</strong></p>
          <ul className="sv-list">{confirm.map((c) => <li key={c}>{c}</li>)}</ul>
          <div className="ac-actions">
            <button className="btn danger" type="button" disabled={busy} onClick={() => void save(true)}>
              {busy ? "Changement en cours…" : "Confirmer"}
            </button>
            <button className="btn" type="button" disabled={busy} onClick={() => setAnswer(null)}>Annuler</button>
          </div>
        </div>
      ) : (
        <div className="ac-actions">
          <button className="btn primary" type="submit" disabled={busy || !changed}>
            {busy ? "Vérification et changement…" : "Enregistrer"}
          </button>
          {changed && (
            <button className="btn" type="button" disabled={busy} onClick={() => change(saved)}>Annuler</button>
          )}
        </div>
      )}
    </form>
  );
}
