import { auth } from "../auth/api";
import { call, json } from "../library/api";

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
  list: () => call<Share[]>("/api/shares"),
  get: (id: string) => call<Share>(`/api/shares/${id}`),
  create: (body: ShareInput & { secret?: SecretInput | null }) =>
    coded<Share & { link_token: string | null }>("/api/shares", json("POST", body)),
  update: (id: string, body: Partial<ShareInput>) => coded<Share>(`/api/shares/${id}`, json("PATCH", body)),
  remove: (id: string) => coded<{ ok: true }>(`/api/shares/${id}`, { method: "DELETE" }),
  preview: (folders: number[], tags: number[]) => coded<ScopePreview>("/api/shares/preview", json("POST", { folders, tags })),
  /** Le lien en cours, sans le changer (`no_link`, `link_not_kept`) : jamais dans la réponse de la liste. */
  readSecret: (id: string) => coded<{ link_token: string }>(`/api/shares/${id}/secret`),
  rotateSecret: (id: string, body: SecretInput) =>
    coded<{ link_token: string; secret: Share["secret"] }>(`/api/shares/${id}/secret`, json("POST", body)),
  dropSecret: (id: string) => coded<{ ok: true }>(`/api/shares/${id}/secret`, { method: "DELETE" }),
  /** À qui ouvrir un partage : les comptes de l'instance, sauf les propriétaires. */
  people: async (): Promise<Person[]> => (await auth.users.list()).filter((u) => u.profile !== "owner"),
  /** Quelqu'un d'une autre photothèque, par son adresse e-mail exacte (erreur `unknown_recipient` sinon). */
  recipient: (email: string) => coded<Person>("/api/shares/recipient", json("POST", { email })),
  /** Copie des photos du partage dans sa propre boîte d'arrivée. */
  copy: (id: string, uids: string[]) => coded<Copied>(`/api/shared/${id}/import`, json("POST", { uids })),
  mine: () => call<MineShare[]>("/api/shares/mine"),
  openLink,
  info: (id: string) => call<PublicShare>(`/api/shared/${id}/info`),
};

/** Lien à donner : la partie après `#` n'est jamais envoyée au serveur, donc jamais journalisée. */
export const linkOf = (token: string) => `${location.origin}${location.pathname}#/partage/${token}`;

export const STATUS_LABEL: Record<ShareStatus, string> = { active: "Actif", expired: "Expiré", disabled: "Désactivé" };
