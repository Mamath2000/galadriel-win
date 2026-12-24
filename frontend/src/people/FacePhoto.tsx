import { useEffect, useState } from "react";
import { atelier } from "../atelier/api";
import { useViewer } from "../library/viewer";
import type { Face } from "./api";

/** « Voir la photo » d'un visage : la visionneuse, ou l'image seule pour une photo encore dans l'atelier. */
export function useFacePhoto(): { open: (f: Face) => void; dialog: React.ReactNode } {
  const viewer = useViewer();
  const [peek, setPeek] = useState<NonNullable<Face["atelier"]> | null>(null);
  useEffect(() => {
    if (!peek) return;
    const on = (e: KeyboardEvent) => e.key === "Escape" && setPeek(null);
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  }, [peek]);
  return {
    open: (f) => (f.uid ? viewer.open(f.uid, { items: [] }) : f.atelier && setPeek(f.atelier)),
    dialog: peek && (
      <div className="dialog-backdrop" onClick={() => setPeek(null)}>
        <div className="dialog ppl-peek" role="dialog" aria-modal="true" aria-label="Photo de l'atelier" onClick={(e) => e.stopPropagation()}>
          <img src={atelier.rendered(peek.id, 0)} alt="" />
          <div className="ppl-actions">
            <span className="ppl-meta">Photo encore dans l'atelier, lot {peek.lot}.</span>
            <button className="btn" autoFocus onClick={() => setPeek(null)}>
              Fermer
            </button>
          </div>
        </div>
      </div>
    ),
  };
}
