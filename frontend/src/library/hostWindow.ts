// When the page runs inside the GalWin desktop shell (pywebview), full screen is a state of the native window:
// the HTML Fullscreen API is unreliable in an embedded WebView2. In a browser, `pywebview` is absent and the
// slideshow keeps using the Fullscreen API.
interface HostApi {
  set_fullscreen?: (on: boolean) => Promise<boolean>;
  process_inbox?: () => Promise<HostAnswer>;
}

/** Réponse de GalWin à une demande au serveur : réussie ou non, et le message à montrer tel quel. */
export interface HostAnswer {
  ok: boolean;
  message: string;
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

/** True when the native window handles full screen (the call is then already made). */
export function hostFullscreen(on: boolean): boolean {
  const api = hostApi();
  if (!api || typeof api.set_fullscreen !== "function") return false;
  void api.set_fullscreen(on).catch(() => {});
  return true;
}
