import type { LatLng, Map as LeafletMap, Marker } from "leaflet";
import { useEffect, useRef, useState } from "react";
import { href } from "../router";
import { fmt, library, photos, type Box, type MapCluster, type MapData, type MapFolder } from "./api";
import { Icon } from "../icons";
import { background, loadLeaflet, wrap, type Leaflet } from "./leaflet";
import { PhotoGrid } from "./PhotoGrid";
import "./map.css";

const MAX_ZOOM = 18;
const MARK = 60; // côté d'une vignette (px), voir map.css ; le serveur espace les zones de 72

/** La vue, gardée dans l'historique du navigateur : au retour d'un dossier, la carte se rouvre où on l'a laissée. */
interface Kept {
  center: [number, number];
  zoom: number;
  zone: Box | null;
}
const kept = (): Kept | null => (history.state as { map?: Kept } | null)?.map ?? null;

function visible(map: LeafletMap): Box {
  const b = map.getBounds();
  const whole = b.getEast() - b.getWest() >= 360;
  return {
    south: Math.max(-90, b.getSouth()),
    north: Math.min(90, b.getNorth()),
    west: whole ? -180 : wrap(b.getWest()),
    east: whole ? 180 : wrap(b.getEast()),
  };
}

/** Des photos au même endroit, ou presque : zoomer davantage ne les séparerait pas. */
function inseparable(map: LeafletMap, c: MapCluster): boolean {
  const a = map.project([c.north, c.west], MAX_ZOOM);
  const b = map.project([c.south, c.east], MAX_ZOOM);
  return Math.max(b.x - a.x, b.y - a.y) < MARK;
}

function mark(L: Leaflet, c: MapCluster, at: LatLng): Marker {
  const el = document.createElement("div");
  const img = document.createElement("img");
  img.src = library.thumb(c.uid);
  img.alt = "";
  img.onerror = () => img.remove(); // miniature pas encore générée : fond neutre
  el.append(img);
  if (c.count > 1) {
    const n = document.createElement("span");
    n.textContent = fmt(c.count);
    el.append(n);
  }
  const icon = L.divIcon({ className: "map-mark", html: el, iconSize: [MARK, MARK] });
  // les zones les plus remplies passent devant
  return L.marker(at, { icon, title: photos(c.count), alt: photos(c.count), zIndexOffset: Math.min(c.count, 10_000) });
}

/** Carte du monde (homelab#405) : les photos regroupées par zone, avec une miniature et leur nombre. Le serveur refait les
 * groupes à chaque zoom : une zone se divise à mesure qu'on s'approche. Un clic zoome sur la zone, ou montre ses photos
 * quand elles sont toutes au même endroit. */
export function PhotoMap({ year, version }: { year?: number; version: number }) {
  const el = useRef<HTMLDivElement>(null);
  const [ready, setReady] = useState<{ L: Leaflet; map: LeafletMap } | null>(null);
  const [view, setView] = useState(0); // incrémenté quand la vue change
  const [data, setData] = useState<MapData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [zone, setZone] = useState<Box | null>(() => kept()?.zone ?? null); // ses photos et leurs dossiers, dans le panneau
  const marks = useRef(new Map<string, Marker>());

  useEffect(() => {
    let live = true;
    let clean: (() => void) | undefined;
    loadLeaflet()
      .then((L) => {
        const box = el.current;
        if (!live || !box) return;
        const map = L.map(box, {
          minZoom: 1,
          maxZoom: MAX_ZOOM,
          maxBounds: [[-85, -Infinity], [85, Infinity]],
          maxBoundsViscosity: 1,
          zoomControl: false,
        });
        const back = kept();
        if (back) map.setView(back.center, back.zoom);
        else map.setView([25, 10], box.clientWidth < 700 ? 1 : 2);
        L.control.zoom({ zoomInTitle: "Zoomer", zoomOutTitle: "Dézoomer" }).addTo(map);
        background(L).addTo(map);
        map.on("moveend", () => setView((v) => v + 1));
        const ro = new ResizeObserver(() => map.invalidateSize());
        ro.observe(box);
        clean = () => {
          ro.disconnect();
          map.remove();
        };
        setReady({ L, map });
      })
      .catch(() => live && setError("La carte n'a pas pu être chargée."));
    const posed = marks.current;
    return () => {
      live = false;
      clean?.();
      posed.clear();
    };
  }, []);

  useEffect(() => {
    if (!ready) return;
    const stop = new AbortController();
    library
      .map(ready.map.getZoom(), visible(ready.map), year, stop.signal)
      .then((d) => {
        setData(d);
        setError(null);
      })
      .catch((e) => !stop.signal.aborted && setError((e as Error).message));
    return () => stop.abort();
  }, [ready, view, year, version]);

  const shownYear = useRef(year);
  useEffect(() => {
    if (shownYear.current === year) return;
    shownYear.current = year;
    setZone(null);
  }, [year]);

  useEffect(() => {
    // la visionneuse a sa propre entrée dans l'historique ; une autre adresse est celle de l'écran suivant
    if (!ready || !location.hash.startsWith("#/carte") || location.hash.includes("photo=")) return;
    const { lat, lng } = ready.map.getCenter();
    history.replaceState({ map: { center: [lat, lng], zoom: ready.map.getZoom(), zone } satisfies Kept }, "");
  }, [ready, view, zone, year]);

  // Les vignettes déjà posées restent en place : seules celles qui changent sont retirées ou ajoutées.
  useEffect(() => {
    if (!ready || !data) return;
    const { L, map } = ready;
    const seen = map.getBounds().pad(0.2);
    const next = new Map<string, Marker>();
    for (const c of data.clusters) {
      // le monde se répète : une vignette sur chaque copie visible
      for (let lon = c.lon + 360 * Math.ceil((seen.getWest() - c.lon) / 360); lon <= seen.getEast(); lon += 360) {
        const key = [c.uid, c.count, c.lat, lon, c.south, c.west, c.north, c.east, version].join();
        const old = marks.current.get(key);
        marks.current.delete(key);
        next.set(key, old ?? mark(L, c, L.latLng(c.lat, lon)).on("click", () => open(map, L, c, lon - c.lon)).addTo(map));
      }
    }
    marks.current.forEach((m) => m.remove());
    marks.current = next;
  }, [ready, data, version]);

  const open = (map: LeafletMap, L: Leaflet, c: MapCluster, shift: number) => {
    if (map.getZoom() >= MAX_ZOOM || inseparable(map, c)) return setZone(c);
    setZone((z) => z && c); // panneau déjà ouvert : il suit la zone cliquée, pendant que la carte s'en approche
    const b = L.latLngBounds([c.south, c.west + shift], [c.north, c.east + shift]);
    const fit = map.getBoundsZoom(b, false, L.point(MARK * 2, MARK * 2));
    map.flyTo(b.getCenter(), Math.min(MAX_ZOOM, Math.max(map.getZoom() + 1, fit)), { duration: 0.6 });
  };

  return (
    <main className="map-screen">
      <div className="map-bar">
        <h1>Carte</h1>
        <span className="sub" role="status">
          {data && (data.located ? `${photos(data.located)} sur la carte` : "Aucune photo localisée")}
          {!!data?.unlocated && `, ${fmt(data.unlocated)} sans position`}
        </span>
        {error && <span className="error" role="alert">{error}</span>}
        <div className="map-tools">
          <select
            aria-label="Année"
            value={year ?? ""}
            onChange={(e) => (location.hash = href({ name: "map", year: e.target.value ? Number(e.target.value) : undefined }))}
          >
            <option value="">Toutes les années</option>
            {year !== undefined && !data?.years.some((y) => y.year === year) && <option value={year}>{year}</option>}
            {data?.years.map((y) => (
              <option key={y.year} value={y.year}>
                {y.year} ({fmt(y.count)})
              </option>
            ))}
          </select>
          <button className="btn" disabled={!ready || !data?.clusters.length} onClick={() => ready && setZone(visible(ready.map))}>
            Voir les photos affichées
          </button>
        </div>
      </div>
      <div className="map-body">
        <div ref={el} className="map-view" aria-label="Carte du monde des photos" />
        {/* `key` : une autre zone repart du haut de la liste */}
        {zone && <ZonePanel key={[zone.south, zone.west, zone.north, zone.east, year].join()} box={zone} year={year} version={version} onClose={() => setZone(null)} />}
      </div>
    </main>
  );
}

const FIRST = 5; // dossiers montrés avant « Tous les dossiers »

/** Les photos d'une zone, et les dossiers où elles sont rangées, les plus fournis d'abord ; un clic ouvre le dossier. */
function ZonePanel({ box, year, version, onClose }: { box: Box; year?: number; version: number; onClose: () => void }) {
  const [folders, setFolders] = useState<MapFolder[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [all, setAll] = useState(false);
  useEffect(() => {
    const stop = new AbortController();
    setError(null);
    library
      .mapFolders(box, year, stop.signal)
      .then(setFolders)
      .catch((e) => !stop.signal.aborted && setError((e as Error).message));
    return () => stop.abort();
    // `box` : les mêmes bords, même si l'objet change (`key` du panneau)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version]);

  return (
    <aside className="map-photos" aria-label="Photos de la zone">
      <div className="map-photos-head">
        <h2>{folders ? photos(folders.reduce((n, f) => n + f.count, 0)) : "Photos"}</h2>
        <button className="btn small" onClick={onClose}>Fermer</button>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {!!folders?.length && (
        <nav className="map-folders" aria-label="Dossiers de ces photos">
          <h3>{folders.length > 1 ? `${fmt(folders.length)} dossiers` : "Dossier"}</h3>
          {(all ? folders : folders.slice(0, FIRST)).map((f) => (
            <a key={f.id} href={href({ name: "folder", id: f.id })} title={`Ouvrir ${f.rel_path || "Bibliothèque"}`}>
              <Icon name="folders" size={16} />
              <span className="name">{f.name || "Bibliothèque"}</span>
              <span className="n">{photos(f.count)}</span>
            </a>
          ))}
          {!all && folders.length > FIRST && (
            <button className="btn small" onClick={() => setAll(true)}>
              Tous les dossiers ({fmt(folders.length)})
            </button>
          )}
        </nav>
      )}
      <PhotoGrid filter={{ box, year }} version={version} tile={120} empty="Aucune photo dans cette zone." />
    </aside>
  );
}
