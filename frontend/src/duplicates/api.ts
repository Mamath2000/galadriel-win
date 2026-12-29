import { call } from "../library/api";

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

// sondages de fond : ils ne repoussent pas le délai d'inactivité de la session
const background = { headers: { "X-Galadriel-Background": "1" } };

export const duplicates = {
  job: () => call<PrintJob>("/api/duplicates/job", background),
  atelier: () => call<{ job: PrintJob; matches: Record<string, Twin[]> }>("/api/duplicates/atelier", background),
  stop: () => call<PrintJob>("/api/duplicates/stop", { method: "POST" }),
};
