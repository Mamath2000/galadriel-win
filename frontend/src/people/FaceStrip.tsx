import { people } from "./api";
import "./people.css";

const FRAMES = 12;

/** Bande de visages qui défile pendant leur recherche : cases vides, puis les visages au fil de l'analyse. */
export function FaceStrip({ recent }: { recent: number[] }) {
  const frames = Array.from({ length: Math.max(FRAMES, recent.length) }, (_, i) => recent[i] ?? null);
  return (
    <div className="ppl-strip" aria-hidden="true">
      <div className="ppl-strip-track">
        {[...frames, ...frames].map((id, i) => (
          <div key={i}>
            {/* un visage oublié entre-temps laisse sa case vide */}
            {id !== null && <img key={id} src={people.image(id)} alt="" onError={(e) => (e.currentTarget.hidden = true)} />}
          </div>
        ))}
      </div>
    </div>
  );
}
