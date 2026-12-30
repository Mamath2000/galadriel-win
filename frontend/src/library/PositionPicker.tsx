import type { Map as LeafletMap, Marker } from "leaflet";
import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import type { Geo } from "../atelier/api";
import { PlaceInput, type PlaceValue } from "../atelier/PlaceInput";
import { background, loadLeaflet, wrap } from "./leaflet";
import "../atelier/atelier.css";
import "./position.css";

type Point = Pick<Geo, "lat" | "lon">;

export interface PositionQuestion {
  at: Point | null; // position actuelle, montrée au départ
  /** Nom actuel du lieu, s'il se choisit avec la position (atelier : pas de coordonnées sans nom). Absent : position seule. */
  place?: string;
}

const FAR = { lat: 46.6, lon: 2.5, zoom: 5 }; // la France, à la première ouverture
let last = FAR; // vue quittée : la photo suivante a souvent été prise à côté
let asking = false;

/** Choisir une position sur la carte, dans une fenêtre au-dessus de tout, depuis n'importe quel écran. Rend `null` si l'on
 * annule. Comme `askConfirm()` : une seule à la fois, et les raccourcis de l'écran dessous restent inactifs. */
export function pickPosition(question: PositionQuestion): Promise<{ place: string; geo: Geo } | null> {
  if (asking) return Promise.resolve(null);
  asking = true;
  return new Promise((resolve) => {
    const host = document.body.appendChild(document.createElement("div"));
    const root = createRoot(host);
    root.render(
      <Picker
        {...question}
        onAnswer={(answer) => {
          if (!asking) return;
          asking = false;
          root.unmount();
          host.remove();
          resolve(answer);
        }}
      />,
    );
  });
}

function Picker(p: PositionQuestion & { onAnswer: (v: { place: string; geo: Geo } | null) => void }) {
  const naming = p.place !== undefined;
  const [text, setText] = useState(p.place ?? "");
  const [geo, setGeo] = useState<Geo | null>(p.at);
  const [moved, setMoved] = useState(false);
  const [map, setMap] = useState<LeafletMap | null>(null);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDialogElement>(null);
  const el = useRef<HTMLDivElement>(null);
  const pin = useRef<Marker | null>(null);

  const name = text.trim();
  const ready = !!geo && (!naming || !!name) && (moved || name !== (p.place ?? ""));

  const reply = (v: { place: string; geo: Geo } | null) => {
    box.current?.close(); // rend le focus
    p.onAnswer(v);
  };
  const cancel = useRef(() => reply(null));
  useEffect(() => {
    box.current?.showModal();
    box.current?.focus();
    const leave = () => cancel.current();
    addEventListener("hashchange", leave);
    return () => removeEventListener("hashchange", leave);
  }, []);

  const [start] = useState(p.at);
  useEffect(() => {
    let live = true;
    let clean: (() => void) | undefined;
    loadLeaflet()
      .then((L) => {
        if (!live || !el.current) return;
        const m = L.map(el.current, { minZoom: 2, maxZoom: 19, maxBounds: [[-85, -Infinity], [85, Infinity]], maxBoundsViscosity: 1, zoomControl: false });
        m.setView(start ? [start.lat, start.lon] : [last.lat, last.lon], start ? 14 : last.zoom);
        L.control.zoom({ zoomInTitle: "Zoomer", zoomOutTitle: "Dézoomer" }).addTo(m);
        background(L).addTo(m);
        const put = (at: { lat: number; lng: number }) => {
          setGeo({ lat: +at.lat.toFixed(6), lon: +wrap(at.lng).toFixed(6), id: null, label: null });
          setMoved(true);
        };
        const icon = L.divIcon({
          className: "pos-pin",
          iconSize: [36, 36],
          iconAnchor: [18, 33], // la pointe
          html: '<svg width="36" height="36" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2a7 7 0 00-7 7c0 5 7 13 7 13s7-8 7-13a7 7 0 00-7-7z"/><circle cx="12" cy="9" r="2.5"/></svg>',
        });
        const marker = L.marker([0, 0], { icon, draggable: true, autoPan: true, keyboard: false });
        marker.on("dragend", () => put(marker.getLatLng()));
        m.on("click", (e) => put(e.latlng));
        m.on("keypress", (e) => e.originalEvent.key === "Enter" && put(m.getCenter())); // sans souris : le centre
        pin.current = marker;
        const ro = new ResizeObserver(() => m.invalidateSize());
        ro.observe(el.current);
        clean = () => {
          const c = m.getCenter();
          last = { lat: c.lat, lon: c.lng, zoom: m.getZoom() };
          ro.disconnect();
          m.remove();
        };
        setMap(m);
      })
      .catch(() => live && setError("La carte n'a pas pu être chargée."));
    return () => {
      live = false;
      clean?.();
    };
  }, [start]);

  useEffect(() => {
    if (!map || !geo || !pin.current) return;
    // Le monde se répète : le repère va sur la copie que l'on regarde.
    const lon = geo.lon + 360 * Math.round((map.getCenter().lng - geo.lon) / 360);
    pin.current.setLatLng([geo.lat, lon]).addTo(map);
  }, [map, geo]);

  const choose = (v: PlaceValue) => {
    setText(v.place);
    if (!v.geo) return; // on tape encore : le repère ne bouge pas
    setGeo(v.geo);
    setMoved(true);
    map?.setView([v.geo.lat, v.geo.lon], Math.max(14, map.getZoom()));
  };

  return (
    <dialog
      ref={box}
      className="dialog pos"
      tabIndex={-1}
      aria-labelledby="pos-title"
      onCancel={(e) => {
        e.preventDefault();
        reply(null);
      }}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key !== "Escape") return;
        e.preventDefault();
        if (e.target instanceof HTMLInputElement) box.current?.focus(); // Échap quitte d'abord le champ
        else reply(null);
      }}
    >
      <h2 id="pos-title">Choisir la position sur la carte</h2>
      <div className="pos-field">
        <span>{naming ? "Nom du lieu" : "Aller à"}</span>
        <PlaceInput label={naming ? "Nom du lieu" : "Aller à un lieu"} value={{ place: text, geo: null }} onChange={choose} located={!naming} />
      </div>
      <div ref={el} className="pos-map" aria-label="Carte : cliquer pour placer le repère" />
      <div className="dialog-actions">
        <span className={`pos-at${error ? " error" : ""}`} role="status">
          {error ?? (!geo ? "Cliquez sur la carte à l'endroit de la photo." : `${geo.lat.toFixed(5)}, ${geo.lon.toFixed(5)}${naming && !name ? " : donnez aussi un nom au lieu." : ""}`)}
        </span>
        <button type="button" className="btn" onClick={() => reply(null)}>Annuler</button>
        <button type="button" className="btn primary" disabled={!ready} onClick={() => geo && reply({ place: name, geo })}>Utiliser cette position</button>
      </div>
    </dialog>
  );
}

/** Icône « choisir sur la carte », la même partout. */
export const MapIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 21s-6.5-6.6-6.5-11.5a6.5 6.5 0 0113 0C18.5 14.4 12 21 12 21z" />
    <circle cx="12" cy="9.5" r="2.3" />
  </svg>
);
