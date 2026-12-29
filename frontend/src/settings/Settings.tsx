import { useState } from "react";
import { Accounts } from "../auth/Accounts";
import { useAuth } from "../auth/AuthProvider";
import { hostFolders, hostServer, useHostReady, useHostUpdate } from "../library/hostWindow";
import { href, type SettingsSection } from "../router";
import { Folders } from "./Folders";
import { InstanceSync } from "./InstanceSync";
import { Log } from "./Log";
import { Security } from "./Security";
import { Server } from "./Server";
import { Status } from "./Status";
import "./settings.css";

const SECTIONS: { name: SettingsSection; label: string; what: string; screen: () => JSX.Element }[] = [
  { name: "users", label: "Utilisateurs", what: "Comptes et rôles", screen: Accounts },
  { name: "security", label: "Sécurité", what: "Double authentification", screen: Security },
  { name: "sync", label: "Synchro mobile", what: "Activation, téléphones", screen: InstanceSync },
  { name: "status", label: "État", what: "Photos, partages, espace", screen: Status },
  { name: "log", label: "Journal", what: "Notifications et erreurs", screen: Log },
];
// Dans GalWin, l'instance est celle du PC : ses comptes et sa synchro mobile ne servent pas (c'est le serveur qui les
// a) ; à la place, relier ce PC au serveur, et ses dossiers.
const SERVER: (typeof SECTIONS)[number] = { name: "server", label: "Serveur", what: "Relier ce PC au serveur", screen: Server };
const FOLDERS: (typeof SECTIONS)[number] = { name: "folders", label: "Dossiers", what: "Emplacements, archive", screen: Folders };
const ON_THIS_PC: SettingsSection[] = ["status", "log"];

/** Paramètres de l'instance (propriétaire) : les sections à gauche, l'écran à droite. Ce qui est propre à un utilisateur
 *  est dans Mon compte. */
export function Settings({ section }: { section: SettingsSection }) {
  const { instance, version } = useAuth();
  useHostReady();
  const sections = hostServer() ? [SERVER, ...(hostFolders() ? [FOLDERS] : []), ...SECTIONS.filter((s) => ON_THIS_PC.includes(s.name))] : SECTIONS;
  const current = sections.find((s) => s.name === section) ?? sections[0];
  const Screen = current.screen;
  return (
    <main className="page">
      <div className="page-head">
        <div>
          <div className="crumb">Paramètres{instance ? ` de ${instance}` : ""}</div>
          <h1>{current.label}</h1>
        </div>
      </div>
      <div className="st-layout">
        <nav className="st-nav" aria-label="Sections des paramètres">
          {sections.map((s) => (
            <a key={s.name} href={href({ name: "settings", section: s.name })} aria-current={s.name === section ? "page" : undefined}>
              <strong>{s.label}</strong>
              <span>{s.what}</span>
            </a>
          ))}
          <Version site={version} />
        </nav>
        <div className="st-body"><Screen /></div>
      </div>
    </main>
  );
}

/** Version installée ; dans GalWin, chercher une mise à jour tout de suite et l'installer (homelab#535), même après un
 *  « Plus tard » dans le bandeau. */
function Version({ site }: { site: string | null }) {
  const update = useHostUpdate();
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; answer: string } | null>(null);
  if (!update) return site ? <p className="hint">Galadriel {site}</p> : null;
  const { current, latest, page, running, progress, message } = update.state;
  const { check } = update;
  const search = async () => {
    if (!check) return;
    setChecking(true);
    setResult(null);
    setResult(await check());
    setChecking(false);
  };
  return (
    <div className="st-version" role="status">
      <p className="hint">GalWin {current}</p>
      {running ? (
        <p className="hint">Téléchargement de GalWin {latest}… {progress ?? 0} %. GalWin va se fermer, puis se rouvrir tout seul.</p>
      ) : (
        check && (
          <>
            {latest && <p className="hint">GalWin {latest} est disponible.{page && <> <a href={page} target="_blank" rel="noreferrer">Nouveautés</a></>}</p>}
            {message && <p className="hint error">{message}</p>}
            {result?.answer && !(result.ok && latest) && <p className={result.ok ? "hint" : "hint error"}>{result.answer}</p>}
            {latest && <button className="btn small primary" onClick={update.install}>Installer et rouvrir</button>}
            <button className="btn small" disabled={checking} onClick={() => void search()}>{checking ? "Recherche…" : "Rechercher une mise à jour"}</button>
          </>
        )
      )}
    </div>
  );
}
