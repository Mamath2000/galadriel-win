import { useState } from "react";
import type { Act, Action, Face, Group, Overview } from "./api";
import { useFacePhoto } from "./FacePhoto";
import { Faces, nFaces } from "./GroupCard";
import { PersonPicker } from "./PersonPicker";

/** Visages isolés, à nommer ou exclure par lot ; ou visages exclus, à reprendre. */
export function LooseFaces(p: { excluded: boolean; groups: Group[]; faces: Face[]; info: Overview; busy: boolean; act: Act }) {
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
      {photo.dialog}
    </section>
  );
}
