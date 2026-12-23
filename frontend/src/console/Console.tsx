import { useEffect, useState } from "react";
import { Account } from "../auth/Account";
import { useAuth } from "../auth/AuthProvider";
import { Brand } from "../auth/Brand";
import { Instances } from "./Instances";
import { Journal } from "./Journal";
import { Mails } from "./Mails";
import { Settings } from "./Settings";
import { Syncthing } from "./Syncthing";

const VIEWS = { "": "Instances", mails: "E-mails", syncthing: "Syncthing", reglages: "Réglages", journal: "Journal" } as const;
type View = keyof typeof VIEWS | "compte";

const read = (): View => {
  const name = location.hash.replace(/^#\/?/, "");
  return name === "mails" || name === "syncthing" || name === "reglages" || name === "journal" || name === "compte" ? name : "";
};

/** Coquille de la console : sa propre navigation, sans rien des photothèques. */
export function Console() {
  const { user, logout } = useAuth();
  const [view, setView] = useState<View>(read);
  useEffect(() => {
    const on = () => setView(read());
    addEventListener("hashchange", on);
    return () => removeEventListener("hashchange", on);
  }, []);

  return (
    <div className="shell">
      <header className="topbar">
        <a className="brand cs-brand" href="#/"><Brand badge="Console" /></a>
        <nav className="views" aria-label="Console">
          {(Object.keys(VIEWS) as (keyof typeof VIEWS)[]).map((v) => (
            <a key={v} href={`#/${v}`} aria-current={view === v ? "page" : undefined}>{VIEWS[v]}</a>
          ))}
        </nav>
        <span className="cs-spacer" />
        <div className="user-menu">
          <a className="who" href="#/compte" title="Mon compte">{user.name || user.username}</a>
          <button className="btn" onClick={logout}>Déconnexion</button>
        </div>
      </header>
      <main className="page">
        {view === "journal" ? <Journal /> : view === "mails" ? <Mails /> : view === "syncthing" ? <Syncthing /> : view === "reglages" ? <Settings /> : view === "compte" ? <Account /> : <Instances />}
      </main>
    </div>
  );
}
