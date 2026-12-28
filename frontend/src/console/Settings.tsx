import { useEffect, useState } from "react";
import { authMessage } from "../auth/api";
import { hosting, type ServerSettings } from "./api";

/** Réglages du serveur qui ne sont pas des secrets : gardés dans la base commune, pris en compte sans redémarrage. */
export function Settings() {
  const [saved, setSaved] = useState<ServerSettings | null>(null);
  const [url, setUrl] = useState("");
  const [scans, setScans] = useState(1);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);

  const show = (s: ServerSettings) => {
    setSaved(s);
    setUrl(s.public_url);
    setScans(s.max_scans);
  };
  useEffect(() => {
    hosting.settings().then(show).catch((e) => setResult({ ok: false, text: authMessage(e) }));
  }, []);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setResult(null);
    try {
      show(await hosting.saveSettings({ public_url: url, max_scans: scans }));
      setResult({ ok: true, text: "Réglages enregistrés." });
    } catch (err) {
      setResult({ ok: false, text: authMessage(err) });
    } finally {
      setBusy(false);
    }
  };
  const same = !!saved && url.trim() === saved.public_url && scans === saved.max_scans;

  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Console · réglages</div>
          <h1>Réglages</h1>
        </div>
      </div>
      {!saved && result && <p className="error" role="alert">{result.text}</p>}
      {saved && (
        <div className="cs-columns">
          <section className="cs-panel cs-form" aria-label="Réglages du serveur">
            <form className="auth-form" onSubmit={submit}>
              <label>
                Adresse publique de Galadriel
                <input type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder={saved.default_public_url || "https://photos.exemple.fr"} autoCapitalize="none" spellCheck={false} />
                <span className="hint">
                  Celle que voient les proches : les liens des e-mails en partent.
                  {saved.default_public_url && ` Vide : ${saved.default_public_url} (GALADRIEL_PUBLIC_URL).`}
                </span>
                {url.trim() !== saved.public_url && saved.public_url && (
                  <span className="hint" role="status">Changer d'adresse rend inutilisables les clés d'accès déjà ajoutées par les comptes : chacun devra en créer de nouvelles.</span>
                )}
                <span className="hint">Les clés d'accès (connexion sans mot de passe) sont liées à cette adresse : elle doit être enregistrée ici, en https.</span>
              </label>
              <label>
                Scans de bibliothèque simultanés
                <input type="number" min={1} max={saved.max_scans_limit} required value={scans} onChange={(e) => setScans(Number(e.target.value))} />
                <span className="hint">Toutes instances confondues ; les autres attendent leur tour. 1 convient à un disque dur.</span>
              </label>
              {result && <p className={result.ok ? "hint" : "error"} role={result.ok ? "status" : "alert"}>{result.text}</p>}
              <div className="cs-foot">
                <button className="btn primary" type="submit" disabled={busy || same}>{busy ? "En cours…" : "Enregistrer"}</button>
              </div>
            </form>
          </section>
        </div>
      )}
    </>
  );
}
