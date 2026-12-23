import { useCallback, useEffect, useState } from "react";
import { authMessage } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import { hosting, type MailInfo, type MailOverview } from "./api";
import { when } from "../format";

const KIND: Record<string, string> = {
  invite: "Invitation",
  reset: "Mot de passe oublié",
  share: "Partage reçu",
  password_changed: "Mot de passe changé",
  new_login: "Nouvelle connexion",
  backup_failed: "Alerte de sauvegarde",
  inbox_waiting: "Photos en attente",
  sync_device: "Nouveau téléphone",
  sync_station: "Nouveau PC GalWin",
  test: "E-mail de test",
};
const SECURITY: Record<string, string> = { ssl: "SSL/TLS", starttls: "STARTTLS", none: "Aucun" };

/** E-mails : réglages (lus dans l'environnement du serveur), e-mail de test et derniers envois (maquette 17). */
export function Mails() {
  const [data, setData] = useState<MailOverview | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    (background = false) => hosting.mails(background).then(setData).catch((e) => setError(authMessage(e))),
    [],
  );
  useEffect(() => void load(), [load]);
  // tant qu'un e-mail attend, l'état change tout seul sur le serveur
  const waiting = !!data?.mails.some((m) => m.status === "pending");
  useEffect(() => {
    if (!waiting) return;
    const t = setInterval(() => void load(true), 5000);
    return () => clearInterval(t);
  }, [waiting, load]);

  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Console · réglages</div>
          <h1>E-mails</h1>
        </div>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {data && (
        <div className="cs-columns">
          <Settings data={data} onSent={load} />
          <section className="cs-panel cs-mails" aria-label="Derniers envois">
            <div className="cs-panel-head"><h2>Derniers envois</h2><span>Gardés 90 jours, sans leur contenu.</span></div>
            <div className="cs-scroll">
              <table className="acc-table cs-table cs-mail-table">
                <thead>
                  <tr><th>Date</th><th>E-mail</th><th>Destinataire</th><th>Instance</th><th>État</th></tr>
                </thead>
                <tbody>
                  {data.mails.map((m) => (
                    <tr key={m.id}>
                      <td>{when(m.created_at)}</td>
                      <td>{KIND[m.kind] ?? m.kind}</td>
                      <td>{m.recipient}</td>
                      <td>{m.instance_id ?? <span className="hint">—</span>}</td>
                      <td>
                        <State mail={m} paused={data.paused_until} enabled={data.enabled} />
                        {m.error && <div className="hint">{m.error}</div>}
                      </td>
                    </tr>
                  ))}
                  {data.mails.length === 0 && <tr><td colSpan={5} className="hint">Aucun e-mail pour l'instant.</td></tr>}
                </tbody>
              </table>
            </div>
          </section>
        </div>
      )}
    </>
  );
}

function State({ mail: m, paused, enabled }: { mail: MailInfo; paused: string | null; enabled: boolean }) {
  if (m.status === "sent") return <span className="acc-badge cs-ok">Envoyé</span>;
  if (m.status === "failed") return <span className="acc-badge cs-bad">Échec</span>;
  if (m.status === "cancelled") return <span className="acc-badge">Sans objet</span>;
  if (!enabled) return <span className="acc-badge is-warn">En attente des réglages</span>;
  const next = paused && (!m.next_at || paused > m.next_at) ? paused : m.next_at;
  const retry = (m.attempts > 0 || paused) && next;
  return <span className="acc-badge is-warn">{retry ? `Nouvel essai le ${when(next)}` : "En attente"}</span>;
}

function Settings({ data, onSent }: { data: MailOverview; onSent: () => Promise<void> }) {
  const { user } = useAuth();
  const [saved, setSaved] = useState(user.email ?? "");
  const [email, setEmail] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const s = data.settings;
  const state = !data.enabled
    ? { label: "Non réglé", cls: "is-warn" }
    : data.error
      ? { label: "En panne", cls: "cs-bad" }
      : data.mails.some((m) => m.status === "sent")
        ? { label: "Fonctionne", cls: "cs-ok" }
        : { label: "Réglé, jamais essayé", cls: "is-admin" };

  const run = async (fn: () => Promise<string>) => {
    setBusy(true);
    setResult(null);
    try {
      setResult({ ok: true, text: await fn() });
    } catch (e) {
      setResult({ ok: false, text: authMessage(e) });
    } finally {
      setBusy(false);
    }
  };
  const save = () =>
    run(async () => {
      const me = await hosting.setEmail(email);
      setSaved(me.email ?? "");
      setEmail(me.email ?? "");
      return me.email ? "Adresse enregistrée." : "Adresse effacée : vous ne recevrez plus d'alerte.";
    });
  const test = () =>
    run(async () => {
      try {
        await hosting.testMail();
      } finally {
        await onSent();
      }
      return `E-mail envoyé à ${saved} : vérifiez qu'il arrive, et pas dans les indésirables.`;
    });

  return (
    <section className="cs-panel cs-form" aria-label="Envoi des e-mails">
      <div className="auth-form">
        <div className="cs-title"><h2>Envoi</h2><span className={`acc-badge ${state.cls}`}>{state.label}</span></div>
        <span className="hint">Invitations, mot de passe oublié, partages reçus, alertes de sécurité et de sauvegarde.</span>
        {data.problems.length > 0 && (
          <div className="notice cs-note">
            À compléter sur le serveur, puis relancer la console :
            <ul>{data.problems.map((p) => <li key={p}>{p}</li>)}</ul>
            D'ici là, un mot de passe temporaire s'affiche à la création d'un compte.
          </div>
        )}
        {data.error && <p className="error" role="alert">{data.error}</p>}
        <dl className="cs-settings">
          <dt>Serveur</dt><dd>{s.host ? `${s.host}:${s.port}` : "—"}</dd>
          <dt>Chiffrement</dt><dd>{SECURITY[s.security] ?? s.security}</dd>
          <dt>Identifiant</dt><dd>{s.user || "—"}</dd>
          <dt>Mot de passe</dt><dd>{s.password_set ? "défini" : "—"}</dd>
          <dt>Expéditeur</dt><dd>{s.sender ? `${s.sender_name} <${s.sender}>` : "—"}</dd>
          <dt>Adresse des liens</dt><dd>{s.public_url || "—"}</dd>
        </dl>
        <span className="hint">Ces réglages sont dans l'environnement du serveur, ils ne se modifient pas ici.</span>
        <h3>Mon adresse</h3>
        <label>
          E-mail
          <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Facultatif" autoCapitalize="none" />
          <span className="hint">Reçoit l'e-mail de test et les alertes destinées aux gestionnaires.</span>
        </label>
        {result && <p className={result.ok ? "hint" : "error"} role={result.ok ? "status" : "alert"}>{result.text}</p>}
        <div className="cs-foot">
          <button className="btn" type="button" onClick={save} disabled={busy || email.trim() === saved}>Enregistrer l'adresse</button>
          <button className="btn primary" type="button" onClick={test} disabled={busy || !data.enabled || !saved || email.trim() !== saved}>
            {busy ? "En cours…" : "Envoyer un e-mail de test"}
          </button>
        </div>
      </div>
    </section>
  );
}
