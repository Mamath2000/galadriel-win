import { useEffect, useState, type FormEvent } from "react";
import { Brand } from "../auth/Brand";
import "../auth/auth.css";
import { hostServer, hostSetup, type SetupAnswer, type SetupStatus, type SetupValues } from "../library/hostWindow";
import { Server, ServerBenefits } from "./Server";
import "./settings.css";

type Setup = NonNullable<Awaited<ReturnType<typeof hostSetup>>>;
type Folder = "library" | "inbox" | "atelier" | "archive";

const FOLDERS: { key: Folder; label: string; what: string }[] = [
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

/** Premier lancement de GalWin : les dossiers, puis relier le PC au serveur (ou plus tard). Rien n'est pris par défaut. */
export function Install({ initial }: { initial: SetupStatus }) {
  const [setup, setSetup] = useState<Setup | null>(null);
  useEffect(() => {
    void hostSetup().then(setSetup);
  }, []);
  return (
    <div className="shell">
      <div className="top">
        <header className="topbar">
          <span className="brand">
            <Brand />
          </span>
          <span className="in-steps" aria-label="Étapes de l'installation">
            <span aria-current={initial.step === "folders" ? "step" : undefined}>1. Dossiers</span>
            <span aria-current={initial.step === "server" ? "step" : undefined}>2. Serveur</span>
          </span>
        </header>
      </div>
      <main className="page">
        {!setup ? (
          <p className="hint" role="status">Chargement…</p>
        ) : initial.step === "folders" ? (
          <Folders setup={setup} initial={initial} />
        ) : (
          <Link setup={setup} />
        )}
      </main>
    </div>
  );
}

function Folders({ setup, initial }: { setup: Setup; initial: SetupValues }) {
  const [values, setValues] = useState<SetupValues>({
    library: initial.library,
    inbox: initial.inbox,
    atelier: initial.atelier,
    archive: initial.archive,
    archive_mode: initial.archive_mode,
  });
  const [answer, setAnswer] = useState<SetupAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const errors = answer?.errors ?? {};

  const pick = async (key: Folder) => {
    const chosen = await setup.pick(values[key]);
    if (chosen) setValues((v) => ({ ...v, [key]: chosen }));
  };
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const a = await setup.save(values);
    if (a.ok) {
      location.reload(); // le moteur a été relancé avec ces dossiers : étape suivante
      return;
    }
    setAnswer(a);
    setBusy(false);
  };

  return (
    <form className="in-form" onSubmit={submit}>
      <div className="page-head">
        <div>
          <h1>Bienvenue dans GalWin</h1>
          <p className="sub">Choisissez où GalWin range les photos sur ce PC. Ces dossiers ne changent plus ensuite.</p>
        </div>
      </div>
      <div className="in-grid">
        {FOLDERS.map((f) => (
          <section key={f.key} className="ph-card" aria-labelledby={`in-${f.key}`}>
            <h2 id={`in-${f.key}`}>{f.label}</h2>
            <p className="ph-text">{f.what}</p>
            <div className="in-path">
              <code title={values[f.key]}>{values[f.key] || "Aucun dossier choisi"}</code>
              <button className="btn" type="button" disabled={busy} onClick={() => void pick(f.key)}>
                {values[f.key] ? "Changer…" : "Choisir…"}
              </button>
            </div>
            {errors[f.key] && <p className="error" role="alert">{errors[f.key]}</p>}
            {f.key === "archive" && (
              <fieldset className="in-modes">
                <legend>Où garder l'archive</legend>
                {MODES.map((m) => (
                  <label key={m.value}>
                    <input
                      type="radio"
                      name="archive_mode"
                      value={m.value}
                      checked={values.archive_mode === m.value}
                      onChange={() => setValues((v) => ({ ...v, archive_mode: m.value }))}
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
      {answer?.message && <p className="error" role="alert">{answer.message}</p>}
      <div className="ac-actions">
        <button className="btn primary" type="submit" disabled={busy || FOLDERS.some((f) => !values[f.key])}>
          {busy ? "Préparation de la photothèque…" : "Continuer"}
        </button>
      </div>
    </form>
  );
}

function Link({ setup }: { setup: Setup }) {
  const [paired, setPaired] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    const server = hostServer();
    const load = () => void server?.status().then((l) => setPaired(l.paired)).catch(() => {});
    load();
    const t = window.setInterval(load, 3_000);
    return () => window.clearInterval(t);
  }, []);
  const finish = async () => {
    setBusy(true);
    const a = await setup.finish();
    if (a.ok) {
      location.reload();
      return;
    }
    setError(a.message);
    setBusy(false);
  };
  return (
    <div className="in-form">
      <div className="page-head">
        <div>
          <h1>Relier ce PC à un serveur (facultatif)</h1>
          <p className="sub">
            GalWin fonctionne seul sur ce PC. Un serveur Galadriel, chez vous ou en ligne, ajoute ce que ce PC ne peut
            pas faire seul. Vous pourrez le relier plus tard, depuis Paramètres › Serveur.
          </p>
        </div>
      </div>
      <ServerBenefits />
      <Server intro />
      {error && <p className="error" role="alert">{error}</p>}
      <div className="ac-actions">
        <button className={paired ? "btn primary" : "btn"} type="button" disabled={busy} onClick={() => void finish()}>
          {paired ? "Terminer" : "Plus tard"}
        </button>
      </div>
    </div>
  );
}
