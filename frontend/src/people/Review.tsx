import { useState } from "react";
import { fmt } from "../library/api";
import { href, type PeopleView } from "../router";
import { people, type Act, type Group, type Overview } from "./api";
import { useFacePhoto } from "./FacePhoto";
import { GroupCard, nFaces, plural } from "./GroupCard";
import { LooseFaces } from "./Loose";
import { PersonPicker } from "./PersonPicker";

const SHOWN = 12; // visages d'une tuile : assez pour reconnaître quelqu'un, le détail montre les autres

/** « À vérifier » : tous les groupes qui attendent une réponse sur un seul écran, ceux d'un dossier ou de toute la
 * bibliothèque. Chacun se traite sur place et disparaît. */
export function Review(p: { groups: Group[]; info: Overview; folder?: number; origin: string | null; busy: boolean; act: Act; to: (v: PeopleView) => string }) {
  const { groups, info, busy, act } = p;
  const { job } = info;
  // Les groupes proposés pour une même personne se confirment ensemble.
  const named = new Map<number, Group[]>();
  for (const g of groups) if (g.person) named.set(g.person.id, [...(named.get(g.person.id) ?? []), g]);
  const unnamed = groups.filter((g) => !g.person && g.faces.length > 1);
  const lone = groups.filter((g) => !g.person && g.faces.length === 1);
  const several = groups.length - lone.length;
  const where = p.folder === undefined ? "dans toute la bibliothèque" : p.origin ? `dans « ${p.origin} »` : "dans ce dossier";
  const tile = { people: info.people, busy, act };

  return (
    <>
      <div className="page-head">
        <div>
          <h1>À vérifier</h1>
          {groups.length > 0 && (
            <div className="sub">
              {[several ? plural(several, "groupe") : "", lone.length ? `${fmt(lone.length)} visage${lone.length > 1 ? "s isolés" : " isolé"}` : ""].filter(Boolean).join(" et ")} {where}.
              {p.folder !== undefined && " Un groupe peut contenir des visages d'autres dossiers : la réponse vaut pour tout le groupe."}
            </div>
          )}
        </div>
      </div>

      {named.size > 0 && (
        <section className="ppl-review" aria-label="À confirmer">
          <h2>
            À confirmer <span className="n">{fmt(named.size)}</span>
          </h2>
          <div className="ppl-tiles">
            {[...named].map(([id, mine]) => (
              <Tile key={id} groups={mine} link={p.to(id)} {...tile} />
            ))}
          </div>
        </section>
      )}
      {unnamed.length > 0 && (
        <section className="ppl-review" aria-label="Sans nom">
          <h2>
            Sans nom <span className="n">{fmt(unnamed.length)}</span>
          </h2>
          <div className="ppl-tiles">
            {unnamed.map((g) => (
              <Tile key={g.id} groups={[g]} {...tile} />
            ))}
          </div>
        </section>
      )}
      {lone.length > 0 && (
        <section className="ppl-review" aria-label="Visages isolés">
          <h2>
            Visages isolés <span className="n">{fmt(lone.length)}</span>
          </h2>
          <LooseFaces excluded={false} groups={lone} faces={lone.map((g) => g.faces[0])} info={info} busy={busy} act={act} />
        </section>
      )}

      {!groups.length && (
        <div className="notice">
          {job.running
            ? "Les visages à vérifier s'affichent ici à la fin de la recherche."
            : job.error || job.stopped
              ? `Rien à vérifier pour l'instant ${where}.`
              : `Tout est vérifié ${where}.`}
          {p.folder !== undefined && !job.running && (
            <>
              {" "}
              <a href={href({ name: "folder", id: p.folder })}>Revenir au dossier</a>
            </>
          )}
        </div>
      )}
    </>
  );
}

/** Les groupes proposés pour une personne, ou un groupe sans nom : quelques visages, la réponse la plus probable, et le
 * détail (séparer, retirer, choisir des visages) à la demande. */
function Tile(p: { groups: Group[]; link?: string; people: Overview["people"]; busy: boolean; act: Act }) {
  const { groups, busy, act } = p;
  const [open, setOpen] = useState(false);
  const [choosing, setChoosing] = useState(false);
  const photo = useFacePhoto();
  const { person, guess } = groups[0];
  const who = person ?? guess;
  const ids = groups.map((g) => g.id);
  const total = groups.reduce((n, g) => n + g.faces.length, 0);
  // Des visages de chaque groupe : un groupe qui n'est pas la bonne personne se voit sans ouvrir le détail.
  const each = Math.max(2, Math.ceil(SHOWN / groups.length));
  const faces = groups.flatMap((g) => g.faces.slice(0, each));
  const title = person ? person.name : `Groupe ${ids[0]}`;

  return (
    <section className={`ppl-group ${who ? "ask" : ""} ${open || choosing ? "open" : ""}`} aria-label={title}>
      <div className="ppl-group-head">
        <div>
          <h2>{p.link ? <a href={p.link}>{title}</a> : title}</h2>
          <div className="ppl-meta">{groups.length > 1 ? `${plural(groups.length, "groupe")}, ${nFaces(total)}` : nFaces(total)}</div>
          {!person && <div className={`ppl-status ${guess ? "ask" : ""}`}>{guess ? `Ressemble à ${guess.name}` : "Personne inconnue"}</div>}
        </div>
        <div className="ppl-actions">
          {/* détail d'un seul groupe : le bouton y est déjà */}
          {who && (!open || groups.length > 1) && (
            <button className="btn primary" disabled={busy} onClick={() => act({ kind: "attach", groups: ids, person: who.id })}>
              {person ? `C'est bien ${who.name}` : `C'est ${who.name}`}
            </button>
          )}
          {!person && !open && (
            <>
              <button className="btn" aria-expanded={choosing} onClick={() => setChoosing(!choosing)}>
                Choisir la personne
              </button>
              <button className="btn" disabled={busy} title="Exclure ces visages : ils ne seront plus proposés" onClick={() => act({ kind: "exclude", groups: ids })}>
                Ignorer
              </button>
            </>
          )}
          <button
            className="btn"
            aria-expanded={open}
            onClick={() => {
              setChoosing(false);
              setOpen(!open);
            }}
          >
            {open ? "Réduire" : "Détail"}
          </button>
        </div>
      </div>
      {open ? (
        <div className="ppl-detail">
          {groups.map((g) => (
            <GroupCard key={g.id} group={g} person={person ?? undefined} people={p.people} busy={busy} act={act} />
          ))}
        </div>
      ) : (
        <div className="ppl-set">
          {faces.map((f) => (
            <button key={f.id} className="ppl-face" title="Voir la photo" aria-label={`Voir la photo${f.year ? `, ${f.year}` : ""}`} disabled={!f.uid && !f.atelier} onClick={() => photo.open(f)}>
              <img src={people.image(f.id)} alt="" loading="lazy" draggable={false} />
            </button>
          ))}
          {total > faces.length && (
            <button className="btn small" onClick={() => setOpen(true)}>
              + {fmt(total - faces.length)}
            </button>
          )}
        </div>
      )}
      {choosing && !open && <PersonPicker ask="Ce groupe est :" people={p.people} busy={busy} onPick={(w) => act({ kind: "attach", groups: ids, ...w })} />}
      {photo.dialog}
    </section>
  );
}
