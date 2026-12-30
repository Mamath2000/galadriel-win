import { useEffect, useRef, useState } from "react";
import type { CircleMarker, Map as LeafletMap } from "leaflet";
import { background, loadLeaflet } from "./leaflet";

export interface Spot {
  lat: number;
  lon: number;
}

const ZOOM = 9; // les villes autour, avec leurs noms : plus près, à la campagne, la carte n'en montre presque plus

/** Minimap du diaporama : une seule carte, déplacée de photo en photo (MiniMap est recréée à chaque position et clignoterait).
 * Photo sans position : la carte s'efface, prête pour la suivante. Aucun clic : il passe à la photo. */
export function SlideshowMap({ spot }: { spot: Spot | null }) {
  const el = useRef<HTMLDivElement>(null);
  const [view, setView] = useState<{ map: LeafletMap; marker: CircleMarker } | null>(null);
  const needed = useRef(false);
  needed.current ||= spot !== null; // pas de carte ni de tuiles avant la première photo située
  const start = needed.current;

  useEffect(() => {
    if (!start) return;
    let live = true;
    let map: LeafletMap | undefined;
    loadLeaflet()
      .then((L) => {
        if (!live || !el.current) return;
        map = L.map(el.current, {
          zoomControl: false,
          dragging: false,
          scrollWheelZoom: false,
          doubleClickZoom: false,
          boxZoom: false,
          keyboard: false,
          touchZoom: false,
        });
        background(L).addTo(map);
        const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#e8b04a";
        setView({ map, marker: L.circleMarker([0, 0], { radius: 7, color: "#fff", weight: 2, fillColor: accent, fillOpacity: 1 }) });
      })
      .catch(() => {});
    return () => {
      live = false;
      map?.remove();
      setView(null);
    };
  }, [start]);

  const lat = spot?.lat;
  const lon = spot?.lon;
  useEffect(() => {
    if (!view || lat === undefined || lon === undefined) return;
    view.map.setView([lat, lon], ZOOM, { animate: false });
    view.marker.setLatLng([lat, lon]).addTo(view.map);
  }, [view, lat, lon]);

  return (
    <div className={`slideshow-map${spot && view ? "" : " off"}`} aria-hidden="true">
      <div ref={el} />
    </div>
  );
}
