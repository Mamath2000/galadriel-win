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
  failed: number;
  failed_examples: string[];
  stopped: boolean;
  error: string | null;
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
  uid: string | null; // photo
  year: number | null;
  taken_at: string | null;
}

export interface Group {
  id: number;
  state: "confirmed" | "auto" | null;
  guess: { id: number; name: string } | null;
  years: [number, number] | null;
  faces: Face[];
}

export interface Person {
  id: number;
  name: string;
  groups: Group[];
}

/** Type de données d'un groupe glissé sur une personne. */
export const DRAG = "application/x-galadriel-group";

export type Who = { person: number } | { name: string };
type Chosen = { groups?: number[]; faces?: number[] };
export type Action =
  | ({ kind: "attach" } & Chosen & Who)
  | { kind: "detach"; groups: number[] }
  | { kind: "split" | "restore"; faces: number[] }
  | ({ kind: "exclude" } & Chosen)
  | { kind: "rename"; person: number; name: string };

export const people = {
  overview: () => call<Overview>("/api/people"),
  // sondage de fond : il ne repousse pas le délai d'inactivité de la session
  poll: () => call<Overview>("/api/people", { headers: { "X-Galadriel-Background": "1" } }),
  person: (id: number) => call<Person>(`/api/people/persons/${id}`),
  groups: (lone: boolean) => call<Group[]>(`/api/people/groups?lone=${lone}`),
  excluded: () => call<Face[]>("/api/people/excluded"),
  cut: (group: number) => call<{ faces: number[] }>(`/api/people/groups/${group}/cut`),
  image: (face: number) => `/api/people/faces/${face}/image`,
  analyze: (target: { folder: number } | { uids: string[] }) => call<Job>("/api/people/analyze", json("POST", target)),
  stop: () => call<Job>("/api/people/stop", { method: "POST" }),
  act: (a: Action) => call<{ summary: string; person?: number }>("/api/people/actions", json("POST", a)),
  undo: () => call<{ summary: string }>("/api/people/undo", { method: "POST" }),
};
