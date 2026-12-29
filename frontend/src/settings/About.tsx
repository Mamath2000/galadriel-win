import { useState } from "react";
import { useAuth } from "../auth/AuthProvider";
import { inHost, useHostUpdate } from "../library/hostWindow";

const REPO = "Mamath2000/galadriel-win";
const GITHUB = `https://github.com/${REPO}`;
const LICENSE = "https://polyformproject.org/licenses/noncommercial/1.0.0/";
const COMPONENTS: { name: string; url: string; what: string }[] = [
  { name: "ExifTool", url: "https://exiftool.org/", what: "date, lieu et tags écrits dans les photos" },
  { name: "LibRaw", url: "https://www.libraw.org/", what: "développement des RAW" },
  { name: "OpenCV", url: "https://opencv.org/", what: "bords des photos, visages et doublons" },
  { name: "Syncthing", url: "https://syncthing.net/", what: "échanges avec le serveur et les téléphones" },
  { name: "GeoNames", url: "https://www.geonames.org/", what: "noms et coordonnées des lieux, licence CC BY 4.0" },
];

function Link({ to, children }: { to: string; children: React.ReactNode }) {
  return <a href={to} target="_blank" rel="noreferrer">{children}</a>;
}

/** Paramètres › À propos : ce qui est installé, d'où il vient, et dans GalWin sa mise à jour (homelab#535). */
export function About() {
  const { version } = useAuth();
  const update = useHostUpdate();
  const galwin = inHost();
  const name = galwin ? "GalWin" : "Galadriel";
  return (
    <div className="st-stack">
      <section className="ph-card ab-card" aria-labelledby="ab-name">
        <div className="ab-id">
          <svg width="56" height="56" viewBox="0 0 24 24" aria-hidden="true">
            <circle cx="12" cy="12" r="9" fill="none" stroke="var(--accent)" strokeWidth="1.6" />
            <circle cx="12" cy="12" r="3" fill="var(--accent)" />
          </svg>
          <div>
            <h2 id="ab-name">{name}</h2>
            <p className="ph-text">{galwin ? "Galadriel sur ce PC : trier, retoucher et classer les photos." : "Recadrage, dates, lieux et classement des photos de famille."}</p>
            <Link to={GITHUB}>{REPO}</Link>
          </div>
          <div className="ab-version"><span>Version installée</span><strong>{update?.state.current ?? version ?? "—"}</strong></div>
        </div>
        {update && <Update update={update} />}
      </section>
      <div className="st-cols ab-cols">
        <section className="ph-card" aria-labelledby="ab-project">
          <h2 id="ab-project">Le projet</h2>
          <dl className="ac-facts">
            <dt>Nouveautés</dt><dd><Link to={`${GITHUB}/releases`}>Versions publiées</Link></dd>
            <dt>Documentation</dt><dd><Link to={`${GITHUB}/blob/main/docs/${galwin ? "galwin" : "index"}.md`}>{galwin ? "Guide de GalWin" : "Guide de Galadriel"}</Link></dd>
            <dt>Licence</dt><dd><Link to={LICENSE}>PolyForm Noncommercial 1.0.0</Link><div className="hint">Libre d'utilisation et de modification, sauf usage commercial.</div></dd>
          </dl>
        </section>
        {galwin && (
          <section className="ph-card" aria-labelledby="ab-photos">
            <h2 id="ab-photos">Vos photos</h2>
            <ul className="ab-list">
              <li>Les originaux ne sont jamais modifiés : ils sont rangés dans l'archive.</li>
              <li>Les visages et les doublons sont cherchés sur ce PC : aucune photo n'est envoyée pour cela.</li>
              <li>Une mise à jour ne touche ni aux photos ni aux réglages.</li>
            </ul>
          </section>
        )}
        <section className="ph-card" aria-labelledby="ab-with">
          <h2 id="ab-with">Construit avec</h2>
          <dl className="ac-facts">
            {COMPONENTS.map((c) => [<dt key={c.name}><Link to={c.url}>{c.name}</Link></dt>, <dd key={`${c.name}-what`}>{c.what}</dd>])}
          </dl>
        </section>
      </div>
    </div>
  );
}

function Update({ update }: { update: NonNullable<ReturnType<typeof useHostUpdate>> }) {
  const [checking, setChecking] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; answer: string } | null>(null);
  const { state, check, install } = update;
  if (!check) return <div className="ab-update"><p className="hint">GalWin lancé depuis le dépôt : il se met à jour avec git.</p></div>;
  if (state.running) {
    return (
      <div className="ab-update" role="status">
        <div className="ab-what">
          <strong>Téléchargement de GalWin {state.latest}… {state.progress ?? 0} %</strong>
          <div className="st-bar"><span style={{ width: `${state.progress ?? 0}%` }} /></div>
          <span className="hint">GalWin va se fermer, puis se rouvrir tout seul.</span>
        </div>
      </div>
    );
  }
  const search = async () => {
    setChecking(true);
    setResult(await check());
    setChecking(false);
  };
  return (
    <div className={state.latest ? "ab-update ab-new" : "ab-update"}>
      <div className="ab-what" role="status">
        {state.latest ? (
          <>
            <strong>GalWin {state.latest} est disponible</strong>
            {state.message ? <span className="error">{state.message}</span> : <span className="hint">GalWin se ferme, se met à jour et se rouvre tout seul.{state.page && <> <Link to={state.page}>Voir les nouveautés</Link></>}</span>}
          </>
        ) : (
          <>
            <strong className={result && !result.ok ? "error" : undefined}>{checking ? "Recherche en cours…" : result?.answer || "Mises à jour"}</strong>
            <span className="hint">Recherche automatique au lancement, puis toutes les 12 heures. Rien ne s'installe sans votre accord.</span>
          </>
        )}
      </div>
      {state.latest
        ? <button className="btn primary" onClick={install}>Installer et rouvrir</button>
        : <button className="btn" disabled={checking} onClick={() => void search()}>Rechercher une mise à jour</button>}
    </div>
  );
}
