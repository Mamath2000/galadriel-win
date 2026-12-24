import { Accounts } from "../auth/Accounts";
import { useAuth } from "../auth/AuthProvider";
import { hostServer, useHostReady, useHostUpdate } from "../library/hostWindow";
import { href, type SettingsSection } from "../router";
import { InstanceSync } from "./InstanceSync";
import { Log } from "./Log";
import { Server } from "./Server";
import { Status } from "./Status";
import "./settings.css";

const SECTIONS: { name: SettingsSection; label: string; what: string; screen: () => JSX.Element }[] = [
  { name: "users", label: "Utilisateurs", what: "Comptes et rôles", screen: Accounts },
  { name: "sync", label: "Synchro mobile", what: "Activation, téléphones", screen: InstanceSync },
  { name: "status", label: "État", what: "Photos, partages, espace", screen: Status },
  { name: "log", label: "Journal", what: "Notifications et erreurs", screen: Log },
];
// Dans GalWin, l'instance est celle du PC : ses comptes et sa synchro mobile ne servent pas (c'est le serveur qui les
// a) ; à la place, relier ce PC au serveur.
const SERVER: (typeof SECTIONS)[number] = { name: "server", label: "Serveur", what: "Relier ce PC au serveur", screen: Server };
const ON_THIS_PC: SettingsSection[] = ["status", "log"];

/** Paramètres de l'instance (propriétaire) : les sections à gauche, l'écran à droite. Ce qui est propre à un utilisateur
 *  est dans Mon compte. */
export function Settings({ section }: { section: SettingsSection }) {
  const { instance } = useAuth();
  useHostReady();
  const update = useHostUpdate();
  const sections = hostServer() ? [SERVER, ...SECTIONS.filter((s) => ON_THIS_PC.includes(s.name))] : SECTIONS;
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
          {update && <p className="hint">GalWin {update.state.current}</p>}
        </nav>
        <div className="st-body"><Screen /></div>
      </div>
    </main>
  );
}
