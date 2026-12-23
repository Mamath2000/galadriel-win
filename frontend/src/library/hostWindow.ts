import { useEffect, useState } from "react";

// When the page runs inside the GalWin desktop shell (pywebview), full screen is a state of the native window:
// the HTML Fullscreen API is unreliable in an embedded WebView2. In a browser, `pywebview` is absent and the
// slideshow keeps using the Fullscreen API.
interface HostApi {
  set_fullscreen?: (on: boolean) => Promise<boolean>;
  process_inbox?: () => Promise<HostAnswer>;
  publish?: () => Promise<PublishStatus>;
  publish_status?: () => Promise<PublishStatus>;
  server_status?: () => Promise<ServerLink>;
  server_pair?: (url: string, user: string, password: string, replace: boolean) => Promise<PairAnswer>;
}

/** Ce PC et le serveur (Paramètres › Serveur) : appairé ou non, avec quelle adresse et quel compte. */
export interface ServerLink {
  paired: boolean;
  remote_url: string;
  remote_user: string;
  station_name: string;
  connected: boolean | null; // Syncthing voit le serveur ; null : inconnu
}

/** Réponse à un appairage ; `code` = `station_exists` : un autre PC est relié, on peut le remplacer. */
export interface PairAnswer {
  ok: boolean;
  message: string;
  code: string;
}

/** Publication en cours ou terminée (homelab#508) : `ok` et `message` une fois finie. */
export interface PublishStatus {
  running: boolean;
  step: "" | "check" | "prepare" | "send" | "scan" | "done";
  progress: number | null; // pourcentage reçu par le serveur, pendant l'envoi
  ok: boolean | null;
  message: string;
}

/** Réponse de GalWin à une demande au serveur : réussie ou non, et le message à montrer tel quel. */
export interface HostAnswer {
  ok: boolean;
  message: string;
}

/** Re-render when the GalWin window announces its bridge (`pywebviewready`, which can come after the first render). */
export function useHostReady(): number {
  const [n, setN] = useState(0);
  useEffect(() => {
    const on = () => setN((x) => x + 1);
    window.addEventListener("pywebviewready", on);
    return () => window.removeEventListener("pywebviewready", on);
  }, []);
  return n;
}

function hostApi(): HostApi | null {
  return (window as unknown as { pywebview?: { api?: HostApi } }).pywebview?.api ?? null;
}

/** « Traiter maintenant » (homelab#507) : GalWin demande au serveur de déplacer sa boîte d'arrivée dans l'atelier
 * partagé, sans attendre le délai. Null hors de GalWin. */
export function hostProcessInbox(): (() => Promise<HostAnswer>) | null {
  const api = hostApi();
  if (!api || typeof api.process_inbox !== "function") return null;
  return () => api.process_inbox!().catch((e: unknown) => ({ ok: false, message: String(e) }));
}

/** « Publier » (homelab#508) : GalWin envoie la bibliothèque au serveur par Syncthing, puis le serveur la range.
 * Null hors de GalWin. */
export function hostPublisher(): { start: () => Promise<PublishStatus>; status: () => Promise<PublishStatus> } | null {
  const api = hostApi();
  if (!api || typeof api.publish !== "function" || typeof api.publish_status !== "function") return null;
  return { start: () => api.publish!(), status: () => api.publish_status!() };
}

/** Relier ce PC au serveur (Paramètres › Serveur) : le mot de passe ne sert que le temps de l'appairage, GalWin ne le
 * garde pas. Null hors de GalWin. */
export function hostServer(): {
  status: () => Promise<ServerLink>;
  pair: (url: string, user: string, password: string, replace: boolean) => Promise<PairAnswer>;
} | null {
  const api = hostApi();
  if (!api || typeof api.server_status !== "function" || typeof api.server_pair !== "function") return null;
  return {
    status: () => api.server_status!(),
    pair: (url, user, password, replace) =>
      api.server_pair!(url, user, password, replace).catch((e: unknown) => ({ ok: false, message: String(e), code: "" })),
  };
}

/** True when the native window handles full screen (the call is then already made). */
export function hostFullscreen(on: boolean): boolean {
  const api = hostApi();
  if (!api || typeof api.set_fullscreen !== "function") return false;
  void api.set_fullscreen(on).catch(() => {});
  return true;
}
