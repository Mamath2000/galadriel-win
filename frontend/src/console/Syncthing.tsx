import { useCallback, useEffect, useState } from "react";
import { authMessage } from "../auth/api";
import { when } from "../format";
import { hosting, type SyncOverview } from "./api";

const COMPOSE_URL = "http://galadriel-syncthing:8384"; // service du compose d'exemple

/** Synchro des téléphones (homelab#471) : la console relie Galadriel à Syncthing et applique ce que les instances
 *  demandent ; elle n'active rien elle-même. */
export function Syncthing() {
  const [data, setData] = useState<SyncOverview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => hosting.syncthing().then(setData).catch((e) => setError(authMessage(e))), []);
  useEffect(() => void load(), [load]);

  const test = async () => {
    setBusy(true);
    setError(null);
    try {
      await hosting.testSyncthing();
    } catch (e) {
      setError(authMessage(e));
    } finally {
      setBusy(false);
      void load();
    }
  };

  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Console · réglages</div>
          <h1>Syncthing</h1>
        </div>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {data && (
        <div className="cs-columns">
          <section className="cs-panel cs-form" aria-label="Connexion">
            <Connection data={data} onSaved={setData} />
            <dl className="cs-settings">
              <dt>ID du serveur</dt><dd>{data.server_device_id ? <code>{data.server_device_id}</code> : <span className="hint">inconnu</span>}</dd>
              <dt>Version</dt><dd>{data.version ?? "—"}</dd>
              <dt>Dernier contact</dt><dd>{data.checked_at ? when(data.checked_at) : "—"}</dd>
            </dl>
            {data.error && <p className="error">{data.error}</p>}
            {data.paused_until && <p className="hint">Nouvel essai le {when(data.paused_until)}.</p>}
            <button className="btn" disabled={busy || !data.configured} onClick={() => void test()}>Tester et appliquer</button>
          </section>
          <section className="cs-panel cs-mails" aria-label="Instances">
            <div className="cs-panel-head"><h2>Instances</h2><span>Activée par son propriétaire, depuis l'instance.</span></div>
            <table className="acc-table cs-table">
              <thead><tr><th>Instance</th><th>Synchro</th><th>Téléphones</th><th>Dossiers</th><th>Appliqué</th></tr></thead>
              <tbody>
                {data.instances.map((i) => (
                  <tr key={i.id}>
                    <td>{i.id}</td>
                    <td>{i.enabled ? "activée" : "coupée"}</td>
                    <td>{i.devices}</td>
                    <td>{i.folders}</td>
                    <td>
                      {i.pending > 0 ? "en attente" : i.applied_at ? when(i.applied_at) : "—"}
                      {i.error && <div className="hint">{i.error}</div>}
                    </td>
                  </tr>
                ))}
                {data.instances.length === 0 && <tr><td colSpan={5} className="hint">Aucune instance n'a encore activé la synchro.</td></tr>}
              </tbody>
            </table>
          </section>
        </div>
      )}
    </>
  );
}

/** Adresse et clé de l'API ; la clé, gardée hors de portée de Galadriel, ne revient jamais ici. */
function Connection({ data, onSaved }: { data: SyncOverview; onSaved: (d: SyncOverview) => void }) {
  const saved = data.settings;
  const [url, setUrl] = useState(saved.url || COMPOSE_URL);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setResult(null);
    try {
      const after = await hosting.saveSyncthing({ url, api_key: key });
      onSaved(after);
      setUrl(after.settings.url);
      setKey("");
      setResult({ ok: true, text: after.configured ? "Connexion enregistrée." : "Connexion effacée." });
    } catch (err) {
      setResult({ ok: false, text: authMessage(err) });
    } finally {
      setBusy(false);
    }
  };

  return (
    <form className="auth-form" onSubmit={submit} autoComplete="off">
      <h2>Connexion</h2>
      <label>
        Adresse de l'API
        <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder={COMPOSE_URL} autoCapitalize="none" spellCheck={false} />
        {saved.url && <span className="hint">Vide : la connexion est effacée, clé comprise.</span>}
      </label>
      <label>
        Clé de l'API
        <input type="password" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="new-password" placeholder={saved.api_key ? "Enregistrée" : ""} />
        <span className="hint">
          {saved.api_key ? "Vide : inchangée. À ressaisir si l'adresse change." : "À copier dans l'interface de Syncthing (port 8384) : Actions › Configuration › Général."}
        </span>
      </label>
      {result && <p className={result.ok ? "hint" : "error"} role={result.ok ? "status" : "alert"}>{result.text}</p>}
      <div className="cs-foot">
        <button className="btn primary" type="submit" disabled={busy || (!key && (saved.url ? url.trim() === saved.url : true))}>{busy ? "En cours…" : "Enregistrer"}</button>
      </div>
    </form>
  );
}
