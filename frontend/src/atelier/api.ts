import { call, json, type TagRef } from "../library/api";
import { saved } from "./saver";

export type Point = [number, number];
export type PhotoState = "todo" | "checked" | "discarded";
export type DetectMode = "auto" | "paper" | "slide";
/** `orig` : proportion du fichier lui-même (homelab#478). */
export type CropRatio = "orig" | "1:1" | "4:3" | "3:2" | "16:9";

/** Coordonnées d'un lieu (GeoNames ou lieu déjà utilisé) : écrites en GPS à l'export. */
export interface PhoneExif {
  lat: number | null;
  lon: number | null;
  camera: string | null;
  width: number | null;
  height: number | null;
}

/** Toutes les données EXIF d'une photo (homelab#489) : `sections` mises en forme, `others` par groupe exiftool. */
export interface ExifSection {
  title: string;
  rows: { name: string; value: string }[];
}
export interface PhotoExifData {
  file: string; // fichier lu : le JPEG s'il y en a un, dont l'export recopie l'EXIF
  sections: ExifSection[];
  others: ExifSection[];
}

export interface Geo {
  lat: number;
  lon: number;
  id?: number | null; // geonameid
  label?: string | null; // « Neuville-de-Poitou — Vienne »
}

/** Lieu proposé : `used` = déjà nommé (atelier, bibliothèque), avec son nombre de photos, et parfois sans position. */
export interface PlaceChoice {
  place: string;
  label: string;
  geo: Geo | null;
  used: boolean;
  count?: number;
}

/** `available` : les lieux GeoNames sont importés ; `importing`, `error` : où en est l'import demandé. */
export interface PlacesAnswer {
  available: boolean;
  importing: boolean;
  error: string | null;
  places: PlaceChoice[];
}

export interface InboxLot {
  id: string;
  name: string | null; // null : fichiers posés à la racine de la boîte d'arrivée
  photos: number;
  files: number;
  pending: { name: string; reason: string }[];
  unsupported: string[];
  subfolders: string[];
  error: string | null;
}

/** Un lot de l'atelier alimenté par l'ouverture : un par mois de prise de vue (homelab#480). */
export interface OpenedLot {
  lot: string;
  merged: boolean; // lot déjà présent : les photos s'y ajoutent, à leur date
  moved: number;
  photos: number;
}

export interface OpenResult {
  lots: OpenedLot[]; // du mois le plus ancien au plus récent
  moved: number;
  photos: number;
  renamed: Record<string, string>;
  pending: { name: string; reason: string }[];
  unsupported: string[];
  subfolders: string[];
}

/** Ouverture d'un lot en tâche de fond (homelab#475) : étapes `check` (images lues), `dates` (EXIF : mois de chaque
 * photo, puis place des nouvelles dans l'ordre de leur lot), `move`, `thumbs` (vignettes), puis `done` ou `error`.
 * Les photos sont dans l'atelier dès `result`. */
export interface OpenJob {
  id: string;
  lot: string; // lot de la boîte d'arrivée
  name: string;
  phase: "waiting" | "check" | "move" | "dates" | "thumbs" | "done" | "error";
  done: number;
  total: number;
  result: OpenResult | null;
  atelier_lot: string | null; // le lot du mois le plus récent
  atelier_lots: string[]; // tous les lots alimentés, un par mois (homelab#480)
  error: string | null;
  recent: { id: string; v?: string; src?: string }[]; // dernières vignettes : `src` tant que la photo n'est pas dans l'atelier
  failed: number;
  running: boolean;
}

/** Préréglages des options de retouche : photos du téléphone, numérisations. */
export type Preset = "phone" | "scans";

export interface LotSummary {
  id: string;
  name: string;
  preset: Preset | null; // dernier préréglage choisi dans le lot, proposé à la retouche du groupe suivant
  total: number;
  checked: number;
  discarded: number;
  todo: number;
  grouped: number; // dans un autre groupe que celui de départ
  next: number | null; // rang de la première photo à vérifier
  errors: number;
  cover: { id: string; v: string }[]; // 4 premières photos et la version de leur vignette
  origins: LotOrigin[]; // d'où viennent ses photos ; vide : pas noté (lot d'avant ce champ)
}

/** Reçues du serveur (synchro des téléphones), ou prises dans la boîte d'arrivée. */
export type LotOrigin = "mobile" | "inbox";

export type RawWb = "camera" | "auto" | "daylight";
/** Développement d'un RAW (homelab#388) : balance des blancs et exposition en EV (-3 à +3). Absent = valeur d'origine. */
export interface RawSettings {
  wb?: RawWb;
  exposure?: number;
}

/** Origine d'une valeur : saisie sur la photo, gardée de l'ancien groupe, du groupe, ou de l'EXIF gardé. */
export type ValueSource = "photo" | "kept" | "group" | "exif";

export interface AtelierPhoto {
  id: string;
  lot: string;
  lot_name: string;
  rank: number; // place dans le lot
  v: string; // version de la vignette (`thumb(id, v)`)
  name: string;
  files: string[];
  has_raw: boolean;
  has_jpeg: boolean;
  video: boolean; // gardée telle quelle : ni recadrée, ni tournée
  kind: Preset; // `phone` : EXIF gardé à l'export ; `scans` : effacé (option de la photo, sinon de son groupe)
  taken: string | null; // date et heure de prise de vue lues dans l'EXIF gardé, `2026-11-20T10:15`
  gps: boolean | null; // la photo porte ses coordonnées : elles priment sur le lieu du groupe (EXIF gardé)
  exif: PhoneExif | null; // EXIF gardé, affiché en lecture seule (homelab#477)
  state: PhotoState;
  corners: Point[] | null; // repère de l'original, HG HD BD BG ; null = image entière
  crop_ratio: CropRatio | null; // null = coins libres
  rotate: number; // horaire, appliquée après le recadrage
  flip: boolean; // miroir horizontal, appliqué après la rotation (miroir vertical = miroir + 180°)
  detect_mode: DetectMode;
  bw: boolean;
  source: "jpeg" | "raw" | null;
  raw: RawSettings; // développement du RAW ; vide = réglages d'origine
  tags: TagRef[];
  description: string | null;
  date: string | null;
  place: string | null;
  geo: Geo | null; // coordonnées du lieu propre à la photo
  /** Gardé du groupe que la photo a quitté (homelab#485) : prime sur le groupe, pas sur les saisies de la photo. */
  inherited: { date: string | null; place: string | null; geo: Geo | null; tags: TagRef[] } | null;
  /** Ce que l'export écrira ou laissera dans la photo, et d'où cela vient (homelab#488) ; calculé par le serveur. */
  values: {
    date: string | null; // `exif` : jour de la prise de vue, son heure est dans `taken`
    date_from: ValueSource | null;
    place: string | null;
    place_from: ValueSource | null;
    geo: Geo | null;
    geo_from: ValueSource | null;
  };
  /** Null : photo mise de côté ou en attente. `start` : groupe de départ du lot ; `date` : saisie ou héritée de la première photo. */
  group: { id: string; name: string; start: boolean; date: string | null; place: string | null; geo: Geo | null; tags: TagRef[] } | null;
  /** Photo sortie de son groupe, en zone d'attente (homelab#491) : le groupe quitté. */
  waiting: { group: string; name: string } | null;
  error: string | null; // JSON illisible
}

export type PhotoPatch = Partial<
  Pick<AtelierPhoto, "state" | "corners" | "crop_ratio" | "rotate" | "flip" | "detect_mode" | "bw" | "source" | "raw" | "tags" | "description" | "date" | "place" | "geo">
>;

/** Options de retouche d'un groupe (homelab#485), choisies avant de retoucher. */
export interface RetouchOptions {
  exif: "keep" | "erase";
  write_date: boolean; // EXIF gardé : la date du groupe remplace celle des photos
  gps: "missing" | "replace"; // EXIF gardé : le lieu du groupe complète ou remplace leur GPS
  crop: "fixed" | "free";
  ratio: CropRatio | null; // null : format reconnu (avec détection) ou image entière
  detect: boolean;
}

export const PRESETS: Record<Preset, RetouchOptions> = {
  phone: { exif: "keep", write_date: false, gps: "missing", crop: "fixed", ratio: null, detect: false },
  scans: { exif: "erase", write_date: true, gps: "replace", crop: "fixed", ratio: null, detect: true },
};

/** Préréglage dont ces options reprennent l'EXIF et le cadre (la date et le GPS se règlent à part) ; null si aucun. */
export function presetOf(o: RetouchOptions): Preset | null {
  const same = (p: RetouchOptions) => p.exif === o.exif && p.crop === o.crop && p.ratio === o.ratio && p.detect === o.detect;
  return same(PRESETS.phone) ? "phone" : same(PRESETS.scans) ? "scans" : null;
}

/** Options en quelques mots : « Téléphone », « EXIF effacé, coins libres, bords détectés ». */
export function optionsText(o: RetouchOptions): string {
  const preset = presetOf(o);
  if (preset) return preset === "phone" ? "Téléphone" : "Numérisation";
  const crop = o.crop === "free" ? "coins libres" : o.ratio ? `cadre ${o.ratio}` : o.detect ? "format reconnu" : "image entière";
  return [o.exif === "erase" ? "EXIF effacé" : "EXIF conservé", crop, o.detect ? "bords détectés" : null].filter(Boolean).join(", ");
}

export interface Group {
  id: string;
  name: string; // `1987-07-xx - Vacances`, ou nom provisoire (celui du lot, « Groupe 2 »)
  path: string | null; // `1987/1987-07-xx - Vacances` ; null sans nom ou sans date
  start: boolean; // groupe de départ du lot
  date: string | null; // `1987-07-xx`, saisie ou héritée
  date_origin: "group" | "photo" | "exif" | null; // `photo`, `exif` : héritée de la première photo
  label: string | null; // null : nom provisoire
  options: RetouchOptions | null; // null : pas encore choisies
  place: string | null;
  geo: Geo | null; // coordonnées du lieu : GPS des photos à l'export
  tags: TagRef[]; // appliqués à toutes les photos du groupe à l'export
  photos: string[]; // dans l'ordre d'export
  missing: string[]; // clés sans image
  started: boolean; // retouche commencée (options choisies, une photo validée) : ne se modifie plus dans Trier
  unchecked: number;
  lots: number;
  raw: number; // photos qui ont un RAW
  exists: boolean; // dossier déjà dans la bibliothèque
  first: number; // premier numéro de fichier à l'export (la numérotation continue dans un dossier existant)
  blocked: string[]; // ce qui empêche l'export (nom ou date manquants…) ; vide : exportable
}

/** Un lot, ses photos dans leur ordre et ses groupes : celui de départ d'abord, puis par ordre de création. */
export interface LotDetail {
  lot: LotSummary;
  photos: AtelierPhoto[];
  groups: Group[];
  plan_error: string | null;
  identify: boolean | null; // identifier les personnes : dernier choix du lot ; null : pas proposé ici
}

/** Récapitulatif de l'exécution du plan : ce qui sera écrit dans la bibliothèque. */
export interface ExportFile {
  id: string;
  v: string; // version de la vignette
  name: string; // nom de base d'origine
  lot_name: string;
  file: string; // `1987-07-xx - Vacances - 001.jpg`
  date: string; // `1987-07-xx`
  place: string | null;
  geo: Geo | null;
  tags: TagRef[];
  description: string | null;
  source: "jpeg" | "raw";
  rotate: number;
  flip: boolean;
  bw: boolean;
  phone: boolean; // EXIF d'origine gardé
  copied: boolean; // exporté sans ré-encodage
  video: boolean;
}

export interface ExportGroup {
  id: string;
  name: string;
  path: string | null; // null : groupe sans nom ou sans date
  date: string | null;
  place: string | null;
  geo: Geo | null;
  tags: TagRef[];
  blocked: string[]; // ce qui empêche l'export du groupe
  exists: boolean;
  first: number;
  files: ExportFile[];
  skipped: { id: string | null; name: string; reason: string }[]; // laissées dans l'atelier
}

export interface ExportPreview {
  groups: ExportGroup[];
  total: number;
  discarded: { lot: string; count: number }[]; // écartées archivées (lots sans photo à vérifier)
  ready: string[]; // groupes prêts
  running: boolean;
  exiftool: boolean;
}

export interface RunStatus {
  running: boolean;
  status: {
    finished_at: string | null;
    total: number;
    done: number;
    current: string | null;
    groups: {
      id: string;
      name: string;
      path: string;
      total: number;
      exported: { id: string; name: string; file: string }[];
      failed: { id: string; name: string; error: string }[];
    }[];
    discarded: number;
    lots_removed: string[];
    warnings: string[];
    error: string | null;
  } | null;
}

export interface GroupBody {
  date?: string | null; // null : héritée de la première photo
  label?: string | null; // null : nom provisoire
  place?: string | null;
  geo?: Geo | null;
  tags?: TagRef[];
  options?: RetouchOptions | null;
}

/** Début de la retouche d'un groupe : ses options, et les valeurs modifiées. */
export interface StartBody extends GroupBody {
  options: RetouchOptions;
  preset?: Preset | null;
  identify?: boolean; // identifier les personnes (GalWin)
  /** Fichier et balance des photos qui ont un RAW ; absent : inchangés. */
  develop?: { source: "jpeg" | "raw"; wb: RawWb };
}

/** Photos déplacées : `keep` (par défaut) : elles gardent date, lieu et tags saisis de leur ancien groupe. */
export interface NewGroupBody extends GroupBody {
  photos?: string[];
  keep?: boolean;
}

export interface AtelierTag extends TagRef {
  count: number;
}

const base = "/api/atelier";

/** Lecture de ce que les écrans modifient : après les enregistrements en cours. */
const read = <T,>(url: string) => saved().then(() => call<T>(url));

export const atelier = {
  inbox: () => call<InboxLot[]>(`${base}/inbox`),
  analyze: () => call<OpenJob>(`${base}/inbox/analyze`, { method: "POST" }),
  /** Range à leur date les photos reçues du serveur (atelier partagé avec GalWin, homelab#507). */
  arrivals: () => call<{ placed: number }>(`${base}/arrivals`, { method: "POST" }),
  jobs: () => call<{ jobs: OpenJob[] }>(`${base}/jobs`),
  sortLotByDate: (id: string) =>
    call<{ lot: LotSummary; photos: AtelierPhoto[] }>(`${base}/lots/${id}/sort-by-date`, { method: "POST" }),
  lots: () => read<{ lots: LotSummary[]; plan_error: string | null }>(`${base}/lots`),
  lot: (id: string) =>
    read<LotDetail>(`${base}/lots/${id}`),
  archiveLot: (id: string) =>
    call<{ archived: number; warnings: string[] }>(`${base}/lots/${id}/archive`, { method: "POST" }),
  /** `keepalive` : l'envoi aboutit même si la page se ferme. */
  patch: (id: string, patch: PhotoPatch) => call<AtelierPhoto>(`${base}/photos/${id}`, { ...json("PATCH", patch), keepalive: true }),
  /** Double une photo : la copie suit l'originale dans son groupe, avec ses réglages, à valider. */
  duplicate: (id: string) => call<AtelierPhoto>(`${base}/photos/${id}/duplicate`, { method: "POST" }),
  /** Met des photos de côté d'un coup ; `addToGroup` et `createGroup` les reprennent. */
  discard: (ids: string[]) => call<{ discarded: number }>(`${base}/photos/discard`, json("POST", { ids })),
  detect: (id: string, mode?: DetectMode) =>
    call<{ corners: Point[] | null }>(`${base}/photos/${id}/detect${mode ? `?mode=${mode}` : ""}`, { method: "POST" }),
  exif: (id: string) => call<PhotoExifData>(`${base}/photos/${id}/exif`),
  tags: () => call<AtelierTag[]>(`${base}/tags`),
  plan: () => read<{ groups: Group[]; waiting: string[]; plan_error: string | null }>(`${base}/plan`),
  photos: (state?: PhotoState) =>
    read<{ photos: AtelierPhoto[]; plan_error: string | null }>(`${base}/photos${state ? `?state=${state}` : ""}`),
  /** Un groupe et ses photos ; `aside` : avec celles mises de côté pendant sa retouche, à leur place. */
  group: (id: string, aside = false) => read<{ group: Group; photos: AtelierPhoto[] }>(`${base}/groups/${id}${aside ? "?aside=true" : ""}`),
  createGroup: (body: NewGroupBody) => call<Group>(`${base}/groups`, json("POST", body)),
  editGroup: (id: string, body: GroupBody) => call<Group>(`${base}/groups/${id}`, json("PATCH", body)),
  startGroup: (id: string, body: StartBody) => call<Group>(`${base}/groups/${id}/start`, json("POST", body)),
  /** Valide d'un coup les photos du groupe pas encore retouchées ; ses options doivent être choisies. */
  checkGroup: (id: string) => call<{ updated: number; failed: { id: string; error: string }[] }>(`${base}/groups/${id}/check`, { method: "POST" }),
  /** Réunit des groupes validés dans celui-ci ; `keep` : leurs photos gardent date, lieu et tags de leur groupe. */
  mergeGroups: (id: string, groups: string[], keep: boolean) => call<Group>(`${base}/groups/${id}/merge`, json("POST", { groups, keep })),
  /** Annule la retouche : le groupe revient à l'étape Trier et grouper, séparé par lot s'il en réunit plusieurs. */
  resetGroup: (id: string) => call<Group>(`${base}/groups/${id}/reset`, { method: "POST" }),
  deleteGroup: async (id: string) => {
    const r = await fetch(`${base}/groups/${id}`, { method: "DELETE" });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? r.statusText);
  },
  addToGroup: (id: string, ids: string[], keep = true) => call<Group>(`${base}/groups/${id}/photos`, json("POST", { ids, keep })),
  /** Sort des photos de leurs groupes validés, vers la zone d'attente ; `addToGroup` et `createGroup` les reposent. */
  putWaiting: (ids: string[]) => call<{ waiting: string[] }>(`${base}/waiting`, json("POST", { ids })),
  reorder: (id: string, ids: string[]) => call<Group>(`${base}/groups/${id}/order`, json("PUT", { ids })),
  exportPreview: (groups?: string[]) =>
    call<ExportPreview>(`${base}/execute/preview${groups?.length ? `?${groups.map((g) => `group=${encodeURIComponent(g)}`).join("&")}` : ""}`),
  execute: (groups: string[] | null) => call<RunStatus>(`${base}/execute`, json("POST", { groups })),
  runStatus: () => call<RunStatus>(`${base}/execute`),
  places: (q: string, limit = 8) =>
    call<PlacesAnswer>(`${base}/places?${new URLSearchParams({ q, limit: String(limit) })}`),
  /** Télécharge les lieux GeoNames en tâche de fond ; `places` dit où il en est. */
  importPlaces: () => call<{ importing: boolean }>(`${base}/places/import`, { method: "POST" }),
  /** Vignette ; avec sa version (`v` des listes), le navigateur la garde sans redemander (homelab#479). */
  video: (id: string) => `${base}/photos/${id}/video`,
  thumb: (id: string, v?: string) => `${base}/photos/${id}/thumb` + (v ? `?v=${v}` : ""),
  /** Aperçu ; avec des réglages RAW, ils sont passés dans l'adresse : l'aperçu les suit sans attendre l'enregistrement. */
  /** Résultat enregistré (recadrage, sens, noir et blanc) ; `v` change à chaque ouverture pour éviter le cache. */
  rendered: (id: string, v: number) => `${base}/photos/${id}/rendered?v=${v}`,
  image: (id: string, raw?: RawSettings) =>
    `${base}/photos/${id}/image` + (raw && (raw.wb || raw.exposure) ? `?wb=${raw.wb ?? "camera"}&exposure=${raw.exposure ?? 0}` : ""),
};

export const STATE_LABEL: Record<PhotoState, string> = {
  todo: "À vérifier",
  checked: "Vérifiée",
  discarded: "Écartée",
};

/** Date d'un groupe à partir des champs saisis : `1987-07-xx` ; null si l'année manque ou est invalide. */
export function groupDate(year: string, month: string, day: string): string | null {
  if (!/^\d{4}$/.test(year.trim())) return null;
  const two = (v: string) => (v.trim() ? v.trim().padStart(2, "0") : "xx");
  const mm = two(month);
  const dd = month.trim() ? two(day) : "xx";
  if (mm !== "xx" && !/^(0[1-9]|1[0-2])$/.test(mm)) return null;
  if (dd !== "xx" && !/^(0[1-9]|[12]\d|3[01])$/.test(dd)) return null;
  return `${year.trim()}-${mm}-${dd}`;
}

/** Champs année / mois / jour d'une date `1987-07-xx`. */
export function dateFields(date: string | null): [string, string, string] {
  const [y = "", m = "xx", d = "xx"] = (date ?? "").split("-");
  return [y, m === "xx" ? "" : m, d === "xx" ? "" : d];
}

/** Date lisible d'un groupe : « 24 déc. 1987 », « déc. 1987 », « 1987 ». */
export function formatGroupDate(date: string): string {
  const [y, m, d] = date.split("-");
  if (m === "xx") return y;
  const month = new Date(2000, Number(m) - 1, 1).toLocaleDateString("fr-FR", { month: "short" });
  return d === "xx" ? `${month} ${y}` : `${Number(d)} ${month} ${y}`;
}

/** Jour court pour les repères du bandeau de Retoucher : « 17 déc. 2026 », ou « Sans date ». */
export const shortDay = (taken: string | null) =>
  taken ? new Date(`${taken.slice(0, 10)}T12:00`).toLocaleDateString("fr-FR", { day: "numeric", month: "short", year: "numeric" }) : "Sans date";

/** Groupe validé : sa retouche est terminée, il est à l'étape Groupes. */
export const isDone = (g: Group) => g.started && !g.unchecked && g.photos.length > 0;

/** Ce qu'il reste à saisir pour exporter le groupe : « nom et année » ; null si rien ne manque. */
export const missingText = (g: Group) => [g.label ? null : "nom", g.date ? null : "année"].filter(Boolean).join(" et ") || null;

/** Date, lieu et tags d'un groupe sur une ligne. */
export const groupLine = (g: Group) =>
  [g.date ? `${formatGroupDate(g.date)}${g.date_origin === "group" ? "" : " (1re photo)"}` : "Sans date", g.place, g.tags.map((t) => t.name).join(", ")].filter(Boolean).join(" · ");

/** Date, lieu et tags qu'une photo a sans saisie propre : ceux gardés de son ancien groupe, sinon ceux de son groupe. */
export function sharedMeta(p: AtelierPhoto): { date: string | null; place: string | null; geo: Geo | null; tags: TagRef[] } {
  const { inherited: old, group: g } = p;
  return {
    date: old?.date ?? g?.date ?? null,
    place: old?.place ?? g?.place ?? null,
    geo: old?.place ? old.geo : (g?.geo ?? null),
    tags: old?.tags.length ? old.tags : (g?.tags ?? []),
  };
}

/** Transformation CSS d'une image affichée telle qu'elle sera rendue : rotation, puis miroir (appliqués de droite à
 * gauche par CSS : `scaleX(-1) rotate(…)` = tourner puis retourner). */
export function photoTransform(p: { rotate: number; flip?: boolean }): string | undefined {
  const t = [p.flip ? "scaleX(-1)" : "", p.rotate ? `rotate(${p.rotate}deg)` : ""].filter(Boolean).join(" ");
  return t || undefined;
}
