import { useRef } from "react";
import { MapIcon, pickPosition } from "../library/PositionPicker";
import type { Geo } from "./api";
import { PlaceInput, type PlaceValue } from "./PlaceInput";

/** Champ Lieu de l'atelier, avec un bouton pour choisir la position sur la carte. Un point choisi ainsi n'appartient pas
 * au nom : on peut changer le texte sans le perdre, jusqu'au choix d'une suggestion. */
export function PlaceField(p: { value: PlaceValue; onChange: (v: PlaceValue) => void; disabled?: boolean; label?: string }) {
  const pinned = useRef<Geo | null>(null);
  const { place, geo } = p.value;
  // Coordonnées changées autrement (latitude, longitude tapées) : le point choisi ne compte plus.
  if (geo && pinned.current && (geo.lat !== pinned.current.lat || geo.lon !== pinned.current.lon)) pinned.current = null;

  const pick = async () => {
    const v = await pickPosition({ at: geo, place });
    if (!v) return;
    pinned.current = v.geo;
    p.onChange(v);
  };

  return (
    <div className="pos-place">
      <PlaceInput
        label={p.label}
        value={p.value}
        disabled={p.disabled}
        onChange={(v) => {
          if (v.geo) pinned.current = null;
          p.onChange(v.geo || !v.place.trim() ? v : { ...v, geo: pinned.current });
        }}
      />
      <button type="button" className="pos-btn" aria-label="Choisir la position sur la carte" title="Choisir la position sur la carte" disabled={p.disabled} onClick={() => void pick()}>
        <MapIcon />
      </button>
    </div>
  );
}
