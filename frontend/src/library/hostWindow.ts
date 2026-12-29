import { useEffect, useState } from "react";

// When the page runs inside the GalWin desktop shell (pywebview), full screen is a state of the native window:
// the HTML Fullscreen API is unreliable in an embedded WebView2. In a browser, `pywebview` is absent and the
// slideshow keeps using the Fullscreen API.
interface HostApi {
  set_fullscreen?: (on: boolean) => Promise<boolean>;
  process_inbox?: () => Promise<HostAnswer>;
  server_inbox?: () => Promise<ServerInbox | null>;
  publish?: () => Promise<PublishStatus>;
  publish_status?: () => Promise<PublishStatus>;
  server_status?: () => Promise<ServerLink>;
  server_pair?: (url: string, user: string, password: string, replace: boolean, code: string) => Promise<PairAnswer>;
  server_pair_cancel?: () => Promise<PairAnswer>;
  server_unlink_check?: () => Promise<UnlinkCheck>;
  server_unlink?: (force: boolean) => Promise<PairAnswer>;
  server_shares?: (method: string, path: string, body: unknown) => Promise<ServerAnswer>;
  sign_in?: () => Promise<{ username: string; password: string } | null>;
  setup_status?: () => Promise<SetupStatus>;
  setup_pick?: (current: string) => Promise<string>;
  setup_save?: (values: SetupValues) => Promise<SetupAnswer>;
  setup_finish?: () => Promise<HostAnswer>;
  folders_status?: () => Promise<FoldersStatus>;
  folders_save?: (values: SetupValues, confirmed: boolean) => Promise<FoldersAnswer>;
  update_status?: () => Promise<UpdateStatus>;
  update_check?: () => Promise<UpdateCheck>;
  update_install?: () => Promise<UpdateStatus>;
}

/** Version de GalWin, et mise à jour proposée (homelab#511). */
export interface UpdateStatus {
  current: string;
  latest: string | null; // plus récente et publiée ; null : à jour, ou pas encore vérifié
  page: string | null; // ses nouveautés, sur GitHub
  running: boolean; // téléchargement en cours ; GalWin se ferme ensuite tout seul
  progress: number | null; // pourcentage
  message: string; // pourquoi l'installation n'a pas eu lieu
  installable?: boolean; // faux pour un GalWin lancé depuis le dépôt : rien à y chercher ni installer
}

/** Réponse à « Rechercher une mise à jour » (homelab#535) ; `answer`, à montrer tel quel, est vide s'il y a une version
 * à installer. */
export interface UpdateCheck {
  ok: boolean; // faux : vérification impossible
  answer: string;
  state: UpdateStatus | null;
}

/** Les dossiers choisis à l'installation de GalWin, et où vit l'archive. */
export interface SetupValues {
  library: string;
  inbox: string;
  atelier: string;
  archive: string;
  archive_mode: "local" | "remote" | "both";
}

/** Réponse du serveur à une demande de l'écran Partages (homelab#519) ; `error`, à montrer tel quel, s'il n'a pas pu
 * répondre ou ne laisse pas faire. `address` : celle de la liaison. */
export interface ServerAnswer {
  status: number;
  body: unknown;
  address: string;
  error: string;
}

/** Installation : `folders` (dossiers à choisir), `server` (relier le PC, ou plus tard), `done`. */
export interface SetupStatus extends SetupValues {
  step: "folders" | "server" | "done";
}

/** Réponse à l'enregistrement des dossiers : les erreurs par champ, ou un message. */
export interface SetupAnswer {
  ok: boolean;
  message: string;
  errors: Partial<Record<keyof SetupValues, string>>;
}

/** Dossiers et mode d'archive en service (Paramètres › Dossiers, homelab#517). */
export interface FoldersStatus extends SetupValues {
  paired: boolean;
}

/** Réponse à un changement de dossiers ; `confirm` : ce qu'il faut savoir avant, rien n'est encore fait. */
export interface FoldersAnswer extends SetupAnswer {
  confirm: string[];
}

/** Ce PC et le serveur (Paramètres › Serveur) : appairé ou non, avec quelle adresse et quel compte. */
export interface ServerLink {
  paired: boolean;
  remote_url: string;
  remote_user: string;
  station_name: string;
  connected: boolean | null; // Syncthing voit le serveur ; null : inconnu
  problem?: string; // pourquoi le serveur ne répond pas, à montrer tel quel ; vide : tout va, ou pas encore su
}

/** Peut-on délier ce PC (homelab#518) ? `busy` et `pending` : non, `missing` dit pourquoi ; `unverified` : le serveur ne
 * répond pas, possible après un avertissement. `notes` : à savoir avant de confirmer. */
export interface UnlinkCheck {
  state: "ready" | "busy" | "pending" | "unverified";
  reason: string;
  missing: string[];
  notes: string[];
}

/** Où en sont les photos des téléphones (homelab#514), en nombres de fichiers. */
export interface ServerInbox {
  receiving: number; // en cours de réception sur le serveur
  waiting: number; // reçus, en attente du délai de transfert
  unreadable: number; // illisibles ou incomplets : restent sur le serveur
  transfer_at: string | null; // heure prévue du transfert de ceux en attente
  transferring: boolean; // « Traiter maintenant » en cours
  backup: boolean; // sauvegarde du serveur en cours : les transferts attendent
  sending: number; // en route vers ce PC
  problem?: string; // le serveur ne répond pas : pourquoi
}

/** Réponse à un appairage ; `code` = `station_exists` : un autre PC est relié, on peut le remplacer ; `code_required` :
 * le compte a la double authentification (homelab#419), refaire la demande avec le code. */
export interface PairAnswer {
  ok: boolean;
  message: string;
  code: string;
}

/** Ce que le serveur n'a pas reçu : nombre d'éléments, premiers noms, et causes à montrer telles quelles. */
export interface PublishStuck {
  waiting: number;
  names: string[];
  causes: string[];
}

/** Publication en cours ou terminée (homelab#508) : `ok` et `message` une fois finie. */
export interface PublishStatus {
  running: boolean;
  step: "" | "check" | "prepare" | "send" | "scan" | "done";
  progress: number | null; // pourcentage reçu par le serveur, pendant l'envoi ; 100 : il a vraiment tout
  stuck: PublishStuck | null; // l'envoi n'avance plus (homelab#537)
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

/** La page est dans la fenêtre de GalWin : son lanceur marque l'agent utilisateur, ce qui se lit dès le premier rendu
 * (le pont, lui, arrive après). */
export function inHost(): boolean {
  return navigator.userAgent.includes(" GalWin/");
}

/** Le pont de GalWin une fois prêt ; null hors de GalWin, ou s'il ne s'annonce pas à temps. */
function hostReady(ms = 15_000): Promise<HostApi | null> {
  if (!inHost()) return Promise.resolve(null);
  const ready = () => {
    const api = hostApi();
    return api && typeof api.setup_status === "function" ? api : null;
  };
  const now = ready();
  if (now) return Promise.resolve(now);
  return new Promise((resolve) => {
    const done = () => {
      window.clearTimeout(t);
      window.removeEventListener("pywebviewready", done);
      resolve(ready());
    };
    const t = window.setTimeout(done, ms);
    window.addEventListener("pywebviewready", done);
  });
}

/** Connexion sans écran dans GalWin : les identifiants du propriétaire local, que le lanceur garde. Null hors de GalWin
 * (ou avant l'installation). */
export async function hostSignIn(): Promise<{ username: string; password: string } | null> {
  const api = await hostReady();
  if (!api || typeof api.sign_in !== "function") return null;
  return api.sign_in().catch(() => null);
}

/** Installation de GalWin (premier lancement) ; null hors de GalWin. */
export async function hostSetup(): Promise<{
  status: () => Promise<SetupStatus>;
  pick: (current: string) => Promise<string>;
  save: (values: SetupValues) => Promise<SetupAnswer>;
  finish: () => Promise<HostAnswer>;
} | null> {
  const api = await hostReady();
  if (!api || typeof api.setup_save !== "function" || typeof api.setup_pick !== "function" || typeof api.setup_finish !== "function") return null;
  return {
    status: () => api.setup_status!(),
    pick: (current) => api.setup_pick!(current).catch(() => ""),
    save: (values) => api.setup_save!(values).catch((e: unknown) => ({ ok: false, message: String(e), errors: {} })),
    finish: () => api.setup_finish!().catch((e: unknown) => ({ ok: false, message: String(e) })),
  };
}

/** Paramètres › Dossiers (homelab#517) ; null hors de GalWin, ou avec un GalWin plus ancien que la page. */
export function hostFolders(): {
  status: () => Promise<FoldersStatus>;
  pick: (current: string) => Promise<string>;
  save: (values: SetupValues, confirmed: boolean) => Promise<FoldersAnswer>;
} | null {
  const api = hostApi();
  if (!api || typeof api.folders_status !== "function" || typeof api.folders_save !== "function" || typeof api.setup_pick !== "function") return null;
  return {
    status: () => api.folders_status!(),
    pick: (current) => api.setup_pick!(current).catch(() => ""),
    save: (values, confirmed) =>
      api.folders_save!(values, confirmed).catch((e: unknown) => ({ ok: false, message: String(e), errors: {}, confirm: [] })),
  };
}

/** Les partages sont ceux du serveur (homelab#519) : GalWin lui transmet les demandes. Null hors de GalWin, où le serveur
 * des partages est celui de la page. */
export async function serverShares(): Promise<((method: string, path: string, body?: unknown) => Promise<ServerAnswer>) | null> {
  if (!inHost()) return null;
  const api = await hostReady();
  if (!api || typeof api.server_shares !== "function") throw new Error("GalWin ne répond pas : fermez-le et rouvrez-le.");
  return (method, path, body) =>
    api.server_shares!(method, path, body ?? null).catch((e: unknown) => ({ status: 0, body: {}, address: "", error: String(e) }));
}

/** « Traiter maintenant » (homelab#507) : GalWin demande au serveur de déplacer sa boîte d'arrivée dans l'atelier
 * partagé, sans attendre le délai. Null hors de GalWin. */
export function hostProcessInbox(): (() => Promise<HostAnswer>) | null {
  const api = hostApi();
  if (!api || typeof api.process_inbox !== "function") return null;
  return () => api.process_inbox!().catch((e: unknown) => ({ ok: false, message: String(e) }));
}

/** Photos en attente sur le serveur, relues toutes seules (plus souvent quand il y en a) et à chaque changement de
 * `kick`. Null hors de GalWin, si ce PC n'est pas relié, ou tant que la réponse n'est pas venue. */
export function useServerInbox(kick: number): ServerInbox | null {
  useHostReady();
  const on = typeof hostApi()?.server_inbox === "function";
  const [state, setState] = useState<ServerInbox | null>(null);
  useEffect(() => {
    if (!on) return;
    let stop = false;
    let t = 0;
    const read = async () => {
      const next = await hostApi()!.server_inbox!().catch(() => null);
      if (stop) return;
      setState(next);
      const busy = next !== null && next.receiving + next.waiting + next.sending > 0;
      t = window.setTimeout(() => void read(), busy ? 5000 : 15_000); // après la réponse : jamais deux à la fois
    };
    void read();
    return () => {
      stop = true;
      window.clearTimeout(t);
    };
  }, [on, kick]);
  return state;
}

/** « Publier » (homelab#508) : GalWin envoie la bibliothèque au serveur par Syncthing, puis le serveur la range.
 * Null hors de GalWin. */
export function hostPublisher(): { start: () => Promise<PublishStatus>; status: () => Promise<PublishStatus> } | null {
  const api = hostApi();
  if (!api || typeof api.publish !== "function" || typeof api.publish_status !== "function") return null;
  return { start: () => api.publish!(), status: () => api.publish_status!() };
}

const failed = (e: unknown): PairAnswer => ({ ok: false, message: String(e), code: "" });

/** Le PC vient d'être relié ou délié : les menus et les écrans le relisent tout de suite. */
const LINK_CHANGED = "galwin-link";
const linkChanged = () => void window.dispatchEvent(new Event(LINK_CHANGED));

/** Relier ce PC au serveur (Paramètres › Serveur) : le mot de passe ne sert que le temps de l'appairage, GalWin ne le
 * garde pas. Null hors de GalWin. */
export function hostServer(): {
  status: () => Promise<ServerLink>;
  pair: (url: string, user: string, password: string, replace: boolean, code: string) => Promise<PairAnswer>;
  /** Renoncer au code ou au remplacement : GalWin ferme la session du serveur. */
  cancelPair: () => void;
  /** « Délier ce PC » (homelab#518) ; absent d'un GalWin plus ancien que la page. */
  unlinkCheck: (() => Promise<UnlinkCheck>) | null;
  unlink: (force: boolean) => Promise<PairAnswer>;
} | null {
  const api = hostApi();
  if (!api || typeof api.server_status !== "function" || typeof api.server_pair !== "function") return null;
  return {
    status: () => api.server_status!(),
    cancelPair: () => void api.server_pair_cancel?.().catch(() => undefined),
    pair: (url, user, password, replace, code) =>
      api.server_pair!(url, user, password, replace, code).catch(failed).finally(linkChanged),
    unlinkCheck: api.server_unlink_check && api.server_unlink ? () => api.server_unlink_check!() : null,
    unlink: (force) => api.server_unlink!(force).catch(failed).finally(linkChanged),
  };
}

/** True when the native window handles full screen (the call is then already made). */
export function hostFullscreen(on: boolean): boolean {
  const api = hostApi();
  if (!api || typeof api.set_fullscreen !== "function") return false;
  void api.set_fullscreen(on).catch(() => {});
  return true;
}

/** L'état de la mise à jour vient de changer : le bandeau et les Paramètres le montrent tous les deux tout de suite. */
const UPDATE_CHANGED = "galwin-update";
const updateChanged = (state: UpdateStatus) => void window.dispatchEvent(new CustomEvent(UPDATE_CHANGED, { detail: state }));

/** Mise à jour de GalWin : son état, la recherche à la demande (null si elle n'a pas lieu d'être) et l'installation.
 * Null hors de GalWin. */
export function useHostUpdate(): { state: UpdateStatus; check: (() => Promise<UpdateCheck>) | null; install: () => void } | null {
  useHostReady();
  const on = typeof hostApi()?.update_status === "function";
  const [state, setState] = useState<UpdateStatus | null>(null);
  const running = state?.running ?? false;
  useEffect(() => {
    if (!on) return;
    let stop = false;
    const read = () => hostApi()!.update_status!().then((s) => !stop && setState(s)).catch(() => {});
    void read();
    const t = window.setInterval(read, running ? 500 : 30_000);
    const changed = (e: Event) => setState((e as CustomEvent<UpdateStatus>).detail);
    window.addEventListener(UPDATE_CHANGED, changed);
    return () => {
      stop = true;
      window.clearInterval(t);
      window.removeEventListener(UPDATE_CHANGED, changed);
    };
  }, [on, running]);
  if (!state) return null;
  const check = async (): Promise<UpdateCheck> => {
    try {
      const found = await hostApi()!.update_check!();
      if (found.state) updateChanged(found.state);
      return found;
    } catch (e) {
      return { ok: false, answer: String(e), state: null };
    }
  };
  return {
    state,
    check: state.installable && typeof hostApi()?.update_check === "function" ? check : null,
    install: () => void hostApi()?.update_install?.().then(updateChanged).catch(() => {}),
  };
}

/** Peut-on partager ? Toujours sur le site ; dans GalWin, une fois ce PC relié au serveur, qui tient les partages. */
export function useSharing(): boolean {
  const linked = useHostLinked();
  return !inHost() || linked === true;
}

/** GalWin : ce PC est-il relié au serveur ? null tant que la réponse n'est pas venue (ou hors de GalWin). */
export function useHostLinked(): boolean | null {
  return useHostLink()?.paired ?? null;
}

/** Relié, mais le serveur ne répond pas : pourquoi, à montrer à côté des actions alors désactivées. Vide si tout va. */
export function useServerProblem(): string {
  return useHostLink()?.problem ?? "";
}

function useHostLink(): Pick<ServerLink, "paired" | "problem"> | null {
  useHostReady();
  const on = hostServer() !== null;
  const [linked, setLinked] = useState<ServerLink | null>(null);
  useEffect(() => {
    const server = hostServer();
    if (!on || !server) {
      setLinked(null);
      return;
    }
    let stop = false;
    const check = () => {
      server
        .status()
        .then((l) => !stop && setLinked(l))
        .catch(() => {});
    };
    check();
    const t = window.setInterval(check, 15_000);
    window.addEventListener(LINK_CHANGED, check);
    return () => {
      stop = true;
      window.clearInterval(t);
      window.removeEventListener(LINK_CHANGED, check);
    };
  }, [on]);
  return linked;
}
