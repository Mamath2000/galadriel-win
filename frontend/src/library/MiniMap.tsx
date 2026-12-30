import { useEffect, useRef } from "react";
import { background, loadLeaflet } from "./leaflet";

/** Carte miniature (OpenStreetMap, Leaflet chargé à la demande) : non interactive, centrée sur la photo ; un clic ouvre
 * la carte complète. Les tuiles viennent de tile.openstreetmap.org (le navigateur a besoin d'internet).
 * Sans position (coordonnées absentes ou invalides) : placeholder sans requête externe. */
export function MiniMap(p: { lat: number | null; lon: number | null }) {
  const el = useRef<HTMLDivElement>(null);
  const { lat, lon } = p;

  useEffect(() => {
    if (lat === null || lon === null) return;
    let live = true;
    let remove: (() => void) | undefined;
    loadLeaflet()
      .then((L) => {
        if (!live || !el.current) return;
        const map = L.map(el.current, {
          zoomControl: false,
          dragging: false,
          scrollWheelZoom: false,
          doubleClickZoom: false,
          boxZoom: false,
          keyboard: false,
          touchZoom: false,
        }).setView([lat, lon], 12);
        background(L).addTo(map);
        const accent = getComputedStyle(document.documentElement).getPropertyValue("--accent").trim() || "#e8b04a";
        L.circleMarker([lat, lon], { radius: 8, color: "#fff", weight: 2, fillColor: accent, fillOpacity: 1 }).addTo(map);
        remove = () => map.remove();
      })
      .catch(() => {});
    return () => {
      live = false;
      remove?.();
    };
  }, [lat, lon]);

  if (lat === null || lon === null) {
    return (
      <div className="pe-map empty" role="img" aria-label="Pas de position">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className="pin">
          <path d="M12 2a7 7 0 00-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 00-7-7zm0 9.5A2.5 2.5 0 1112 6.5a2.5 2.5 0 010 5z" />
        </svg>
        <span className="cap">Pas de position</span>
      </div>
    );
  }

  return (
    <div className="vw-map">
      <div ref={el} className="vw-map-view" aria-label={`Carte : ${lat.toFixed(4)}, ${lon.toFixed(4)}`} />
      <a
        className="vw-map-link"
        href={`https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=14/${lat}/${lon}`}
        target="_blank"
        rel="noreferrer"
        aria-label="Ouvrir la carte complète"
        title="Ouvrir la carte complète"
      />
    </div>
  );
}
