import { useCallback, useEffect, useState } from "react";
import { auth, authMessage, type SecurityPolicy } from "../auth/api";
import { href } from "../router";

/** Paramètres › Sécurité (homelab#419) : double authentification obligatoire, durée des appareils de confiance. */
export function Security() {
  const [policy, setPolicy] = useState<SecurityPolicy | null>(null);
  const [required, setRequired] = useState(false);
  const [days, setDays] = useState(30);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const show = (p: SecurityPolicy) => {
    setPolicy(p);
    setRequired(p.require_2fa);
    setDays(p.trusted_days);
  };
  const load = useCallback(() => auth.policy().then(show), []);
  useEffect(() => {
    load().catch((e) => setResult({ ok: false, text: authMessage(e) }));
  }, [load]);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setResult(null);
    try {
      show(await auth.setPolicy({ require_2fa: required, trusted_days: days }));
      setResult({ ok: true, text: "Réglages enregistrés." });
    } catch (err) {
      setResult({ ok: false, text: authMessage(err) });
      await load().catch(() => undefined); // la liste de ceux qui manquent a pu changer
    } finally {
      setBusy(false);
    }
  };

  if (!policy) return result ? <p className="error" role="alert">{result.text}</p> : <p className="hint">Chargement…</p>;
  const blocked = !policy.require_2fa && policy.missing.length > 0;
  return (
    <div className="st-stack">
      <section className="ph-card" aria-labelledby="se-2fa">
        <div className="ph-head">
          <h2 id="se-2fa">Double authentification</h2>
          <span className={`acc-badge ${policy.require_2fa ? "ph-on" : "is-warn"}`}>{policy.require_2fa ? "Obligatoire" : "Facultative"}</span>
        </div>
        {!policy.available ? (
          <p className="ph-text">Elle n'est pas disponible sur ce serveur : la personne qui le gère doit d'abord y mettre une clé (GALADRIEL_TOTP_KEY).</p>
        ) : (
          <form className="auth-form st-wide" onSubmit={submit}>
            <label className="check">
              <input type="checkbox" checked={required} disabled={busy || blocked} onChange={(e) => setRequired(e.target.checked)} />
              Obligatoire pour tous les comptes de la photothèque
            </label>
            <p className="hint">
              Un nouveau compte l'active à sa première connexion, avant d'entrer. Un propriétaire peut réinitialiser celle d'un compte qui a perdu
              son téléphone, dans <a href={href({ name: "settings", section: "users" })}>Utilisateurs</a>.
            </p>
            {blocked && (
              <div className="notice st-notice">
                Possible quand tous l'auront activée dans Mon compte. Il manque : {policy.missing.map((u) => u.name || u.username).join(", ")}.
              </div>
            )}
            <label>
              Durée des appareils de confiance, en jours
              <input type="number" min={1} max={90} required value={days} onChange={(e) => setDays(Number(e.target.value))} />
              <span className="hint">Pendant ce temps, le code n'y est pas redemandé ; le mot de passe, si. Raccourcir vaut aussi pour les appareils déjà acceptés.</span>
            </label>
            {result && <p className={result.ok ? "hint" : "error"} role={result.ok ? "status" : "alert"}>{result.text}</p>}
            <div>
              <button className="btn primary" type="submit" disabled={busy || (required === policy.require_2fa && days === policy.trusted_days)}>Enregistrer</button>
            </div>
          </form>
        )}
      </section>
    </div>
  );
}
