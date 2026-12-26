import { call, json, library, type FolderInfo, type PublishPreview, type TagCategory } from "../library/api";
import { serverShares } from "../library/hostWindow";
import { href } from "../router";

/** Partages (homelab#426, #427) : des dossiers et / ou des tags ouverts en lecture seule à des comptes ou par un lien. */
export type ShareStatus = "active" | "expired" | "disabled";

export interface Share {
  id: string; // identifiant public, aléatoire
  name: string;
  description: string | null;
  created_by: string | null;
  created_at: string;
  status: ShareStatus;
  active: boolean;
  expires_on: string | null; // AAAA-MM-JJ, dernier jour de validité
  allow_download: boolean;
  hide_gps: boolean;
  show_people: boolean;
  photos: number;
  folders: { id: number; rel_path: string; name: string; count: number }[];
  tags: { id: number; name: string; category: string; count: number }[];
  people: Person[];
  /** `readable` : faux pour un lien créé avant homelab#520, dont seule l'empreinte est gardée. */
  secret: { enabled: boolean; readable: boolean; password: boolean; expires_on: string | null };
  last_access_at: string | null;
  access_count: number;
}

/** Destinataire nommé ; `instance` : nom de sa photothèque s'il n'est pas d'ici (homelab#461). */
export interface Person {
  id: number;
  username: string;
  name: string | null;
  instance?: string | null;
}

/** Ce que l'on peut partager et avec qui, avec les numéros du serveur des partages (homelab#519). `uid` : identité du
 * dossier (`.galadriel.json`), la même sur le PC et sur le serveur. */
export interface Choices {
  folders: { id: number; uid: string | null; rel_path: string; name: string; total: number }[];
  tags: { id: number; name: string; category: TagCategory; count: number }[];
  people: Person[];
  mail: boolean; // les destinataires sont prévenus par e-mail
  elsewhere: boolean; // les partages sont sur un autre serveur, qui n'a que ce qui a été publié
}

export interface ShareInput {
  name: string;
  description: string | null;
  folders: number[];
  tags: number[];
  users: number[];
  expires_on: string | null;
  active: boolean;
  allow_download: boolean;
  hide_gps: boolean;
  show_people: boolean;
}

export interface ScopePreview {
  photos: number;
  cover: string[];
  first_year: number | null;
  last_year: number | null;
  with_place: number;
  with_gps: number;
  undated: number;
}

export interface SecretInput {
  password?: string | null;
  expires_on?: string | null;
}

export interface PublicShare {
  id: string;
  name: string;
  description: string | null;
  allow_download: boolean;
  hide_gps: boolean;
  show_people: boolean;
  expires_on: string | null;
  owner_preview?: boolean;
  /** Propriétaire d'une autre photothèque, téléchargement autorisé : il peut copier des photos chez lui (homelab#461). */
  can_copy?: boolean;
}

export interface MineShare extends PublicShare {
  photos: number;
  cover: string | null;
  by: string | null;
  instance: string | null; // photothèque d'origine, si ce n'est pas la sienne
}

/** Résultat d'une copie : le lot déposé dans la boîte d'arrivée. */
export interface Copied {
  lot: string;
  photos: number;
}

/** Erreur de l'API avec le texte du serveur (`detail`). */
async function coded<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new Error(typeof body.detail === "string" ? body.detail : r.statusText);
  }
  return r.json();
}

/** Une demande au serveur des partages : celui de la page, ou celui que donne la fenêtre qui l'héberge (`serverShares`).
 * `address` : où ce serveur se joint, pour les liens ; `elsewhere` : ce n'est pas celui de la page. */
async function ask<T>(method: string, path: string, body?: unknown): Promise<{ data: T; address: string; elsewhere: boolean }> {
  const elsewhere = await serverShares();
  if (!elsewhere) {
    const data = await coded<T>(path, body === undefined ? { method } : json(method, body));
    return { data, address: `${location.origin}${location.pathname}`, elsewhere: false };
  }
  const r = await elsewhere(method, path, body);
  if (r.error) throw new Error(r.error);
  if (r.status >= 300) {
    const detail = (r.body as { detail?: unknown }).detail;
    throw new Error(typeof detail === "string" ? detail : `HTTP ${r.status}`);
  }
  return { data: r.body as T, address: r.address, elsewhere: true };
}
const get = async <T>(method: string, path: string, body?: unknown) => (await ask<T>(method, path, body)).data;

const under = (address: string, hash: string) => `${address.replace(/\/+$/, "")}/${hash}`;

interface LinkAnswer {
  link_token: string | null;
  public_url: string | null; // adresse publique du serveur (console, écran Réglages) ; null : pas réglée
}
/** Demande qui rend un lien secret : il porte l'adresse publique du serveur, sinon celle où il a répondu. La partie après
 * `#` n'est jamais envoyée au serveur, donc jamais journalisée. */
async function linked<T>(method: string, path: string, body?: unknown): Promise<T & { link: string | null }> {
  const { data, address } = await ask<T & LinkAnswer>(method, path, body);
  const link = data.link_token ? under(data.public_url || address, `#/partage/${data.link_token}`) : null;
  return { ...data, link };
}

/** Refus d'ouverture d'un lien secret : code du serveur et, après trop d'essais, le délai en secondes. */
export class OpenError extends Error {
  constructor(
    code: string,
    readonly retryAfter: number | null,
  ) {
    super(code);
  }
}

/** Ouvre un lien secret : le jeton ne part que dans le corps de la requête, jamais dans une adresse. */
async function openLink(token: string, password?: string): Promise<PublicShare> {
  const r = await fetch("/api/shared/open", json("POST", { token, password: password || null }));
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    throw new OpenError(typeof body.detail === "string" ? body.detail : r.statusText, Number(r.headers.get("Retry-After")) || null);
  }
  return r.json();
}

export const shares = {
  /** Les partages, et l'adresse de la galerie de chacun (`outside` : sur un autre serveur, dans le navigateur). */
  list: async (): Promise<{ list: Share[]; gallery: (id: string) => string; outside: boolean }> => {
    const { data, address, elsewhere } = await ask<Share[]>("GET", "/api/shares");
    const gallery = (id: string) => {
      const hash = href({ name: "shared", id });
      return elsewhere ? under(address, hash) : hash;
    };
    return { list: data, gallery, outside: elsewhere };
  },
  get: (id: string) => get<Share>("GET", `/api/shares/${id}`),
  choices: async (): Promise<Choices> => {
    const { data, elsewhere } = await ask<Omit<Choices, "elsewhere">>("GET", "/api/shares/choices");
    return { ...data, elsewhere };
  },
  create: (body: ShareInput & { secret?: SecretInput | null }) => linked<Share>("POST", "/api/shares", body),
  update: (id: string, body: Partial<ShareInput>) => get<Share>("PATCH", `/api/shares/${id}`, body),
  remove: (id: string) => get<{ ok: true }>("DELETE", `/api/shares/${id}`),
  preview: (folders: number[], tags: number[]) => get<ScopePreview>("POST", "/api/shares/preview", { folders, tags }),
  /** Le lien en cours, sans le changer (`no_link`, `link_not_kept`) : jamais dans la réponse de la liste. */
  readSecret: async (id: string) => (await linked("GET", `/api/shares/${id}/secret`)).link!,
  rotateSecret: async (id: string, body: SecretInput) => (await linked("POST", `/api/shares/${id}/secret`, body)).link!,
  dropSecret: (id: string) => get<{ ok: true }>("DELETE", `/api/shares/${id}/secret`),
  /** Quelqu'un d'une autre photothèque, par son adresse e-mail exacte (erreur `unknown_recipient` sinon). */
  recipient: (email: string) => get<Person>("POST", "/api/shares/recipient", { email }),
  /** Partages enregistrés ici alors qu'ils se créent sur un autre serveur (homelab#519) : leur lien n'a jamais marché. */
  stranded: async (): Promise<Share[]> => ((await serverShares()) ? coded<Share[]>("/api/shares") : []),
  removeStranded: (id: string) => coded<{ ok: true }>(`/api/shares/${id}`, { method: "DELETE" }),
  /** Copie des photos du partage dans sa propre boîte d'arrivée. */
  copy: (id: string, uids: string[]) => coded<Copied>(`/api/shared/${id}/import`, json("POST", { uids })),
  mine: () => call<MineShare[]>("/api/shares/mine"),
  openLink,
  info: (id: string) => call<PublicShare>(`/api/shared/${id}/info`),
};

/** La bibliothèque de la page et celle du serveur des partages : la même sur le site ; dans GalWin, le serveur n'a que ce
 * qui a été publié. */
export interface Published {
  /** Le dossier du serveur qui correspond à ce dossier d'ici, par son identité. */
  here: (local: FolderInfo) => Choices["folders"][number] | undefined;
  /** Ce dossier du serveur a changé ici depuis la dernière publication (ou n'y est plus). */
  changed: (id: number) => boolean;
  /** Dossiers d'ici pas encore publiés. */
  missing: FolderInfo[];
  pending: boolean;
}

export async function published(choices: Choices, local: FolderInfo[]): Promise<Published> {
  if (!choices.elsewhere) {
    const byId = new Map(choices.folders.map((f) => [f.id, f]));
    return { here: (f) => byId.get(f.id), changed: () => false, missing: [], pending: false };
  }
  const state: PublishPreview = await library.publishPreview();
  const byUid = new Map(choices.folders.filter((f) => f.uid).map((f) => [f.uid, f]));
  const localByUid = new Map(local.filter((f) => f.uid).map((f) => [f.uid, f]));
  const uidOf = new Map(choices.folders.map((f) => [f.id, f.uid]));
  const changed = new Set(state.folders.changed);
  const fresh = new Set(state.folders.new);
  return {
    here: (f) => (f.uid ? byUid.get(f.uid) : undefined),
    changed: (id) => {
      const f = localByUid.get(uidOf.get(id) ?? null);
      return !f || changed.has(f.rel_path) || fresh.has(f.rel_path);
    },
    missing: local.filter((f) => f.total > 0 && fresh.has(f.rel_path)),
    pending: state.pending,
  };
}

export const STATUS_LABEL: Record<ShareStatus, string> = { active: "Actif", expired: "Expiré", disabled: "Désactivé" };
