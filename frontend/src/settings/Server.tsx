import { useCallback, useEffect, useState, type FormEvent } from "react";
import { hostServer, type ServerLink } from "../library/hostWindow";

const BENEFITS: { title: string; text: string }[] = [
  {
    title: "Regarder les photos partout",
    text: "La famille consulte la photothèque depuis un navigateur ou un téléphone, avec son propre compte, même quand ce PC est éteint.",
  },
  {
    title: "Partager",
    text: "Des dossiers ou des tags, avec des personnes de la famille ou par un lien secret, protégé par un mot de passe et limité dans le temps si besoin.",
  },
  {
    title: "Recevoir les photos des téléphones",
    text: "Les photos prises sur les téléphones de la famille arrivent seules dans l'atelier de ce PC, prêtes à trier.",
  },
  {
    title: "Publier",
    text: "Quand le tri et les retouches sont faits ici, « Publier » envoie la bibliothèque au serveur, après un aperçu des changements.",
  },
  {
    title: "Mettre l'archive à l'abri",
    text: "Si vous le choisissez, une copie des originaux (RAW compris) est gardée sur le serveur.",
  },
];

/** Ce qu'apporte un serveur, à l'installation et tant que le PC n'est pas relié. */
export function ServerBenefits() {
  return (
    <div className="sv-benefits">
      {BENEFITS.map((b) => (
        <section key={b.title} className="ph-card">
          <h2>{b.title}</h2>
          <p className="ph-text">{b.text}</p>
        </section>
      ))}
    </div>
  );
}

/** Paramètres › Serveur (GalWin) : relier ce PC au serveur où la famille regarde les photos. Une fois relié, les
 *  photos des téléphones arrivent dans l'atelier de ce PC et « Publier » envoie la bibliothèque au serveur. Le mot de
 *  passe ne sert que le temps de l'appairage : GalWin ne le garde pas. */
export function Server({ intro = false }: { intro?: boolean } = {}) {
  const server = hostServer();
  const [link, setLink] = useState<ServerLink | null>(null);
  const [editing, setEditing] = useState(false);
  const [url, setUrl] = useState("");
  const [user, setUser] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [otherPc, setOtherPc] = useState(false); // le serveur connaît déjà un autre PC : proposer de le remplacer

  const load = useCallback(() => {
    server
      ?.status()
      .then((l) => {
        setLink(l);
        setUrl((u) => u || l.remote_url);
        setUser((u) => u || l.remote_user);
      })
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  useEffect(() => {
    load();
    const t = window.setInterval(load, 10_000);
    return () => window.clearInterval(t);
  }, [load]);

  if (!server) return <p className="hint">Cette page sert dans GalWin, sur le PC du propriétaire.</p>;
  if (!link) return <p className="hint">Chargement…</p>;

  const pair = async (replace: boolean) => {
    setBusy(true);
    setMessage(null);
    const a = await server.pair(url, user, password, replace);
    setBusy(false);
    setOtherPc(!a.ok && a.code === "station_exists");
    setMessage({ ok: a.ok, text: a.message });
    if (a.ok) {
      setPassword("");
      setEditing(false);
      load();
    }
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    void pair(false);
  };

  const showForm = !link.paired || editing;
  return (
    <div className="st-stack">
      {!link.paired && !intro && <ServerBenefits />}
      <section className="ph-card" aria-labelledby="sv-link">
        <div className="ph-head">
          <h2 id="sv-link">Serveur de la famille</h2>
          <span className={`acc-badge ${link.paired ? "ph-on" : "is-warn"}`}>{link.paired ? "Relié" : "Pas encore relié"}</span>
        </div>
        {link.paired && (
          <dl className="ac-facts">
            <dt>Adresse</dt>
            <dd>{link.remote_url}</dd>
            <dt>Compte</dt>
            <dd>{link.remote_user}</dd>
            <dt>Ce PC</dt>
            <dd>{link.station_name}</dd>
            <dt>Synchro</dt>
            <dd>{link.connected === null ? "—" : link.connected ? "Le serveur est joignable" : "Le serveur n'est pas joignable pour l'instant"}</dd>
          </dl>
        )}
        {!link.paired && (
          <p className="ph-text">
            Donnez l'adresse du serveur Galadriel de la famille et le compte de son propriétaire. Sans serveur, GalWin
            fonctionne seul sur ce PC : tri, retouche et classement restent possibles.
          </p>
        )}
        {showForm ? (
          <form className="auth-form" onSubmit={submit}>
            <label>
              Adresse du serveur
              <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://photos.exemple.org" autoComplete="url" required />
            </label>
            <label>
              Identifiant du propriétaire
              <input value={user} onChange={(e) => setUser(e.target.value)} autoComplete="username" required />
            </label>
            <label>
              Mot de passe
              <input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
              <span className="hint">Il ne sert qu'à relier ce PC : GalWin ne le garde pas.</span>
            </label>
            <div className="ac-actions">
              <button className="btn primary" type="submit" disabled={busy}>
                {busy ? "Connexion au serveur…" : "Relier ce PC"}
              </button>
              {link.paired && (
                <button className="btn" type="button" disabled={busy} onClick={() => setEditing(false)}>
                  Annuler
                </button>
              )}
            </div>
          </form>
        ) : (
          <div className="ac-actions">
            <button className="btn" type="button" onClick={() => setEditing(true)}>
              Relier de nouveau
            </button>
          </div>
        )}
        {message && (
          <p className={message.ok ? "ph-text" : "error"} role="status">
            {message.text}
          </p>
        )}
        {otherPc && (
          <div className="ph-confirm">
            <span className="hint">Ce PC remplace-t-il l'ancien (PC réinstallé ou changé) ? L'ancien ne sera plus relié.</span>
            <button className="btn small danger" type="button" disabled={busy || !password} onClick={() => void pair(true)}>
              Remplacer l'ancien PC
            </button>
          </div>
        )}
      </section>
    </div>
  );
}
