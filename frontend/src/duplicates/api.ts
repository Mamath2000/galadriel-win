import { call, json, type PhotoItem } from "../library/api";

/** Doublons (homelab#515), GalWin seulement : empreintes des photos, calculées à la suite du scan. */
export interface PrintJob {
  running: boolean;
  phase: "idle" | "models" | "atelier" | "library" | "done" | "error";
  done: number; // photos de la bibliothèque
  total: number;
  failed: number;
  stopped: boolean;
  error: string | null;
  started: boolean; // un scan a déjà lancé le calcul
}
/** Photo de la bibliothèque qui ressemble à une photo de l'atelier ; `score` de 0 à 1. */
export interface Twin {
  uid: string;
  rel: string;
  folder_id: number;
  score: number;
}

/** Photo d'une paire, avec ce qui aide à choisir laquelle garder. */
export interface PairPhoto extends Pick<PhotoItem, "uid" | "taken_at" | "precision" | "width" | "height" | "folder_id" | "place"> {
  rel: string;
  size: number;
  tags: number;
  favorite: boolean;
}
export interface Pair {
  score: number;
  same: boolean; // même image, aux métadonnées près
  photos: [PairPhoto, PairPhoto];
}
export interface PairList {
  job: PrintJob;
  total: number;
  pairs: Pair[];
}

// sondages de fond : ils ne repoussent pas le délai d'inactivité de la session
const background = { headers: { "X-Galadriel-Background": "1" } };

export const duplicates = {
  job: () => call<PrintJob>("/api/duplicates/job", background),
  atelier: () => call<{ job: PrintJob; matches: Record<string, Twin[]> }>("/api/duplicates/atelier", background),
  /** `min` : ressemblance minimale, de 0 à 1. */
  pairs: (limit: number, min: number) => call<PairList>(`/api/duplicates/pairs?limit=${limit}&min_score=${min}`),
  /** « Pas un doublon », ou son annulation. */
  refuse: (uids: string[], refused = true) => call<{ refused: boolean }>("/api/duplicates/refuse", json("POST", { uids, refused })),
  stop: () => call<PrintJob>("/api/duplicates/stop", { method: "POST" }),
};
