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

/** Zone dont les photos sont dans le panneau. `spot` : des photos au même endroit, montrées par dossier sur la carte.
 * `folder` : le seul dossier retenu, choisi sur la carte. */
type Zone = Box & { spot?: { lat: number; lon: number }; folder?: number };

/** La vue, gardée dans l'historique du navigateur : au retour d'un dossier, la carte se rouvre où on l'a laissée. */
interface Kept {
  center: [number, number];
  zoom: number;
  zone: Zone | null;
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

const FAN = 4; // dossiers montrés sur la carte ; les autres sont dans le panneau

/** Une image par dossier, à la place d'une zone qu'on ne peut plus diviser. `pick` : un clic ne garde que ce dossier, ou les
 * remontre tous (`undefined`, bouton de retour du dossier retenu). */
function fan(L: Leaflet, folders: MapFolder[], at: LatLng, chosen: MapFolder | undefined, pick: (id?: number) => void): Marker {
  const el = document.createElement("div");
  const shown = chosen ? [chosen] : folders.slice(0, FAN);
  el.style.setProperty("--n", String(shown.length)); // en ligne, voir map.css
  for (const f of shown) {
    const a = document.createElement("button");
    a.type = "button";
    a.className = "folder";
    a.title = chosen ? "Revenir aux autres dossiers" : `Voir seulement ${f.rel_path || "Bibliothèque"} (${photos(f.count)})`;
    a.onclick = () => pick(chosen ? undefined : f.id);
    const img = document.createElement("img");
    img.src = library.thumb(f.uid);
    img.alt = "";
    img.onerror = () => (img.style.visibility = "hidden");
    const n = document.createElement("span");
    n.className = "n";
    n.textContent = fmt(f.count);
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = f.name || "Bibliothèque";
    a.append(img, n, name);
    if (chosen) {
      const back = document.createElement("span");
      back.className = "back";
      back.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 12H5M11 5.5L4.5 12l6.5 6.5" /></svg>';
      a.append(back);
    }
    el.append(a);
  }
  const more = folders.length - FAN;
  if (more > 0 && !chosen) {
    const p = document.createElement("p");
    p.textContent = more > 1 ? `${fmt(more)} autres dossiers dans la liste` : "1 autre dossier dans la liste";
    el.append(p);
  }
  L.DomEvent.disableClickPropagation(el);
  const icon = L.divIcon({ className: "map-fan", html: el, iconSize: [0, 0] });
  return L.marker(at, { icon, interactive: false, keyboard: false, zIndexOffset: 100_000 });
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
  const [zone, setZone] = useState<Zone | null>(() => kept()?.zone ?? null); // ses photos et leurs dossiers, dans le panneau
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
        // changer de zoom ou cliquer à côté referme les images par dossier ; le panneau reste
        map.on("zoomstart click", () => setZone((z) => z && { ...z, spot: undefined }));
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

  const area = zone && [zone.south, zone.west, zone.north, zone.east, year].join();
  const { folders, error: foldersError } = useZoneFolders(zone, year, `${area}-${version}`);

  const spot = zone?.spot;
  const chosen = folders?.find((f) => f.id === zone?.folder);
  const pick = (folder?: number) => setZone((z) => z && { ...z, folder });
  useEffect(() => {
    if (!ready || !spot || !folders || folders.length < 2) return;
    const { L, map } = ready;
    // la copie du monde qu'on regarde
    const lon = spot.lon + 360 * Math.round((map.getCenter().lng - spot.lon) / 360);
    const m = fan(L, folders, L.latLng(spot.lat, lon), chosen, pick).addTo(map);
    const { x, y } = map.getSize(); // petite carte : au centre
    map.panInside([spot.lat, lon], { padding: [Math.min(260, x / 2 - 1), Math.min(150, y / 2 - 1)] });
    return () => void m.remove();
  }, [ready, spot, folders, chosen]);

  const open = (map: LeafletMap, L: Leaflet, c: MapCluster, shift: number) => {
    if (map.getZoom() >= MAX_ZOOM || inseparable(map, c)) return setZone({ ...c, spot: { lat: c.lat, lon: c.lon } });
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
        {zone && <ZonePanel key={`${area}-${zone.folder}`} box={zone} folders={folders} folder={zone.folder} onAll={() => pick()} error={foldersError} year={year} version={version} onClose={() => setZone(null)} />}
      </div>
    </main>
  );
}

/** Les dossiers où sont rangées les photos de la zone, les plus fournis d'abord ; `null` : pas encore lus. `key` : ce qui
 * désigne la zone, dont l'objet change sans que ses bords changent. */
function useZoneFolders(zone: Box | null, year: number | undefined, key: string) {
  const [got, setGot] = useState<{ key: string; folders: MapFolder[] | null; error: string | null } | null>(null);
  useEffect(() => {
    if (!zone) return;
    const stop = new AbortController();
    library
      .mapFolders(zone, year, stop.signal)
      .then((folders) => setGot({ key, folders, error: null }))
      .catch((e) => !stop.signal.aborted && setGot({ key, folders: null, error: (e as Error).message }));
    return () => stop.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  return got?.key === key ? got : { folders: null, error: null };
}

const FIRST = 5; // dossiers montrés avant « Tous les dossiers »

/** Les photos d'une zone et leurs dossiers ; un clic ouvre le dossier. `folder` : ce seul dossier, `onAll` les remontre tous. */
function ZonePanel(p: { box: Box; folders: MapFolder[] | null; folder?: number; onAll: () => void; error: string | null; year?: number; version: number; onClose: () => void }) {
  const { folder, error, year, version, onClose } = p;
  const folders = folder === undefined ? p.folders : (p.folders?.filter((f) => f.id === folder) ?? null);
  const { south, west, north, east } = p.box;
  const [all, setAll] = useState(false);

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
          {folder !== undefined && (p.folders?.length ?? 0) > 1 && (
            <button className="btn small" onClick={p.onAll}>
              Revenir aux {fmt(p.folders!.length)} dossiers
            </button>
          )}
        </nav>
      )}
      <PhotoGrid filter={{ box: { south, west, north, east }, year, folder, direct: folder !== undefined }} version={version} tile={120} empty="Aucune photo dans cette zone." />
    </aside>
  );
}
