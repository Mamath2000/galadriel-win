/** Client de l'API de consultation (`/api/library/*`). */

export interface Summary {
  total: number;
  no_date: number;
  favorites: number;
  first_year: number | null;
  last_year: number | null;
  albums: { id: number; name: string }[];
}

export interface YearInfo {
  year: number;
  count: number;
  months: number[]; // 12 comptes, janvier en premier
  undated_month: number; // photos datées de l'année seulement
  cover: string[];
}

export interface MonthInfo {
  month: number;
  count: number;
  cover: string[];
}

export interface YearDetail {
  year: number;
  count: number;
  months: MonthInfo[];
  undated_month: { count: number; cover: string[] };
}

export interface PhotoItem {
  uid: string;
  name?: string; // nom du fichier
  taken_at: string | null;
  precision: "year" | "month" | "day" | "time" | null;
  width: number | null;
  height: number | null;
  folder_id: number;
  folder: string;
  place?: string | null;
  video?: boolean; // absent : liste qui ne le dit pas, voir le détail
}

export interface PhotoPage {
  items: PhotoItem[];
  next: string | null;
}

/** Zone de la carte : ses photos sont toutes entre ces bords. `west` > `east` : à travers le méridien 180. */
export interface Box {
  south: number;
  west: number;
  north: number;
  east: number;
}

export interface MapCluster extends Box {
  lat: number;
  lon: number;
  count: number;
  uid: string; // la photo montrée
}

export interface MapData {
  located: number; // photos localisées de l'année choisie, dans le monde entier
  unlocated: number;
  years: { year: number; count: number }[];
  clusters: MapCluster[];
}

/** Dossier qui contient des photos d'une zone, et leur nombre. */
export interface MapFolder {
  id: number;
  name: string;
  rel_path: string;
  count: number;
  uid: string; // l'une de ces photos
}

const boxParam = (b: Box) => [b.south, b.west, b.north, b.east].join(",");

export interface SearchResult extends PhotoPage {
  query: { year: number | null; month: number | null; decade: number | null; words: string[] };
  suggestions?: {
    years: { year: number; count: number }[];
    folders: { id: number; rel_path: string; name: string }[];
    tags: { id: number; name: string; category: string; count: number }[];
  };
}

export interface FolderInfo {
  id: number;
  parent_id: number | null;
  rel_path: string;
  name: string;
  count: number;
  total: number;
  children: number;
  uid?: string | null; // identité (`.galadriel.json`), la même sur le PC et sur le serveur ; absente dans un partage
}

export interface PhotoDetail {
  uid: string;
  rel_path?: string;
  file_name: string;
  folder: { id: number; rel_path?: string; name: string }; // chemins absents dans un partage
  raw_path?: string | null;
  size: number;
  width: number | null;
  height: number | null;
  taken_at: string | null;
  precision: PhotoItem["precision"];
  date_source: "exif" | "path" | "manual" | "unknown";
  description: string | null;
  place: string | null;
  lat: number | null;
  lon: number | null;
  tags: { id: number; name: string; category: TagCategory }[];
  favorite: boolean;
  video: boolean;
  albums: { id: number; name: string }[];
  indexed_at?: string | null;
}

export interface FolderDetail {
  id: number;
  name: string;
  rel_path: string;
  parent_id: number | null;
  breadcrumb: { id: number; name: string; rel_path: string }[];
  count: number;
  total: number;
  children: { id: number; name: string; total: number; children: number; cover: string[] }[];
  tags: { id: number; name: string; category: TagCategory; count: number }[];
  first: { taken_at: string; precision: PhotoItem["precision"] } | null;
  last: { taken_at: string; precision: PhotoItem["precision"] } | null;
}

export type TagCategory = "theme" | "place" | "person";
export interface TagRef {
  name: string;
  category: TagCategory;
}
export interface TagResult {
  photos: number;
  updated: number;
  failed: { uid: string; error: string }[];
}

export interface AlbumInfo {
  id: number;
  name: string;
  match: "all" | "any";
  year_from: number | null;
  year_to: number | null;
  tags: { id: number; name: string; category: TagCategory }[];
  created_at: string | null;
  count: number;
  cover: string[];
  first_year: number | null;
  last_year: number | null;
  folders: number;
}

export interface AlbumRule {
  match: "all" | "any";
  tags: number[];
  year_from: number | null;
  year_to: number | null;
}

export interface AlbumPreview {
  count: number;
  cover: string[];
  first_year: number | null;
  last_year: number | null;
  folders: number;
}

export interface TagInfo {
  id: number;
  name: string;
  category: "theme" | "place" | "person";
  count: number;
}

/** Aperçu de la publication vers le serveur (homelab#508, moteur local de GalWin seulement). */
export interface PublishPreview {
  first: boolean; // jamais publiée : tout est « ajouté »
  published_at: string | null;
  added: number;
  modified: number;
  deleted: number;
  moved: number; // renommées ou déplacées par GalWin (avec leur dossier, par exemple)
  added_examples: string[];
  modified_examples: string[];
  deleted_examples: string[];
  renamed: { from: string; to: string }[];
  /** Dossiers (`rel_path`) jamais publiés, et ceux qui ont changé depuis la dernière publication (homelab#519). */
  folders: { new: string[]; changed: string[] };
  files: number; // fichiers à envoyer, `.galadriel.json` et RAW compris
  unreadable?: string[]; // présents mais illisibles : laissés tels quels sur le serveur
  kept?: number; // fichiers du serveur qui ne viennent pas de ce PC : laissés en place (homelab#518)
  pending: boolean;
}

/** Photo nommée par un rapport. `trash` : elle n'est plus dans la bibliothèque, sa miniature est dans cette entrée de la
 * corbeille (`null` : nulle part). */
export interface FoundPhoto {
  uid: string;
  rel: string;
  from?: string;
  trash?: number | null;
}

/** Les photos de l'aperçu de publication, au plus 2 000 par liste. */
export type PublishPhotos = Record<"added" | "modified" | "deleted" | "moved", FoundPhoto[]>;

/** Ce que le dernier scan a trouvé ; `found` peut dater d'un scan d'avant, si le dernier n'a rien trouvé. */
export interface ScanReport {
  scanned_at: string | null;
  seen: number;
  errors: string[];
  found: {
    at: string;
    trash: number | null;
    counts: Record<"added" | "updated" | "renamed" | "missing" | "folders", number>;
    added: FoundPhoto[];
    updated: FoundPhoto[];
    renamed: FoundPhoto[];
    missing: FoundPhoto[];
    folders: { from: string; to: string }[];
  } | null;
}

export interface ScanStatus {
  running: boolean;
  waiting?: boolean; // lancé, mais un autre scan ou une écriture est en cours sur le serveur
  error: string | null;
  scanned_at: string | null; // fin du dernier scan ; null : jamais fait
  stats: {
    seen: number;
    added: number;
    updated: number;
    removed: number;
    renamed: number;
    thumbs: number;
    complete: boolean;
    current: string | null;
    errors: string[];
  } | null;
}

/** Message d'erreur de l'API : `detail` texte, ou liste d'erreurs de validation (422 de FastAPI). */
async function failure(r: Response): Promise<Error> {
  const body = await r.json().catch(() => ({}));
  const d = body.detail;
  if (d === "backup_in_progress") return new Error("Sauvegarde en cours : rien n'est perdu, réessayez dans quelques minutes.");
  if (d === "instance_unavailable") return new Error("Votre photothèque est momentanément indisponible : prévenez le gestionnaire du serveur.");
  if (Array.isArray(d)) return new Error(d.map((e: { msg?: string }) => e.msg ?? String(e)).join(" ; "));
  return new Error(typeof d === "string" ? d : r.statusText);
}

export async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  if (!r.ok) throw await failure(r);
  return r.json();
}

export const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export interface PhotoFilter {
  year?: number;
  month?: number; // 0 = datées de l'année seulement
  undated?: boolean;
  folder?: number;
  tag?: number;
  album?: number;
  place?: boolean; // lieu ou GPS
  imprecise?: boolean; // date à l'année ou au mois seulement
  favorites?: boolean;
  sort?: "date" | "name";
  direct?: boolean; // avec `folder` : ce dossier seulement, sans ses sous-dossiers
  box?: Box; // zone de la carte ; refusé dans un partage
}

function filterParams(f: PhotoFilter, q: URLSearchParams) {
  if (f.year !== undefined) q.set("year", String(f.year));
  if (f.month !== undefined) q.set("month", String(f.month));
  if (f.undated) q.set("undated", "true");
  if (f.folder !== undefined) q.set("folder", String(f.folder));
  if (f.tag !== undefined) q.set("tag", String(f.tag));
  if (f.album !== undefined) q.set("album", String(f.album));
  if (f.place) q.set("place", "true");
  if (f.imprecise) q.set("imprecise", "true");
  if (f.favorites) q.set("favorites", "true");
  if (f.sort === "name") q.set("sort", "name");
  if (f.direct) q.set("direct", "true");
  if (f.box) q.set("bbox", boxParam(f.box));
  return q;
}

/**
 * L'identifiant d'une photo suit son chemin : après un changement d'ordre, `… - 001` désigne une autre photo à la même
 * adresse, et le navigateur réutilise une image déjà affichée dans la page sans interroger le serveur. Chaque opération
 * sur les fichiers change donc l'adresse des images.
 */
let filesRev = 0;
export const filesChanged = () => {
  filesRev += 1;
};
const rev = () => (filesRev ? `?r=${filesRev}` : "");

/** Lectures communes à la bibliothèque (`/api/library`) et à un partage (`/api/shared/<id>`, homelab#428). */
function readClient(base: string) {
  return {
    summary: () => call<Summary>(`${base}/summary`),
    years: () => call<YearInfo[]>(`${base}/years`),
    year: (y: number, f: PhotoFilter = {}) => call<YearDetail>(`${base}/years/${y}?${filterParams(f, new URLSearchParams())}`),
    photos: (f: PhotoFilter, cursor?: string | null, limit = 120, signal?: AbortSignal) => {
      const q = filterParams(f, new URLSearchParams({ limit: String(limit) }));
      if (cursor) q.set("cursor", cursor);
      return call<PhotoPage>(`${base}/photos?${q}`, { signal });
    },
    search: (q: string, cursor?: string | null, limit = 120) => {
      const p = new URLSearchParams({ q, limit: String(limit) });
      if (cursor) p.set("cursor", cursor);
      return call<SearchResult>(`${base}/search?${p}`);
    },
    folders: () => call<FolderInfo[]>(`${base}/folders`),
    folder: (id: number) => call<FolderDetail>(`${base}/folders/${id}`),
    photo: (uid: string, signal?: AbortSignal) => call<PhotoDetail>(`${base}/photos/${uid}`, { signal }),
    thumb: (uid: string, size: 320 | 1280 = 320) => `${base}/photos/${uid}/thumb/${size}${rev()}`,
    image: (uid: string) => `${base}/photos/${uid}/image${rev()}`,
    /** Fichier de la vidéo, lu par morceaux ; `image` et `thumb` en donnent une image fixe. */
    video: (uid: string) => `${base}/photos/${uid}/video${rev()}`,
  };
}

export type ReadClient = ReturnType<typeof readClient>;

/** Client d'un partage : les mêmes lectures, plus le téléchargement (si le partage l'autorise). */
export function sharedClient(id: string) {
  const base = `/api/shared/${id}`;
  return { ...readClient(base), download: (uid: string) => `${base}/photos/${uid}/download` };
}

export const library = {
  ...readClient("/api/library"),
  map: (zoom: number, box: Box, year?: number, signal?: AbortSignal) => {
    const q = filterParams({ box, year }, new URLSearchParams({ zoom: String(zoom) }));
    return call<MapData>(`/api/library/map?${q}`, { signal });
  },
  mapFolders: (box: Box, year?: number, signal?: AbortSignal) =>
    call<MapFolder[]>(`/api/library/map/folders?${filterParams({ box, year }, new URLSearchParams())}`, { signal }),
  tags: () => call<TagInfo[]>("/api/library/tags"),
  albums: (sort: "name" | "count" | "recent" = "name") => call<AlbumInfo[]>(`/api/library/albums?sort=${sort}`),
  album: (id: number) => call<AlbumInfo>(`/api/library/albums/${id}`),
  albumPreview: (rule: AlbumRule) => call<AlbumPreview>("/api/library/albums/preview", json("POST", rule)),
  saveAlbum: (id: number | null, body: AlbumRule & { name: string }) =>
    call<AlbumInfo>(id === null ? "/api/library/albums" : `/api/library/albums/${id}`, json(id === null ? "POST" : "PUT", body)),
  deleteAlbum: async (id: number) => {
    const r = await fetch(`/api/library/albums/${id}`, { method: "DELETE" });
    if (!r.ok) throw await failure(r);
  },
  editPhoto: (
    uid: string,
    fields: {
      date?: string | null;
      place?: string | null;
      description?: string | null;
      lat?: number | null; // avec lon ; null et null : efface la position
      lon?: number | null;
      rotate?: 0 | 90 | 180 | 270; // rotation horaire de l'image affichée (orientation EXIF, pixels intacts)
      flip?: boolean; // miroir horizontal, après la rotation
    },
  ) =>
    call<PhotoDetail>(`/api/library/photos/${uid}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(fields),
    }),
  favorite: async (uid: string, on: boolean) => {
    const r = await fetch(`/api/library/photos/${uid}/favorite`, { method: on ? "PUT" : "DELETE" });
    if (!r.ok) throw await failure(r);
  },
  original: (uid: string, raw = false) => `/api/library/photos/${uid}/original${raw ? "?raw=true" : ""}`,
  applyTags: (target: { uids: string[] } | { folder: number }, add: TagRef[], remove: TagRef[] = []) =>
    call<TagResult>("/api/library/tags/apply", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...target, add, remove }),
    }),
  scan: () => call<ScanStatus>("/api/library/scan", { method: "POST" }),
  scanReport: () => call<ScanReport>("/api/library/scan/report"),
  publishPreview: () => call<PublishPreview>("/api/library/publish"),
  publishPhotos: () => call<PublishPhotos>("/api/library/publish/photos"),
  // sondage de fond : il ne repousse pas le délai d'inactivité de la session
  scanStatus: () => call<ScanStatus>("/api/library/scan", { headers: { "X-Galadriel-Background": "1" } }),
};

export const MONTHS = [
  "Janvier", "Février", "Mars", "Avril", "Mai", "Juin",
  "Juillet", "Août", "Septembre", "Octobre", "Novembre", "Décembre",
];

const nf = new Intl.NumberFormat("fr-FR");
export const fmt = (n: number) => nf.format(n);
export const photos = (n: number) => (n === 0 ? "Aucune photo" : n === 1 ? "1 photo" : `${fmt(n)} photos`);

export const CATEGORIES: { value: TagCategory; label: string }[] = [
  { value: "theme", label: "Thème" },
  { value: "person", label: "Personne" },
  { value: "place", label: "Lieu" },
];

/** Date affichée à sa précision : « 1970 », « juillet 1970 », « 14 juillet 1970 », « 14 juillet 1970, 15:30 ». */
export function formatDate(p: PhotoItem): string {
  if (!p.taken_at || !p.precision) return "Sans date";
  const d = new Date(p.taken_at);
  if (p.precision === "year") return String(d.getFullYear());
  if (p.precision === "month") return `${MONTHS[d.getMonth()].toLowerCase()} ${d.getFullYear()}`;
  const day = d.toLocaleDateString("fr-FR", { day: "numeric", month: "long", year: "numeric" });
  if (p.precision === "day") return day;
  return `${day}, ${d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`;
}
