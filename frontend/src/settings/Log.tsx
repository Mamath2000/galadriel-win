import { useEffect, useState } from "react";
import { call } from "../library/api";

type Source = "account" | "share" | "mail" | "sync" | "file" | "console";
interface Entry { source: Source; at: string; by: string | null; summary: string; error: string | null; level: "info" | "warn" | "error" }
const SOURCES: [Source, string][] = [
  ["account", "Comptes"],
  ["share", "Partages"],
  ["mail", "E-mails"],
  ["sync", "Synchro mobile"],
  ["file", "Fichiers"],
  ["console", "Serveur"],
];
const LABEL = Object.fromEntries(SOURCES) as Record<Source, string>;
const when = (iso: string) => new Date(iso).toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "medium" });

/** Paramètres › Journal : notifications envoyées, actions et erreurs, du plus récent au plus ancien. */
export function Log() {
  const [source, setSource] = useState<Source | "">("");
  const [errors, setErrors] = useState(false);
  const [rows, setRows] = useState<Entry[] | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  useEffect(() => {
    let live = true;
    const load = () => {
      const q = new URLSearchParams({ ...(source && { source }), ...(errors && { errors: "true" }) });
      call<Entry[]>(`/api/settings/log?${q}`)
        .then((r) => { if (live) { setRows(r); setFailed(null); } })
        .catch((e) => live && setFailed((e as Error).message));
    };
    setRows(null);
    load();
    const t = window.setInterval(load, 15_000);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, [source, errors]);

  return (
    <div className="st-stack">
      <div className="st-filters">
        <div className="seg" role="radiogroup" aria-label="Type d'événement">
          {([["", "Tout"], ...SOURCES] as [Source | "", string][]).map(([k, label]) => (
            <label key={k} className={source === k ? "on" : undefined}>
              <input type="radio" name="source" checked={source === k} onChange={() => setSource(k)} />
              {label}
            </label>
          ))}
        </div>
        <label className="check"><input type="checkbox" checked={errors} onChange={(e) => setErrors(e.target.checked)} /> Erreurs seulement</label>
      </div>
      {failed && <p className="error" role="alert">{failed}</p>}
      <section className="acc-list" aria-label="Événements">
        <table className="acc-table st-log">
          <thead><tr><th>Date</th><th>Type</th><th>Événement</th><th>Par</th></tr></thead>
          <tbody>
            {rows?.map((r, i) => (
              <tr key={`${r.at}-${i}`}>
                <td className="st-at">{when(r.at)}</td>
                <td><span className={`acc-badge ${r.level === "error" ? "st-err" : r.level === "warn" ? "is-warn" : ""}`}>{LABEL[r.source]}</span></td>
                <td>{r.summary}{r.error && <div className="error">{r.error}</div>}</td>
                <td>{r.by ?? <span className="hint">—</span>}</td>
              </tr>
            ))}
            {rows?.length === 0 && <tr><td colSpan={4} className="hint">{errors ? "Aucune erreur." : "Rien à montrer."}</td></tr>}
            {!rows && !failed && <tr><td colSpan={4} className="hint">Chargement…</td></tr>}
          </tbody>
        </table>
      </section>
      <p className="hint">Les 200 derniers événements. Les opérations réussies sur les fichiers sont dans l'Historique, où elles s'annulent.</p>
    </div>
  );
}
