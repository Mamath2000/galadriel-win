import { Accounts } from "../auth/Accounts";
import { useAuth } from "../auth/AuthProvider";
import { hostFolders, hostServer, useHostReady, useHostUpdate } from "../library/hostWindow";
import { href, type SettingsSection } from "../router";
import { About } from "./About";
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
  { name: "about", label: "À propos", what: "Version, dépôt, licence", screen: About },
];
// Dans GalWin, l'instance est celle du PC : ses comptes et sa synchro mobile ne servent pas (c'est le serveur qui les
// a) ; à la place, relier ce PC au serveur, et ses dossiers.
const SERVER: (typeof SECTIONS)[number] = { name: "server", label: "Serveur", what: "Relier ce PC au serveur", screen: Server };
const FOLDERS: (typeof SECTIONS)[number] = { name: "folders", label: "Dossiers", what: "Emplacements, archive", screen: Folders };
const ON_THIS_PC: SettingsSection[] = ["status", "log", "about"];

/** Paramètres de l'instance (propriétaire) : les sections à gauche, l'écran à droite. Ce qui est propre à un utilisateur
 *  est dans Mon compte. */
export function Settings({ section }: { section: SettingsSection }) {
  const { instance, version } = useAuth();
  useHostReady();
  const update = useHostUpdate()?.state;
  const installed = update?.current ?? version;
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
              <span>{s.name !== "about" ? s.what : update?.latest ? `Version ${update.latest} disponible` : installed ? `Version ${installed}` : s.what}</span>
            </a>
          ))}
        </nav>
        <div className="st-body"><Screen /></div>
      </div>
    </main>
  );
}
