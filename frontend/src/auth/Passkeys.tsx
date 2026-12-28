import { browserSupportsWebAuthn, startAuthentication, startRegistration, WebAuthnError } from "@simplewebauthn/browser";
import { useCallback, useEffect, useState } from "react";
import { auth, authMessage, type Passkeys as State, type SignIn } from "./api";
import { useAuth } from "./AuthProvider";
import { PasswordAgain } from "./Security";

/** Clés d'accès (homelab#419) : seulement si la page est ouverte à l'adresse publique réglée dans la console. */
export const passkeysHere = (origin: string | null | undefined) => !!origin && origin === location.origin && browserSupportsWebAuthn();

/** Geste abandonné ou refusé par l'appareil : à dire autrement qu'une erreur du serveur. */
function message(e: unknown): string {
  if (e instanceof WebAuthnError && e.code === "ERROR_AUTHENTICATOR_PREVIOUSLY_REGISTERED") return "Cet appareil a déjà une clé pour ce compte.";
  if (e instanceof WebAuthnError || (e instanceof Error && e.name === "NotAllowedError")) return "Aucune clé d'accès reçue : demande annulée ou expirée.";
  return authMessage(e);
}

/** Connexion d'un geste, sans identifiant ni mot de passe. */
export function PasskeyLogin({ onLogin }: { onLogin: (answer: SignIn) => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const go = async () => {
    setBusy(true);
    setError(null);
    try {
      onLogin(await auth.passkeyLogin(await startAuthentication({ optionsJSON: await auth.passkeyLoginOptions() })));
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <>
      <button className="btn wide" type="button" disabled={busy} onClick={() => void go()}>{busy ? "En attente de la clé…" : "Se connecter avec une clé d'accès"}</button>
      {error && <p className="error" role="alert">{error}</p>}
    </>
  );
}

const when = (iso: string) => new Date(iso + "Z").toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });

/** Mon compte › Clés d'accès. Rien dans la console ni dans GalWin. */
export function Passkeys() {
  const { user, editor } = useAuth();
  const [state, setState] = useState<State | null>(null);
  const [name, setName] = useState("");
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const shown = user.profile !== "manager" && !editor;

  const load = useCallback(() => {
    if (shown) auth.passkeys().then(setState).catch((e) => setError(authMessage(e)));
  }, [shown]);
  useEffect(load, [load]);
  const usable = passkeysHere(state?.origin);
  if (!shown || !state || (!usable && state.passkeys.length === 0)) return null;

  const add = async (password: string) => {
    let credential;
    const options = await auth.passkeyOptions(password);
    try {
      credential = await startRegistration({ optionsJSON: options });
    } catch (e) {
      throw new Error(message(e));
    }
    await auth.addPasskey(name, credential);
    setAdding(false);
    setName("");
    load();
  };
  const remove = (id: string) => auth.removePasskey(id).then(load).catch((e) => setError(authMessage(e)));

  return (
    <section className="ph-card" aria-labelledby="ac-keys">
      <h2 id="ac-keys">Clés d'accès</h2>
      <p className="ph-text">
        Se connecter avec l'empreinte, le visage ou le code d'un appareil, ou une clé USB, sans mot de passe ni code. Une clé perdue se retire ici.
      </p>
      {error && <p className="error" role="alert">{error}</p>}
      {state.passkeys.length > 0 && (
        <ul className="sessions">
          {state.passkeys.map((k) => (
            <li key={k.id}>
              <div>
                <div>{k.name}</div>
                <div className="hint">Ajoutée le {when(k.created_at)} · {k.last_used_at ? `dernière connexion ${when(k.last_used_at)}` : "jamais utilisée"}</div>
              </div>
              <button className="btn small" type="button" onClick={() => void remove(k.id)}>Retirer</button>
            </li>
          ))}
        </ul>
      )}
      {!usable && <p className="hint">Elles ne servent qu'à l'adresse {state.origin ?? "publique en HTTPS, qui n'est plus réglée"}.</p>}
      {usable && (adding ? (
        <>
          <div className="auth-form">
            <label>
              Nom de la clé
              <input value={name} onChange={(e) => setName(e.target.value)} maxLength={60} placeholder="Téléphone, PC du bureau…" />
            </label>
          </div>
          <PasswordAgain text="Votre mot de passe, avant d'ajouter une clé." action="Ajouter" onConfirm={add} onCancel={() => setAdding(false)} />
        </>
      ) : (
        <div className="ac-actions"><button className="btn" type="button" onClick={() => setAdding(true)}>Ajouter une clé d'accès</button></div>
      ))}
    </section>
  );
}
