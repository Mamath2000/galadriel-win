/** Événements émis quand le serveur refuse une requête faute de session valide, ou tant que le mot de passe est temporaire. */
export const UNAUTHORIZED = "galadriel:unauthorized";
export const PASSWORD_CHANGE = "galadriel:password-change";

/**
 * Enveloppe `fetch` une fois pour toutes : une réponse 401 (session expirée ou fermée ailleurs) ou 403
 * `password_change_required` est signalée à l'interface, qui affiche alors la connexion ou le changement de mot de passe,
 * sans que chaque écran ait à gérer le cas.
 */
/** Une écriture est refusée pendant la sauvegarde de la photothèque (homelab#462, quelques minutes). */
export const BACKUP_IN_PROGRESS = "galadriel:backup-in-progress";

/** Un partage répond 401 : ni session, ni cookie d'ouverture encore valable. */
export const SHARE_UNAUTHORIZED = "galadriel:share-unauthorized";

/** Des fichiers de la bibliothèque ont pu changer : le menu recompte ce qui reste à publier (homelab#536). */
export const LIBRARY_WRITTEN = "galadriel:library-written";
export const libraryWritten = () => void window.dispatchEvent(new Event(LIBRARY_WRITTEN));

/** Une écriture de l'API de la bibliothèque, hors aperçus, scan (qui a son propre suivi) et publication. */
const writes = (url: string, method = "GET") =>
  method !== "GET" && url.startsWith("/api/library/") && !/\/preview$|^\/api\/library\/(scan|publish)/.test(url);

export function watchSession(): void {
  const original = window.fetch.bind(window);
  window.fetch = async (input, init) => {
    const r = await original(input, init);
    const url = typeof input === "string" ? input : input instanceof URL ? input.pathname : input.url;
    if (url.startsWith("/api/shared/")) {
      // un refus de partage (mot de passe, ouverture expirée) ne dit rien de la session : la galerie s'en charge
      if (r.status === 401 && url !== "/api/shared/open") window.dispatchEvent(new Event(SHARE_UNAUTHORIZED));
    } else if (url.startsWith("/api/") && !url.startsWith("/api/auth/")) {
      if (r.ok && writes(url, init?.method)) libraryWritten();
      if (r.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED));
      else if (r.status === 503) {
        const body = await r.clone().json().catch(() => null);
        if (body?.detail === "backup_in_progress") window.dispatchEvent(new Event(BACKUP_IN_PROGRESS));
      } else if (r.status === 403) {
        const body = await r.clone().json().catch(() => null);
        if (body?.detail === "password_change_required") window.dispatchEvent(new Event(PASSWORD_CHANGE));
      }
    }
    return r;
  };
}
