/** Leaflet, chargé à la demande avec sa feuille de style : les écrans sans carte ne le téléchargent pas. */
export async function loadLeaflet() {
  const [mod] = await Promise.all([import("leaflet"), import("leaflet/dist/leaflet.css")]);
  return mod.default ?? mod;
}

export type Leaflet = Awaited<ReturnType<typeof loadLeaflet>>;

/** Fond de carte d'OpenStreetMap : les tuiles sont demandées par le navigateur, qui a donc besoin d'internet. */
export const background = (L: Leaflet) =>
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a>',
  });

/** Longitude ramenée entre -180 et 180 : la carte du monde se répète de gauche à droite. */
export const wrap = (lon: number) => ((((lon + 180) % 360) + 360) % 360) - 180;
