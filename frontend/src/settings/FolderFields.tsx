import type { ReactNode } from "react";
import type { SetupAnswer, SetupValues } from "../library/hostWindow";

export type Folder = "library" | "inbox" | "atelier" | "archive";

export const FOLDERS: { key: Folder; label: string; what: string }[] = [
  {
    key: "library",
    label: "Bibliothèque",
    what: "Les photos terminées, rangées par année et par groupe. C'est elle que « Publier » envoie au serveur. Un dossier qui contient déjà vos photos rangées convient.",
  },
  {
    key: "inbox",
    label: "Boîte d'arrivée",
    what: "Déposez-y les photos à trier (scans, cartes mémoire, copies du téléphone) : l'Atelier les reprend en lots.",
  },
  {
    key: "atelier",
    label: "Atelier",
    what: "Le dossier de travail des lots en cours de tri et de retouche. Si ce PC est relié à un serveur, les photos des téléphones y arrivent aussi : choisissez un dossier vide.",
  },
  {
    key: "archive",
    label: "Archive",
    what: "Les originaux (RAW compris) et leurs réglages, gardés après l'export. Rien n'y est jamais effacé par GalWin.",
  },
];

const MODES: { value: SetupValues["archive_mode"]; label: string; what: string }[] = [
  { value: "local", label: "Sur ce PC", what: "L'archive reste dans le dossier choisi." },
  { value: "both", label: "Sur ce PC et sur le serveur", what: "Une copie part aussi sur le serveur, si ce PC est relié à un serveur." },
  { value: "remote", label: "Sur le serveur", what: "Envoyée au serveur, puis retirée de ce PC (PC relié à un serveur seulement)." },
];

/** Les quatre dossiers de GalWin et le mode d'archive : à l'installation et dans Paramètres › Dossiers. `hint` : à dire
 *  sous un dossier ; `locked` : modes d'archive impossibles pour l'instant. */
export function FolderFields({ values, errors, busy, pick, onChange, hint, locked = [] }: {
  values: SetupValues;
  errors: SetupAnswer["errors"];
  busy: boolean;
  pick: (current: string) => Promise<string>;
  onChange: (values: SetupValues) => void;
  hint?: (key: Folder) => ReactNode;
  locked?: SetupValues["archive_mode"][];
}) {
  const choose = async (key: Folder) => {
    const chosen = await pick(values[key]);
    if (chosen) onChange({ ...values, [key]: chosen });
  };
  return (
    <div className="in-grid">
      {FOLDERS.map((f) => (
        <section key={f.key} className="ph-card" aria-labelledby={`in-${f.key}`}>
          <h2 id={`in-${f.key}`}>{f.label}</h2>
          <p className="ph-text">{f.what}</p>
          <div className="in-path">
            <code title={values[f.key]}>{values[f.key] || "Aucun dossier choisi"}</code>
            <button className="btn" type="button" disabled={busy} onClick={() => void choose(f.key)}>
              {values[f.key] ? "Changer…" : "Choisir…"}
            </button>
          </div>
          {hint?.(f.key)}
          {errors[f.key] && <p className="error" role="alert">{errors[f.key]}</p>}
          {f.key === "archive" && (
            <fieldset className="in-modes" disabled={busy}>
              <legend>Où garder l'archive</legend>
              {MODES.map((m) => (
                <label key={m.value}>
                  <input
                    type="radio"
                    name="archive_mode"
                    value={m.value}
                    disabled={locked.includes(m.value)}
                    checked={values.archive_mode === m.value}
                    onChange={() => onChange({ ...values, archive_mode: m.value })}
                  />
                  <span>
                    {m.label}
                    <span className="hint"> — {m.what}</span>
                  </span>
                </label>
              ))}
              {errors.archive_mode && <p className="error" role="alert">{errors.archive_mode}</p>}
            </fieldset>
          )}
        </section>
      ))}
    </div>
  );
}
