import { useCallback, useEffect, useState } from "react";
import { authMessage } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import { hosting, type MailAccount, type MailInfo, type MailOverview } from "./api";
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
  two_factor_on: "Double authentification activée",
  two_factor_off: "Double authentification désactivée",
  two_factor_reset: "Double authentification réinitialisée",
  passkey_added: "Clé d'accès ajoutée",
  passkey_removed: "Clé d'accès retirée",
  test: "E-mail de test",
};
const SECURITY: Record<string, string> = { ssl: "SSL/TLS", starttls: "STARTTLS", none: "Aucun" };
const PORT: Record<string, number> = { ssl: 465, starttls: 587, none: 25 };

/** E-mails : compte d'envoi, e-mail de test et derniers envois (maquette 17). */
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
          <Settings data={data} onSent={load} onSaved={setData} />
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

function Settings({ data, onSent, onSaved }: { data: MailOverview; onSent: () => Promise<void>; onSaved: (d: MailOverview) => void }) {
  const state = !data.enabled
    ? { label: "Non réglé", cls: "is-warn" }
    : data.error
      ? { label: "En panne", cls: "cs-bad" }
      : data.mails.some((m) => m.status === "sent")
        ? { label: "Fonctionne", cls: "cs-ok" }
        : { label: "Réglé, jamais essayé", cls: "is-admin" };

  return (
    <section className="cs-panel cs-form" aria-label="Envoi des e-mails">
      <div className="auth-form">
        <div className="cs-title"><h2>Envoi</h2><span className={`acc-badge ${state.cls}`}>{state.label}</span></div>
        <span className="hint">Invitations, mot de passe oublié, partages reçus, alertes de sécurité et de sauvegarde.</span>
        {data.problems.length > 0 && (
          <div className="notice cs-note">
            À compléter (l'adresse publique est dans <a href="#/reglages">Réglages</a>) :
            <ul>{data.problems.map((p) => <li key={p}>{p}</li>)}</ul>
            D'ici là, un mot de passe temporaire s'affiche à la création d'un compte.
          </div>
        )}
        {data.error && <p className="error" role="alert">{data.error}</p>}
      </div>
      <Account data={data} onSaved={onSaved} />
      <MyAddress enabled={data.enabled} onSent={onSent} />
    </section>
  );
}

type Result = { ok: boolean; text: string } | null;

function Outcome({ result }: { result: Result }) {
  return result && <p className={result.ok ? "hint" : "error"} role={result.ok ? "status" : "alert"}>{result.text}</p>;
}

/** Une action à la fois, et ce qu'elle a donné. */
function useAction() {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<Result>(null);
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
  return { busy, result, run };
}

/** Compte d'envoi, gardé sur le serveur hors de portée de Galadriel ; son mot de passe ne revient jamais ici. */
function Account({ data, onSaved }: { data: MailOverview; onSaved: (d: MailOverview) => void }) {
  const from = ({ settings: s }: MailOverview): MailAccount => ({
    host: s.host, port: s.port, security: s.security, user: s.user, password: "", sender: s.sender, sender_name: s.sender_name,
  });
  const [form, setForm] = useState(() => from(data));
  const { busy, result, run } = useAction();
  const set = (change: Partial<MailAccount>) => setForm((f) => ({ ...f, ...change }));
  const same = JSON.stringify(form) === JSON.stringify(from(data));

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    void run(async () => {
      const after = await hosting.saveMailAccount(form);
      onSaved(after);
      setForm(from(after));
      return after.settings.host ? "Compte d'envoi enregistré." : "Compte d'envoi effacé.";
    });
  };

  return (
    <form className="auth-form" onSubmit={submit} autoComplete="off">
      <h3>Compte d'envoi</h3>
      <label>
        Serveur SMTP
        <input value={form.host} onChange={(e) => set({ host: e.target.value })} placeholder="smtp.exemple.fr" autoCapitalize="none" spellCheck={false} />
        {data.settings.host && <span className="hint">Vide : le compte est effacé, mot de passe compris.</span>}
      </label>
      <div className="cs-pair">
        <label>
          Chiffrement
          <select className="select" value={form.security} onChange={(e) => set({ security: e.target.value, port: PORT[e.target.value] })}>
            {Object.entries(SECURITY).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label>
          Port
          <input type="number" min={1} max={65535} value={form.port ?? ""} placeholder={String(PORT[form.security])} onChange={(e) => set({ port: e.target.value ? Number(e.target.value) : null })} />
        </label>
      </div>
      <label>
        Identifiant
        <input value={form.user} onChange={(e) => set({ user: e.target.value })} autoComplete="off" autoCapitalize="none" spellCheck={false} />
      </label>
      <label>
        Mot de passe
        <input type="password" value={form.password} onChange={(e) => set({ password: e.target.value })} autoComplete="new-password" placeholder={data.settings.password_set ? "Enregistré" : ""} />
        {data.settings.password_set && <span className="hint">Vide : inchangé. À ressaisir si le serveur change.</span>}
      </label>
      <label>
        Adresse de l'expéditeur
        <input type="email" value={form.sender} onChange={(e) => set({ sender: e.target.value })} autoCapitalize="none" />
      </label>
      <label>
        Nom affiché
        <input value={form.sender_name} onChange={(e) => set({ sender_name: e.target.value })} placeholder="Galadriel" />
      </label>
      <Outcome result={result} />
      <div className="cs-foot">
        <button className="btn primary" type="submit" disabled={busy || same}>{busy ? "En cours…" : "Enregistrer"}</button>
      </div>
    </form>
  );
}

function MyAddress({ enabled, onSent }: { enabled: boolean; onSent: () => Promise<void> }) {
  const { user } = useAuth();
  const [saved, setSaved] = useState(user.email ?? "");
  const [email, setEmail] = useState(saved);
  const { busy, result, run } = useAction();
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
    <div className="auth-form">
      <h3>Mon adresse</h3>
      <label>
        E-mail
        <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="Facultatif" autoCapitalize="none" />
        <span className="hint">Reçoit l'e-mail de test et les alertes destinées aux gestionnaires.</span>
      </label>
      <Outcome result={result} />
      <div className="cs-foot">
        <button className="btn" type="button" onClick={save} disabled={busy || email.trim() === saved}>Enregistrer l'adresse</button>
        <button className="btn primary" type="button" onClick={test} disabled={busy || !enabled || !saved || email.trim() !== saved}>
          {busy ? "En cours…" : "Envoyer un e-mail de test"}
        </button>
      </div>
    </div>
  );
}
