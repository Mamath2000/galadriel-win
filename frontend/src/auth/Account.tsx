import { useCallback, useEffect, useState } from "react";
import { MyPhone } from "../settings/MyPhone";
import { href } from "../router";
import "../settings/settings.css";
import { auth, authMessage, ROLE_LABEL, type SessionInfo } from "./api";
import { useAuth } from "./AuthProvider";
import { PasswordForm } from "./PasswordForm";
import { Passkeys } from "./Passkeys";
import { Security } from "./Security";

const when = (iso: string) => new Date(iso + "Z").toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

/** Mon compte : tout ce qui est propre à l'utilisateur connecté (profil, téléphone, notifications, mot de passe, sessions). */
export function Account() {
  const { user, staff, isOwner, instance, logout } = useAuth();
  const [sessions, setSessions] = useState<SessionInfo[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [changed, setChanged] = useState(0); // mot de passe changé : les appareils de confiance sont révoqués

  const load = useCallback(() => {
    auth.sessions().then(setSessions).catch((e) => setError(authMessage(e)));
  }, []);
  useEffect(load, [load]);

  const close = async (s: SessionInfo) => {
    try {
      await auth.closeSession(s.id);
      if (s.current) await logout();
      else load();
    } catch (e) {
      setError(authMessage(e));
    }
  };

  return (
    <div className="account">
      <div className="page-head">
        <div>
          <div className="crumb">Mon compte</div>
          <h1>{user.name || user.username}</h1>
        </div>
        <div className="ac-actions">
          {/* seul accès sur un écran étroit, où la colonne de gauche et son icône sont masquées */}
          {isOwner && <a className="btn" href={href({ name: "settings", section: "about" })}>Paramètres de la photothèque</a>}
          <button className="btn" onClick={logout}>Déconnexion</button>
        </div>
      </div>
      <div className="ac-grid">
        <div className="ac-col ac-wide">
          {staff && <MyPhone />}
          <Security key={changed} onChange={load} />
          <Passkeys />
          <section className="ph-card" aria-labelledby="ac-sessions">
            <h2 id="ac-sessions">Sessions ouvertes</h2>
            {error && <p className="error" role="alert">{error}</p>}
            <ul className="sessions">
              {sessions?.map((s) => (
                <li key={s.id}>
                  <div>
                    <strong>{s.current ? "Cette session" : "Autre navigateur"}</strong>
                    <div className="hint">{s.user_agent?.slice(0, 80) || "Navigateur inconnu"} · {s.ip || "adresse inconnue"}</div>
                    <div className="hint">Ouverte le {when(s.created_at)} · dernière utilisation {when(s.last_seen_at)}</div>
                  </div>
                  <button className="btn small" onClick={() => close(s)}>{s.current ? "Se déconnecter" : "Fermer"}</button>
                </li>
              ))}
            </ul>
          </section>
        </div>
        <div className="ac-col">
          <section className="ph-card" aria-labelledby="ac-profile">
            <h2 id="ac-profile">Profil</h2>
            <dl className="ac-facts">
              <dt>Nom</dt><dd>{user.name || "—"}</dd>
              <dt>Identifiant</dt><dd>{user.username}</dd>
              <dt>E-mail</dt><dd>{user.email || "Aucun"}</dd>
              <dt>Rôle</dt><dd>{ROLE_LABEL[user.profile]}</dd>
              {instance && <><dt>Photothèque</dt><dd>{instance}</dd></>}
              <dt>Compte créé le</dt><dd>{new Date(user.created_at + "Z").toLocaleDateString("fr-FR")}</dd>
            </dl>
            <p className="hint">Ces informations sont modifiées par le propriétaire de la photothèque.</p>
          </section>
          <Notifications />
          <section className="ph-card" aria-labelledby="ac-password">
            <h2 id="ac-password">Mot de passe</h2>
            <PasswordForm onDone={() => {
              load();
              setChanged((n) => n + 1);
            }} />
          </section>
        </div>
      </div>
    </div>
  );
}

function Notifications() {
  const { user, isOwner } = useAuth();
  const [inbox, setInbox] = useState(user.notify_inbox ?? true);
  const [error, setError] = useState<string | null>(null);
  const toggle = async (on: boolean) => {
    setInbox(on);
    setError(null);
    try {
      await auth.notifications(on);
    } catch (e) {
      setInbox(!on);
      setError(authMessage(e));
    }
  };
  return (
    <section className="ph-card" aria-labelledby="ac-notif">
      <h2 id="ac-notif">Notifications par e-mail</h2>
      {isOwner && (
        <label className="check">
          <input type="checkbox" checked={inbox} onChange={(e) => void toggle(e.target.checked)} />
          Une fois par jour, quand de nouvelles photos attendent dans la boîte d'arrivée
        </label>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      <p className="hint">
        {user.email
          ? "Les partages reçus et les alertes de sécurité (nouvelle connexion, mot de passe, double authentification) sont toujours envoyés."
          : "Aucune adresse e-mail sur ce compte : aucun e-mail ne peut partir."}
      </p>
    </section>
  );
}
