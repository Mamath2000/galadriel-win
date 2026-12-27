import { useEffect, useState, type FormEvent } from "react";
import { Brand } from "../auth/Brand";
import "../auth/auth.css";
import { hostServer, hostSetup, type SetupAnswer, type SetupStatus, type SetupValues } from "../library/hostWindow";
import { FOLDERS, FolderFields } from "./FolderFields";
import { Server, ServerBenefits } from "./Server";
import "./settings.css";

type Setup = NonNullable<Awaited<ReturnType<typeof hostSetup>>>;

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
          <p className="sub">Choisissez où GalWin range les photos sur ce PC. Vous pourrez les changer dans Paramètres › Dossiers.</p>
        </div>
      </div>
      <FolderFields values={values} errors={answer?.errors ?? {}} busy={busy} pick={setup.pick} onChange={setValues} />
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
