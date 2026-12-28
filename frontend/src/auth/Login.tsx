import { useEffect, useState } from "react";
import { auth, authMessage, type AuthStatus } from "./api";
import { Brand } from "./Brand";
import { Forgot } from "./Forgot";
import { PasskeyLogin, passkeysHere } from "./Passkeys";

interface Props {
  status: AuthStatus | null;
  onLogin: () => void;
  badge?: string;
  /** Que faire quand aucun compte n'existe encore. */
  noAccounts: React.ReactNode;
}

export function Login({ status: given, onLogin, badge, noAccounts }: Props) {
  const [status, setStatus] = useState(given);
  const [forgot, setForgot] = useState(false);
  // session expirée pendant l'utilisation : l'écran s'affiche sans avoir redemandé l'état du serveur
  useEffect(() => {
    if (!given) auth.status().then(setStatus).catch(() => undefined);
  }, [given]);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // un cookie « Secure » est refusé par le navigateur en http : la connexion réussirait sans jamais tenir
  const insecure = !!status?.cookie_secure && location.protocol === "http:";

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await auth.login(username, password);
      onLogin();
    } catch (err) {
      setError(authMessage(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  if (forgot) return <Forgot onBack={() => setForgot(false)} />;
  return (
    <div className="auth-screen">
      <form className="auth-card" onSubmit={submit}>
        <div className="auth-brand">
          <Brand badge={badge} size={26} />
        </div>
        <h1>Connexion</h1>
        {status?.no_accounts && <p className="notice">{noAccounts}</p>}
        {insecure && (
          <p className="error" role="alert">
            Cette adresse est en http alors que le cookie de connexion est réservé au https : la connexion ne tiendra pas.
          </p>
        )}
        <label>
          Identifiant
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" autoCapitalize="none" autoFocus required />
        </label>
        <label>
          Mot de passe
          <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
        </label>
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <button className="btn primary wide" type="submit" disabled={busy || !username || !password}>
          {busy ? "Connexion…" : "Se connecter"}
        </button>
        {passkeysHere(status?.passkey_origin) && <PasskeyLogin onLogin={onLogin} />}
        {/* pas dans la console : un gestionnaire se dépanne en ligne de commande, sur le serveur */}
        {status?.mail && !badge && (
          <button className="auth-link" type="button" onClick={() => setForgot(true)}>Mot de passe oublié ?</button>
        )}
      </form>
    </div>
  );
}
