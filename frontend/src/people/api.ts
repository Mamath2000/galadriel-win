import { call, json } from "../library/api";

/** Client de l'API des personnes (`/api/people*`, GalWin seulement). */
export interface Job {
  label: string;
  running: boolean;
  phase: "models" | "analyze" | "group" | "done" | "error";
  done: number;
  total: number;
  faces: number;
  skipped: number;
  off: number; // détection coupée : pas analysées
  failed: number;
  failed_examples: string[];
  stopped: boolean;
  error: string | null;
  atelier: boolean; // photos de l'atelier, lancée toute seule
  recent: number[]; // derniers visages trouvés
}

export interface PersonInfo {
  id: number;
  name: string;
  groups: number;
  faces: number;
  to_confirm: number;
  face: number; // visage montré
}

export interface Overview {
  job: Job;
  people: PersonInfo[];
  loose: number; // groupes sans personne
  lone: number; // visages isolés sans personne
  excluded: number;
  analyzed: number; // photos
  undo: string | null; // dernière action
  names: { pending: number; writing: boolean; error: string | null; failed: number };
  backup_error: string | null;
}

export interface Face {
  id: number;
  uid: string | null; // photo de la bibliothèque
  atelier: { id: string; lot: string } | null; // photo encore dans l'atelier
  year: number | null;
  taken_at: string | null;
}

export interface Group {
  id: number;
  state: "confirmed" | "auto" | null;
  person: { id: number; name: string } | null;
  guess: { id: number; name: string } | null;
  years: [number, number] | null;
  faces: Face[];
}

export interface Person {
  id: number;
  name: string;
  groups: Group[];
}

/** Visage d'une photo, sur elle. `state` : confirmé, `auto` (nom sûr, à accepter), `guess` (nom douteux). */
export interface AtelierFace {
  id: number;
  box: [number, number, number, number]; // x, y, largeur, hauteur (0..1), repère de l'original
  excluded: boolean;
  state: "confirmed" | "auto" | "guess" | null;
  person: { id: number; name: string } | null;
}

export interface Look {
  status: "done" | "waiting" | "off" | "new" | "error"; // off : ne pas identifier (atelier) ; new : jamais analysée (bibliothèque)
  error: string | null;
  rotate: number; // sens de la photo pour lequel ces visages ont été cherchés
  faces: AtelierFace[];
}

/** Type de données d'un groupe glissé sur une personne. */
export const DRAG = "application/x-galadriel-group";

export type Who = { person: number } | { name: string };
type Chosen = { groups?: number[]; faces?: number[] };
export type Action =
  | ({ kind: "attach" } & Chosen & Who)
  | ({ kind: "name"; faces: number[] } & Who) // un visage, nommé sur sa photo
  | { kind: "confirm"; pairs: [number, number][] } // noms proposés acceptés : visage, personne
  | { kind: "detach"; groups: number[] }
  | { kind: "split" | "restore"; faces: number[] }
  | ({ kind: "exclude" } & Chosen)
  | { kind: "rename"; person: number; name: string };
/** Joue une action ; vrai si elle est faite. */
export type Act = (a: Action) => Promise<boolean>;

export const people = {
  overview: () => call<Overview>("/api/people"),
  // sondage de fond : il ne repousse pas le délai d'inactivité de la session
  poll: () => call<Overview>("/api/people", { headers: { "X-Galadriel-Background": "1" } }),
  job: () => call<Job>("/api/people/job", { headers: { "X-Galadriel-Background": "1" } }),
  look: (photo: string) => call<Look>(`/api/people/atelier/${photo}`),
  /** Visages d'une photo de la bibliothèque. `among` : personnes à proposer d'abord aux visages sans nom sûr. */
  photo: (uid: string, among: number[] = []) => call<Look>(`/api/people/photos/${uid}${among.length ? `?${among.map((id) => `among=${id}`).join("&")}` : ""}`),
  detect: (photo: string) => call<Look>(`/api/people/atelier/${photo}/detect`, { method: "POST" }),
  person: (id: number) => call<Person>(`/api/people/persons/${id}`),
  groups: (lone: boolean) => call<Group[]>(`/api/people/groups?lone=${lone}`),
  /** Ce qui attend une réponse, isolés compris : partout, ou ce qui a un visage dans ce dossier. */
  review: (folder?: number) => call<Group[]>(`/api/people/review${folder !== undefined ? `?folder=${folder}` : ""}`),
  excluded: () => call<Face[]>("/api/people/excluded"),
  cut: (group: number) => call<{ faces: number[] }>(`/api/people/groups/${group}/cut`),
  image: (face: number) => `/api/people/faces/${face}/image`,
  analyze: (target: { folder: number } | { uids: string[] }) => call<Job>("/api/people/analyze", json("POST", target)),
  stop: () => call<Job>("/api/people/stop", { method: "POST" }),
  act: (a: Action) => call<{ summary: string; person?: number }>("/api/people/actions", json("POST", a)),
  undo: () => call<{ summary: string }>("/api/people/undo", { method: "POST" }),
};
