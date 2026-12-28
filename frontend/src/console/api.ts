/** Client de l'API de la console (`app/console/app.py`). Connexion et sessions : `auth/api.ts`, mêmes adresses. */
import { coded } from "../auth/api";
import { call, json } from "../library/api";

export interface Owner {
  id: number;
  username: string;
  name: string | null;
  email: string | null;
  must_change_password: boolean;
  activated: boolean; // faux : invité, n'a pas encore choisi son mot de passe
  last_login_at: string | null;
  two_factor: boolean; // double authentification activée (homelab#419)
}

export interface InstanceInfo {
  id: string;
  name: string;
  created_at: string;
  disabled: boolean;
  owners: Owner[];
  accounts: number;
  photos: number | null; // null : base de l'instance illisible
  size: number | null; // null : pas encore mesurée
  measured_at: string | null;
}

/** Un disque du serveur et ce qu'il porte ; un disque commun n'est donné qu'une fois. */
export interface Disk {
  holds: ("instances" | "inbox" | "archives")[];
  total: number;
  free: number;
}

export interface ServerSettings {
  public_url: string; // vide : default_public_url
  default_public_url: string; // GALADRIEL_PUBLIC_URL
  max_scans: number;
  max_scans_limit: number;
}

export interface Overview {
  instances: InstanceInfo[];
  disks: Disk[]; // le premier porte les instances
  measuring: boolean;
}

export interface NewInstance {
  id: string;
  name: string;
  owner: string;
  owner_name?: string;
  email?: string;
}

export interface Created {
  id: string;
  name: string;
  owner: Owner;
  temporary_password: string | null; // null : invité par e-mail
}

/** Un e-mail de la file, sans son contenu. */
export interface MailInfo {
  id: number;
  kind: string;
  status: "pending" | "sent" | "failed" | "cancelled";
  created_at: string;
  sent_at: string | null;
  next_at: string | null;
  recipient: string;
  instance_id: string | null;
  attempts: number;
  error: string | null;
}

export interface MailOverview {
  enabled: boolean;
  problems: string[]; // ce qui manque pour envoyer
  settings: {
    host: string;
    port: number;
    security: string;
    user: string;
    password_set: boolean;
    sender: string;
    sender_name: string;
    public_url: string;
  };
  error: string | null; // panne en cours
  paused_until: string | null;
  mails: MailInfo[];
}

/** Compte d'envoi. `host` vide efface tout ; `password` vide garde celui qui est enregistré, sur le même serveur. */
export interface MailAccount {
  host: string;
  port: number | null; // null : celui du chiffrement
  security: string;
  user: string;
  password: string;
  sender: string;
  sender_name: string;
}

/** Synchro des téléphones (homelab#471) : des nombres, jamais un nom de fichier. */
export interface SyncOverview {
  settings: { url: string; api_key: boolean };
  configured: boolean;
  server_device_id: string | null;
  version: string | null;
  checked_at: string | null;
  error: string | null;
  paused_until: string | null;
  instances: { id: string; enabled: boolean; devices: number; folders: number; pending: number; applied_at: string | null; error: string | null }[];
}

export interface ConsoleEvent {
  id: number;
  at: string;
  manager: string | null; // null : ligne de commande
  kind: string;
  instance_id: string | null;
  summary: string;
}

/** Rafraîchissement que personne n'a demandé : il ne prolonge pas la session. */
const BACKGROUND: RequestInit = { headers: { "X-Galadriel-Background": "1" } };

export const hosting = {
  overview: (background = false) => call<Overview>("/api/instances", background ? BACKGROUND : undefined),
  create: (body: NewInstance) => coded<Created>("/api/instances", json("POST", body)),
  update: (id: string, body: { name?: string; disabled?: boolean }) =>
    coded<{ id: string; name: string; disabled: boolean }>(`/api/instances/${id}`, json("PATCH", body)),
  updateOwner: (id: string, owner: number, body: { name?: string; email?: string }) =>
    coded<Owner & { invited: boolean }>(`/api/instances/${id}/owners/${owner}`, json("PATCH", body)),
  content: (id: string) => coded<{ files: number }>(`/api/instances/${id}/content`),
  remove: (id: string, confirm: string) => coded<{ moved_to: string }>(`/api/instances/${id}`, json("DELETE", { confirm })),
  sendLink: (id: string, owner: number) => coded<Owner>(`/api/instances/${id}/owners/${owner}/send-link`, { method: "POST" }),
  resetTwoFactor: (id: string, owner: number) => coded<Owner>(`/api/instances/${id}/owners/${owner}/reset-2fa`, { method: "POST" }),
  mails: (background = false) => call<MailOverview>("/api/mails", background ? BACKGROUND : undefined),
  saveMailAccount: (body: MailAccount) => coded<MailOverview>("/api/mails/settings", json("PUT", body)),
  testMail: () => coded<{ ok: true }>("/api/mails/test", { method: "POST" }),
  setEmail: (email: string) => coded<{ email: string | null }>("/api/account/email", json("PUT", { email })),
  syncthing: () => call<SyncOverview>("/api/syncthing"),
  saveSyncthing: (body: { url: string; api_key: string }) => coded<SyncOverview>("/api/syncthing/settings", json("PUT", body)),
  testSyncthing: () => coded<unknown>("/api/syncthing/test", { method: "POST" }),
  settings: () => call<ServerSettings>("/api/settings"),
  saveSettings: (body: { public_url: string; max_scans: number }) => coded<ServerSettings>("/api/settings", json("PUT", body)),
  journal: () => call<ConsoleEvent[]>("/api/journal"),
};
