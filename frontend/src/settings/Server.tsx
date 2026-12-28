import { useCallback, useEffect, useState, type FormEvent } from "react";
import { hostServer, type PairAnswer, type ServerLink, type UnlinkCheck } from "../library/hostWindow";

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
  const [askCode, setAskCode] = useState(false); // le compte a la double authentification (homelab#419)
  const [code, setCode] = useState("");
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

  // écran quitté pendant l'attente du code ou du remplacement : la session du serveur ne reste pas ouverte
  useEffect(() => () => hostServer()?.cancelPair(), []);

  if (!server) return <p className="hint">Cette page sert dans GalWin, sur le PC du propriétaire.</p>;
  if (!link) return <p className="hint">Chargement…</p>;

  const forget = () => {
    setAskCode(false);
    setCode("");
    setOtherPc(false);
    setMessage(null);
    server.cancelPair();
  };
  const pair = async (replace: boolean) => {
    setBusy(true);
    setMessage(null);
    const a = await server.pair(url, user, password, replace, askCode ? code.trim() : "");
    setBusy(false);
    setOtherPc(!a.ok && (a.code === "station_exists" || (replace && a.code === "invalid_password")));
    setAskCode(a.code === "code_required");
    setCode("");
    setMessage(a.message ? { ok: a.ok, text: a.message } : null);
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
            <dd>{link.problem || (link.connected === null ? "—" : link.connected ? "Le serveur est joignable" : "Le serveur n'est pas joignable pour l'instant")}</dd>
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
              <input value={url} readOnly={askCode} onChange={(e) => setUrl(e.target.value)} placeholder="https://photos.exemple.org" autoComplete="url" required />
            </label>
            <label>
              Identifiant du propriétaire
              <input value={user} readOnly={askCode} onChange={(e) => setUser(e.target.value)} autoComplete="username" required />
            </label>
            <label>
              Mot de passe
              <input type="password" value={password} readOnly={askCode} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" required />
              <span className="hint">Il ne sert qu'à relier ce PC : GalWin ne le garde pas.</span>
            </label>
            {askCode && (
              <label>
                Code
                <input className="tf-code" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" autoCapitalize="characters" maxLength={20} autoFocus required />
                <span className="hint">Ce compte a la double authentification : le code de votre application, ou un code de secours.</span>
              </label>
            )}
            <div className="ac-actions">
              <button className="btn primary" type="submit" disabled={busy || (askCode && code.trim().length < 6)}>
                {busy ? "Connexion au serveur…" : "Relier ce PC"}
              </button>
              {askCode && !link.paired && (
                <button className="btn" type="button" disabled={busy} onClick={forget}>
                  Annuler
                </button>
              )}
              {link.paired && (
                <button className="btn" type="button" disabled={busy} onClick={() => { forget(); setEditing(false); }}>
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
        {link.paired && !editing && server.unlinkCheck && (
          <Unlink
            check={server.unlinkCheck}
            unlink={server.unlink}
            onDone={(text) => {
              setMessage({ ok: true, text });
              load();
            }}
          />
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

/** « Délier ce PC » (homelab#518) : vérifie d'abord que tout est synchronisé, dit ce qui manque ou ce qu'il faut savoir,
 *  puis demande confirmation. Le serveur ne répond pas : possible quand même, après l'avertissement. */
function Unlink({ check, unlink, onDone }: { check: () => Promise<UnlinkCheck>; unlink: (force: boolean) => Promise<PairAnswer>; onDone: (text: string) => void }) {
  const [state, setState] = useState<UnlinkCheck | null>(null);
  const [busy, setBusy] = useState<"" | "check" | "unlink">("");
  const [error, setError] = useState<string | null>(null);

  const ask = async () => {
    setBusy("check");
    setError(null);
    try {
      setState(await check());
    } catch (e) {
      setError(String(e));
    }
    setBusy("");
  };
  const confirm = async (force: boolean) => {
    setBusy("unlink");
    setError(null);
    const a = await unlink(force);
    setBusy("");
    if (a.ok) {
      onDone(a.message);
      return;
    }
    if (a.code === "unverified") {
      setState({ state: "unverified", reason: a.message, missing: [], notes: state?.notes ?? [] });
      return;
    }
    setError(a.message);
    setState(null); // l'état a changé depuis la vérification : la refaire
  };

  const blocked = state?.state === "busy" || state?.state === "pending";
  const lost = state?.state === "unverified";
  return (
    <div className="sv-unlink">
      {!state && (
        <div className="ac-actions">
          <button className="btn danger" type="button" disabled={busy !== ""} onClick={() => void ask()}>
            {busy === "check" ? "Vérification de la synchronisation…" : "Délier ce PC"}
          </button>
        </div>
      )}
      {error && <p className="error" role="alert">{error}</p>}
      {state && (
        <div className="sv-unlink-ask" role="group" aria-label="Délier ce PC">
          {blocked && (
            <>
              <p className="ph-text">
                <strong>Ce PC ne peut pas être délié maintenant.</strong>
              </p>
              <List items={state.missing} />
            </>
          )}
          {!blocked && (
            <p className="ph-text">
              <strong>Délier ce PC du serveur ?</strong> Aucune photo n'est supprimée, ni ici ni sur le serveur, et les
              partages du serveur restent ouverts. GalWin continue seul sur ce PC ; vous pourrez le relier plus tard.
            </p>
          )}
          {lost && (
            <>
              <p className="error">
                {state.reason} La synchronisation ne peut pas être vérifiée, et ce PC peut rester déclaré sur le serveur.
              </p>
              {state.missing.length > 0 && (
                <>
                  <p className="ph-text">Pas encore sur le serveur, d'après ce PC :</p>
                  <List items={state.missing} />
                </>
              )}
            </>
          )}
          {state.notes.length > 0 && <List items={state.notes} />}
          <div className="ac-actions">
            {blocked ? (
              <button className="btn" type="button" disabled={busy !== ""} onClick={() => void ask()}>
                {busy === "check" ? "Vérification…" : "Vérifier de nouveau"}
              </button>
            ) : (
              <button className="btn danger" type="button" disabled={busy !== ""} onClick={() => void confirm(lost)}>
                {busy === "unlink" ? "En cours…" : lost ? "Délier quand même" : "Délier"}
              </button>
            )}
            <button className="btn" type="button" disabled={busy !== ""} onClick={() => setState(null)}>
              {blocked ? "Fermer" : "Annuler"}
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

function List({ items }: { items: string[] }) {
  return (
    <ul className="sv-list">
      {items.map((i) => (
        <li key={i}>{i.charAt(0).toUpperCase() + i.slice(1)}</li>
      ))}
    </ul>
  );
}
