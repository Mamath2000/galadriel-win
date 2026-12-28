import { useCallback, useEffect, useState } from "react";
import { auth, authMessage, type Security as State, type TotpSetup } from "./api";
import { useAuth } from "./AuthProvider";
import { RecoveryCodes, TotpEnroll } from "./TwoFactor";

const when = (iso: string) => new Date(iso + "Z").toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" });
const day = (iso: string) => new Date(iso + "Z").toLocaleDateString("fr-FR");

type Asking = "enable" | "disable" | "codes";
const ASKING: Record<Asking, { text: string; action: string }> = {
  enable: { text: "Votre mot de passe, pour commencer l'activation.", action: "Continuer" },
  disable: { text: "Votre mot de passe suffira de nouveau pour vous connecter. Les codes de secours et les appareils de confiance sont effacés.", action: "Désactiver" },
  codes: { text: "Dix nouveaux codes remplacent les anciens, qui ne vaudront plus rien.", action: "Remplacer les codes" },
};

/** Mon compte › Double authentification et appareils de confiance (homelab#419). Rien dans la console ni dans GalWin.
 * `onChange` : les autres sessions ont pu être fermées. */
export function Security({ onChange }: { onChange: () => void }) {
  const { user, editor } = useAuth();
  const [state, setState] = useState<State | null>(null);
  const [asking, setAsking] = useState<Asking | null>(null);
  const [setup, setSetup] = useState<TotpSetup | null>(null);
  const [codes, setCodes] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const here = user.profile !== "manager" && !editor;

  const load = useCallback(() => {
    if (here) auth.security().then(setState).catch((e) => setError(authMessage(e)));
  }, [here]);
  useEffect(load, [load]);
  if (!here || (state && !state.available)) return null;

  const confirm = async (password: string) => {
    if (asking === "enable") setSetup(await auth.totpSetup(password));
    else if (asking === "codes") setCodes((await auth.recoveryCodes(password)).recovery_codes);
    else await auth.totpDisable(password);
    setAsking(null);
    load();
  };
  const forget = (id: string) => auth.forgetDevice(id).then(load).catch((e) => setError(authMessage(e)));

  return (
    <section className="ph-card" aria-labelledby="ac-2fa">
      <div className="ph-head">
        <h2 id="ac-2fa">Double authentification</h2>
        {state && <span className={`acc-badge ${state.enabled ? "ph-on" : "is-warn"}`}>{state.enabled ? "Activée" : "Désactivée"}</span>}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {codes ? (
        <RecoveryCodes codes={codes} onDone={() => setCodes(null)} />
      ) : setup ? (
        <>
          <TotpEnroll setup={setup} onCode={async (code) => {
            const done = await auth.totpEnable(code);
            setSetup(null);
            setCodes(done.recovery_codes);
            load();
            onChange();
          }} />
          <button className="auth-link" type="button" onClick={() => setSetup(null)}>Annuler</button>
        </>
      ) : asking ? (
        <PasswordAgain {...ASKING[asking]} danger={asking === "disable"} onConfirm={confirm} onCancel={() => setAsking(null)} />
      ) : (
        state && (
          <>
            <p className="ph-text">
              {state.enabled
                ? `Un code de votre téléphone est demandé après le mot de passe. Codes de secours restants : ${state.recovery_codes} sur 10.`
                : "En plus du mot de passe, un code donné par votre téléphone : un mot de passe volé ne suffit plus pour ouvrir votre compte."}
            </p>
            <div className="ac-actions">
              {!state.enabled && <button className="btn primary" type="button" onClick={() => setAsking("enable")}>Activer</button>}
              {state.enabled && <button className="btn" type="button" onClick={() => setAsking("codes")}>Nouveaux codes de secours</button>}
              {state.enabled && !state.required && <button className="btn" type="button" onClick={() => setAsking("disable")}>Désactiver</button>}
            </div>
            {state.enabled && state.required && <p className="hint">Obligatoire dans cette photothèque : elle ne peut pas être désactivée.</p>}
          </>
        )
      )}
      {state?.enabled && (
        <>
          <h3 className="tf-sub">Appareils de confiance</h3>
          {state.devices.length === 0 && <p className="hint">Aucun : le code est demandé à chaque connexion.</p>}
          <ul className="sessions">
            {state.devices.map((d) => (
              <li key={d.id}>
                <div>
                  <div>{d.user_agent?.slice(0, 80) || "Navigateur inconnu"}</div>
                  <div className="hint">{d.ip || "adresse inconnue"} · dernière connexion {when(d.last_used_at)} · jusqu'au {day(d.expires_at)}</div>
                </div>
                <button className="btn small" type="button" onClick={() => void forget(d.id)}>Retirer</button>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

/** Mot de passe redemandé avant une action sensible. */
export function PasswordAgain({ text, action, danger, onConfirm, onCancel }: { text: string; action: string; danger?: boolean; onConfirm: (password: string) => Promise<void>; onCancel: () => void }) {
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onConfirm(password);
    } catch (err) {
      setError(authMessage(err));
      setPassword("");
      setBusy(false);
    }
  };
  return (
    <form className="auth-form" onSubmit={submit}>
      <p className="ph-text">{text}</p>
      <label>
        Votre mot de passe
        <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" autoFocus required />
      </label>
      {error && <p className="error" role="alert">{error}</p>}
      <div className="ac-actions">
        <button className={`btn ${danger ? "danger" : "primary"}`} type="submit" disabled={busy || !password}>{action}</button>
        <button className="btn" type="button" disabled={busy} onClick={onCancel}>Annuler</button>
      </div>
    </form>
  );
}
