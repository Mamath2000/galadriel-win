import { useCallback, useEffect, useRef, useState } from "react";
import { libraryWritten } from "../auth/http";
import { fmt, photos } from "../library/api";
import { href, type PeopleView } from "../router";
import { DRAG, people, type Action, type Face, type Group, type Job, type Overview, type Person } from "./api";
import { useFacePhoto } from "./FacePhoto";
import { FaceStrip } from "./FaceStrip";
import { Faces, GroupCard, nFaces, plural } from "./GroupCard";
import { PersonPicker } from "./PersonPicker";
import { SidePanel } from "../SidePanel";
import "./people.css";

/** Ce que montre la partie droite de l'écran. */
type Shown = { view: PeopleView; person?: Person; groups: Group[]; faces: Face[] };

async function load(view: PeopleView): Promise<Shown> {
  if (view === "excluded") return { view, groups: [], faces: await people.excluded() };
  if (typeof view === "string") {
    const groups = await people.groups(view === "lone");
    return { view, groups, faces: view === "lone" ? groups.map((g) => g.faces[0]) : [] };
  }
  const person = await people.person(view);
  return { view, person, groups: person.groups, faces: [] };
}

/** « Personnes » (GalWin) : les groupes de visages derrière chaque personne, et ce qui attend un nom. Les visages sont
 * cherchés à la demande (menu d'un dossier) ; un nom n'est écrit dans les photos qu'une fois confirmé ici. */
export function People({ view }: { view?: PeopleView }) {
  const [info, setInfo] = useState<Overview | null>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const wanted = useRef<PeopleView | undefined>(view);

  // Sans choix dans l'adresse : ce qui attend un nom d'abord, sinon la première personne.
  const current: PeopleView | undefined =
    view ?? (info ? (info.loose || !info.people.length ? "loose" : info.people[0].id) : undefined);
  wanted.current = current;

  const refresh = useCallback(async () => {
    const at = wanted.current;
    try {
      setInfo(await people.overview());
      if (at === undefined) return;
      const next = await load(at);
      if (wanted.current === at) setShown(next);
    } catch (e) {
      if (typeof at === "number") location.replace(href({ name: "people" })); // plus aucun groupe : elle n'est plus listée
      else setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [current, refresh]);

  // Suivi de l'analyse et de l'écriture des noms ; à la fin de l'analyse, les groupes sont relus.
  const active = !!info && (info.job.running || info.names.writing);
  useEffect(() => {
    if (!active) return;
    let live = true;
    let timer = 0;
    const tick = async () => {
      const next = await people.poll().catch(() => null);
      if (!live) return;
      if (next) {
        setInfo((before) => {
          if (before?.job.running && !next.job.running) void refresh();
          if (before?.names.writing && !next.names.writing) libraryWritten(); // les noms sont dans les photos
          return next;
        });
      }
      timer = window.setTimeout(tick, 1000);
    };
    timer = window.setTimeout(tick, 600);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [active, refresh]);

  const run = async (what: () => Promise<{ summary: string; person?: number }>) => {
    setBusy(true);
    setError(null);
    try {
      const done = await what();
      setMessage(`${done.summary}.`);
      if (done.person !== undefined && done.person !== wanted.current) location.replace(href({ name: "people", view: done.person }));
      await refresh();
      return true;
    } catch (e) {
      setError((e as Error).message);
      return false;
    } finally {
      setBusy(false);
    }
  };
  const act = (a: Action) => run(() => people.act(a));

  const ready = shown && shown.view === current ? shown : null;
  return (
    <div className="body">
      <SidePanel id="people" title="Personnes" label="Personnes" hint="Masquer les personnes" width={280} onClick={() => setMessage(null)}>
        <nav className="side-list" aria-label="Visages à traiter">
          <a className="ppl-todo" href={href({ name: "people", view: "loose" })} aria-current={current === "loose" ? "page" : undefined}>
            À rattacher <span className="n">{info ? fmt(info.loose) : "…"}</span>
          </a>
          <a className="ppl-todo" href={href({ name: "people", view: "lone" })} aria-current={current === "lone" ? "page" : undefined}>
            Visages sans nom <span className="n">{info ? fmt(info.lone) : "…"}</span>
          </a>
        </nav>
        <nav className="side-list" aria-label="Personnes nommées">
          <h2>Personnes nommées</h2>
          {info?.people.map((p) => (
            <a
              key={p.id}
              className="ppl-person"
              href={href({ name: "people", view: p.id })}
              aria-current={current === p.id ? "page" : undefined}
              onDragOver={(e) => e.dataTransfer.types.includes(DRAG) && e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                const group = Number(e.dataTransfer.getData(DRAG));
                if (group) void act({ kind: "attach", groups: [group], person: p.id });
              }}
            >
              <img src={people.image(p.face)} alt="" width={44} height={44} loading="lazy" />
              <span className="ppl-who">
                <strong>{p.name}</strong>
                <span>
                  {plural(p.groups, "groupe")}, {nFaces(p.faces)}
                </span>
              </span>
              {p.to_confirm > 0 && <span className="ppl-check">{p.to_confirm} à vérifier</span>}
            </a>
          ))}
          {info && !info.people.length && <p className="side-note">Les personnes que vous nommez apparaissent ici.</p>}
        </nav>
        <a className="side-item" href={href({ name: "people", view: "excluded" })} aria-current={current === "excluded" ? "page" : undefined}>
          Visages exclus <span className="n">{info ? fmt(info.excluded) : "…"}</span>
        </a>
      </SidePanel>

      <main className="page ppl-page">
        {info && <Progress info={info} onStop={() => void people.stop()} />}
        {error && <p className="error">{error}</p>}
        {info && !info.analyzed && !info.job.running ? (
          <Start />
        ) : info && ready ? (
          <Content key={String(current)} shown={ready} info={info} busy={busy} act={act} />
        ) : null}
        {/* Hors du flux : ces messages vont et viennent sans décaler les groupes. */}
        <div className="ppl-float">
          {info?.names.writing && info.names.pending > 0 && (
            <p className="ppl-note" role="status">
              Noms en cours d'écriture dans {photos(info.names.pending).toLowerCase()}…
            </p>
          )}
          {message && (
            <div className="toast" role="status">
              {message}
              {info?.undo && (
                <button className="undo" disabled={busy} onClick={() => run(people.undo)}>
                  Annuler
                </button>
              )}
              <button aria-label="Fermer" onClick={() => setMessage(null)}>
                ×
              </button>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}

function Start() {
  return (
    <>
      <div className="page-head">
        <h1>Personnes</h1>
      </div>
      <div className="notice">
        Galadriel peut retrouver les personnes sur vos photos. Ouvrez un <a href={href({ name: "folders" })}>dossier</a>, puis
        son menu, et choisissez « Identifier les personnes ». Tout se passe sur ce PC : aucune photo n'est envoyée, et aucune
        n'est modifiée tant que vous n'avez pas confirmé un nom.
      </div>
    </>
  );
}

const PHASE: Partial<Record<Job["phase"], string>> = {
  models: "Préparation de la reconnaissance",
  analyze: "Recherche des visages",
  group: "Regroupement des visages",
};

function Progress({ info, onStop }: { info: Overview; onStop: () => void }) {
  const { job, names } = info;
  const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
  return (
    <>
      {job.running && (
        <section className="ppl-job" aria-label="Identification en cours">
          <div className="ppl-job-text">
            <span>
              {PHASE[job.phase]} : « {job.label} »
            </span>
            <span>
              {fmt(job.done)} / {photos(job.total).toLowerCase()}, {nFaces(job.faces)}
            </span>
          </div>
          <progress aria-label="Avancement" max={100} value={pct} />
          <button className="btn small" onClick={onStop}>
            Arrêter
          </button>
        </section>
      )}
      {job.running && job.phase !== "models" && <FaceStrip recent={job.recent} />}
      {!job.running && job.error && <p className="error">Identification interrompue : {job.error}</p>}
      {!job.running && job.phase === "done" && (
        <p className="ppl-note" role="status">
          « {job.label} » : {nFaces(job.faces)} dans {photos(job.done - job.skipped - job.off - job.failed).toLowerCase()}
          {job.skipped > 0 && `, ${photos(job.skipped).toLowerCase()} déjà analysée${job.skipped > 1 ? "s" : ""}`}
          {job.off > 0 && `, ${photos(job.off).toLowerCase()} laissée${job.off > 1 ? "s" : ""} de côté : détection coupée`}
          {job.stopped && ", arrêtée avant la fin"}
          {job.failed > 0 && `. ${photos(job.failed)} illisible${job.failed > 1 ? "s" : ""} : ${job.failed_examples.join(" ; ")}`}.
        </p>
      )}
      {!names.writing && (names.error || names.failed > 0) && (
        <p className="error">
          {names.error ? `Noms non écrits dans les photos : ${names.error}` : `${photos(names.failed)} : nom non écrit (fichier en lecture seule ou absent ?)`}
        </p>
      )}
      {info.backup_error && <p className="error">Copie des personnes pour le serveur impossible : {info.backup_error}</p>}
    </>
  );
}

type Act = (a: Action) => Promise<boolean>;

function Content({ shown, info, busy, act }: { shown: Shown; info: Overview; busy: boolean; act: Act }) {
  const { view, person, groups, faces } = shown;
  if (view === "lone" || view === "excluded") return <Loose key={view} excluded={view === "excluded"} groups={groups} faces={faces} info={info} busy={busy} act={act} />;
  const waiting = person ? groups.filter((g) => g.state !== "confirmed") : [];
  const total = groups.reduce((n, g) => n + g.faces.length, 0);
  return (
    <>
      <div className="page-head">
        <div>
          {person ? <Name key={person.id} person={person} busy={busy} act={act} /> : <h1>À rattacher</h1>}
          <div className="sub">
            {person
              ? `${plural(groups.length, "groupe")} de détection, ${nFaces(total)}. Un groupe réunit des visages jugés semblables.`
              : "Des visages qui se ressemblent, mais pas encore de nom."}
          </div>
        </div>
        {person && waiting.length > 1 && (
          <button className="btn primary" disabled={busy} onClick={() => act({ kind: "attach", groups: waiting.map((g) => g.id), person: person.id })}>
            Confirmer les {waiting.length} groupes proposés
          </button>
        )}
      </div>
      {groups.map((g) => (
        <GroupCard key={g.id} group={g} person={person} people={info.people} busy={busy} act={act} />
      ))}
      {!groups.length && !info.job.running && <div className="notice">Tous les groupes ont une personne.</div>}
    </>
  );
}

function Name({ person, busy, act }: { person: Person; busy: boolean; act: Act }) {
  const [editing, setEditing] = useState(false);
  if (!editing) {
    return (
      <h1>
        {person.name}{" "}
        <button className="btn small ppl-rename" onClick={() => setEditing(true)}>
          Renommer
        </button>
      </h1>
    );
  }
  return (
    <form
      className="ppl-name"
      onSubmit={async (e) => {
        e.preventDefault();
        const name = String(new FormData(e.currentTarget).get("name")).trim();
        if (!name || name === person.name || (await act({ kind: "rename", person: person.id, name }))) setEditing(false);
      }}
      onKeyDown={(e) => e.key === "Escape" && setEditing(false)}
    >
      <input className="tp-input" name="name" aria-label="Nom de la personne" defaultValue={person.name} maxLength={100} autoFocus />
      <button className="btn primary" disabled={busy}>
        Enregistrer
      </button>
      <button type="button" className="btn" onClick={() => setEditing(false)}>
        Ne pas renommer
      </button>
    </form>
  );
}

/** Visages isolés, à nommer ou exclure par lot ; ou visages exclus, à reprendre. */
function Loose(p: { excluded: boolean; groups: Group[]; faces: Face[]; info: Overview; busy: boolean; act: Act }) {
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [naming, setNaming] = useState(false);
  const photo = useFacePhoto();
  const chosen = p.faces.filter((f) => picked.has(f.id)).map((f) => f.id);
  const all = chosen.length > 0 && chosen.length === p.faces.length;
  const guesses = new Map(p.groups.map((g) => [g.faces[0].id, g.guess]));
  const done = async (a: Action) => {
    if (await p.act(a)) {
      setPicked(new Set());
      setNaming(false);
    }
  };
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{p.excluded ? "Visages exclus" : "Visages sans nom"}</h1>
          <div className="sub">
            {p.excluded
              ? "Ces visages ne sont plus proposés. Vous pouvez en reprendre un si besoin."
              : "Des visages isolés. Si l'un ressemble à quelqu'un, son nom est proposé sous le visage : un clic le confirme."}
          </div>
        </div>
      </div>
      {p.faces.length === 0 ? (
        <div className="notice">{p.excluded ? "Aucun visage exclu." : "Tous les visages isolés ont été traités."}</div>
      ) : (
        <section className="ppl-loose">
          <div className="ppl-bar">
            <span className="ppl-bar-text">
              {chosen.length ? `${nFaces(chosen.length)} choisi${chosen.length > 1 ? "s" : ""}` : "Cliquez un visage, ou Ctrl + clic pour en traiter plusieurs ensemble."}
            </span>
            <button className="btn" onClick={() => setPicked(all ? new Set() : new Set(p.faces.map((f) => f.id)))}>
              {all ? "Ne rien choisir" : "Tout choisir"}
            </button>
            {p.excluded ? (
              <button className="btn" disabled={p.busy || !chosen.length} onClick={() => done({ kind: "restore", faces: chosen })}>
                Reprendre
              </button>
            ) : (
              <>
                <button className="btn primary" disabled={p.busy || !chosen.length} aria-expanded={naming} onClick={() => setNaming(!naming)}>
                  Donner un nom…
                </button>
                <button className="btn" disabled={p.busy || !chosen.length} onClick={() => done({ kind: "exclude", faces: chosen })}>
                  Exclure définitivement
                </button>
              </>
            )}
          </div>
          {naming && chosen.length > 0 && (
            <PersonPicker
              ask={chosen.length > 1 ? "Ces visages sont :" : "Ce visage est :"}
              people={p.info.people}
              busy={p.busy}
              onPick={(who) => done({ kind: "attach", faces: chosen, ...who })}
            />
          )}
          <Faces
            faces={p.faces}
            picked={picked}
            onPick={setPicked}
            big
            actions={(f) => {
              const guess = guesses.get(f.id);
              return (
                <>
                  {guess && (
                    <button className="btn small primary" disabled={p.busy} title={`C'est ${guess.name}`} onClick={() => p.act({ kind: "attach", faces: [f.id], person: guess.id })}>
                      <span>C'est {guess.name}</span>
                    </button>
                  )}
                  {(f.uid || f.atelier) && (
                    <button className="btn small" onClick={() => photo.open(f)}>
                      Voir la photo
                    </button>
                  )}
                </>
              );
            }}
          />
        </section>
      )}
      {photo.dialog}
    </>
  );
}
