import { useState } from "react";
import { fmt } from "../library/api";
import { DRAG, people, type Act, type Action, type Face, type Group, type PersonInfo } from "./api";
import { useFacePhoto } from "./FacePhoto";
import { PersonPicker } from "./PersonPicker";

export const plural = (n: number, word: string) => `${fmt(n)} ${word}${n > 1 ? "s" : ""}`;
export const nFaces = (n: number) => (n === 0 ? "aucun visage" : plural(n, "visage"));
type Who = { id: number; name: string };
const FIRST = 48; // visages montrés d'emblée : assez pour juger un groupe

/** Un groupe de détection : ses visages, à qui il est, et ce qu'on peut en faire. `person` : la personne affichée. */
export function GroupCard(p: { group: Group; person?: Who; people: PersonInfo[]; busy: boolean; act: Act }) {
  const { group: g, person, busy } = p;
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const [choosing, setChoosing] = useState(false);
  const [cut, setCut] = useState<Set<number> | null>(null); // visages du nouveau groupe
  const [error, setError] = useState<string | null>(null);
  const photo = useFacePhoto();

  const chosen = g.faces.filter((f) => picked.has(f.id));
  const part = chosen.length > 0 && chosen.length < g.faces.length; // une partie du groupe seulement
  const act = async (a: Action) => {
    if (await p.act(a)) {
      setPicked(new Set());
      setChoosing(false);
      setCut(null);
    }
  };
  const separate = async () => {
    setChoosing(false);
    setPicked(new Set());
    try {
      setCut(new Set((await people.cut(g.id)).faces));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const status =
    g.state === "confirmed"
      ? { text: "Confirmé", cls: "" }
      : person
        ? { text: "Rattaché automatiquement, à confirmer", cls: "ask" }
        : g.guess
          ? { text: `Ressemble à ${g.guess.name}`, cls: "ask" }
          : { text: "Personne inconnue", cls: "" };
  const yes = person ? (g.state === "confirmed" ? null : person) : g.guess;
  const years = g.years ? (g.years[0] === g.years[1] ? `, ${g.years[0]}` : `, ${g.years[0]} à ${g.years[1]}`) : "";

  return (
    <section
      className={`ppl-group ${status.cls}`}
      aria-label={`Groupe ${g.id}`}
      draggable={!cut}
      onDragStart={(e) => {
        e.dataTransfer.setData(DRAG, String(g.id));
        e.dataTransfer.effectAllowed = "move";
      }}
    >
      <div className="ppl-group-head">
        <div>
          <h2>Groupe {g.id}</h2>
          <div className="ppl-meta">
            {nFaces(g.faces.length)}
            {years}
          </div>
          <div className={`ppl-status ${status.cls}`}>{status.text}</div>
        </div>
        <div className="ppl-actions">
          {yes && (
            <button className="btn primary" disabled={busy} onClick={() => act({ kind: "attach", groups: [g.id], person: yes.id })}>
              {person ? `C'est bien ${yes.name}` : `C'est ${yes.name}`}
            </button>
          )}
          <button
            className="btn"
            aria-expanded={choosing}
            onClick={() => {
              setCut(null);
              setChoosing(!choosing);
            }}
          >
            {person ? "Rattacher à…" : "Choisir la personne"}
          </button>
          {g.faces.length > 1 && (
            <button className="btn" aria-expanded={!!cut} disabled={busy} onClick={() => (cut ? setCut(null) : void separate())}>
              Séparer…
            </button>
          )}
          {person ? (
            <button className="btn" disabled={busy} onClick={() => act({ kind: "detach", groups: [g.id] })}>
              Retirer de {person.name}
            </button>
          ) : (
            <button className="btn" disabled={busy} title="Exclure ces visages : ils ne seront plus proposés" onClick={() => act({ kind: "exclude", groups: [g.id] })}>
              Ignorer
            </button>
          )}
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      {cut ? (
        <Cut group={g} person={person} side={cut} busy={busy} onChange={setCut} onCancel={() => setCut(null)} onDone={() => act({ kind: "split", faces: [...cut] })} />
      ) : (
        <Faces faces={g.faces} picked={picked} onPick={setPicked} />
      )}

      {chosen.length > 0 && !cut && (
        <div className="ppl-bar">
          <span className="ppl-bar-text">
            {nFaces(chosen.length)} choisi{chosen.length > 1 ? "s" : ""}
          </span>
          {chosen.length === 1 && (chosen[0].uid || chosen[0].atelier) && (
            <button className="btn" onClick={() => photo.open(chosen[0])}>
              Voir la photo
            </button>
          )}
          {part && (
            <button className="btn" disabled={busy} onClick={() => act({ kind: "split", faces: chosen.map((f) => f.id) })}>
              Sortir du groupe
            </button>
          )}
          <button className="btn" aria-expanded={choosing} onClick={() => setChoosing(!choosing)}>
            Rattacher ces visages à…
          </button>
          <button className="btn" disabled={busy} onClick={() => act({ kind: "exclude", faces: chosen.map((f) => f.id) })}>
            Exclure
          </button>
          <button className="btn" onClick={() => setPicked(new Set())}>
            Désélectionner
          </button>
        </div>
      )}
      {photo.dialog}
      {choosing && !cut && (
        <PersonPicker
          ask={part ? (chosen.length > 1 ? "Ces visages sont :" : "Ce visage est :") : "Ce groupe est :"}
          people={p.people.filter((x) => x.id !== person?.id)}
          busy={busy}
          onPick={(who) => act({ kind: "attach", ...(part ? { faces: chosen.map((f) => f.id) } : { groups: [g.id] }), ...who })}
        />
      )}
    </section>
  );
}

/** Coupure proposée, à corriger d'un clic avant de valider. */
function Cut(p: { group: Group; person?: Who; side: Set<number>; busy: boolean; onChange: (s: Set<number>) => void; onCancel: () => void; onDone: () => void }) {
  const flip = (id: number) => {
    const next = new Set(p.side);
    if (!next.delete(id)) next.add(id);
    p.onChange(next);
  };
  const parts = [
    { title: `Groupe ${p.group.id}`, where: p.person ? `reste à ${p.person.name}` : "reste ici", faces: p.group.faces.filter((f) => !p.side.has(f.id)), cls: "" },
    { title: "Nouveau groupe", where: "attendra un nom", faces: p.group.faces.filter((f) => p.side.has(f.id)), cls: "new" },
  ];
  return (
    <>
      <p className="ppl-note">Voici une coupure possible. Cliquez un visage pour le changer de côté.</p>
      <div className="ppl-cut">
        {parts.map((part) => (
          <div key={part.title} className={`ppl-part ${part.cls}`}>
            <h3>{part.title}</h3>
            <div className="ppl-meta">
              {nFaces(part.faces.length)}, {part.where}
            </div>
            <div className="ppl-faces">
              {part.faces.map((f, i) => (
                <button key={f.id} className="ppl-face" aria-label={`Visage ${i + 1}, changer de côté`} onClick={() => flip(f.id)}>
                  <img src={people.image(f.id)} alt="" loading="lazy" />
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
      <div className="ppl-actions">
        <button className="btn primary" disabled={p.busy || parts.some((x) => !x.faces.length)} onClick={p.onDone}>
          Séparer en deux groupes
        </button>
        <button className="btn" onClick={p.onCancel}>
          Ne pas séparer
        </button>
      </div>
    </>
  );
}

/** Grille de visages : un clic en choisit un seul, Ctrl + clic en ajoute ou en retire un. `actions` : boutons sous chaque visage. */
export function Faces(p: { faces: Face[]; picked: Set<number>; onPick: (s: Set<number>) => void; actions?: (f: Face) => React.ReactNode; big?: boolean }) {
  const [all, setAll] = useState(false);
  const limit = p.big ? FIRST * 5 : FIRST;
  const shown = all ? p.faces : p.faces.slice(0, limit);
  return (
    <div className={`ppl-faces ${p.big ? "big" : ""}`}>
      {shown.map((f, i) => {
        const on = p.picked.has(f.id);
        const face = (
          <button
            key={f.id}
            className="ppl-face"
            aria-pressed={on}
            aria-label={`Visage ${i + 1}${f.year ? `, ${f.year}` : ""}`}
            title={f.year ? String(f.year) : undefined}
            onClick={(e) => {
              const add = e.ctrlKey || e.metaKey;
              const next = new Set(add ? p.picked : []);
              // sans Ctrl, recliquer le seul visage choisi le désélectionne
              if (add ? !next.delete(f.id) : !(on && p.picked.size === 1)) next.add(f.id);
              p.onPick(next);
            }}
          >
            <img src={people.image(f.id)} alt="" loading="lazy" draggable={false} />
          </button>
        );
        if (!p.actions) return face;
        return (
          <div key={f.id} className="ppl-cell">
            {face}
            {p.actions(f)}
          </div>
        );
      })}
      {p.faces.length > shown.length && (
        <button className="btn" onClick={() => setAll(true)}>
          Montrer les {fmt(p.faces.length - shown.length)} autres
        </button>
      )}
    </div>
  );
}
