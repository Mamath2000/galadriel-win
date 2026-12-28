import type { AuthenticationResponseJSON, PublicKeyCredentialCreationOptionsJSON, PublicKeyCredentialRequestOptionsJSON, RegistrationResponseJSON } from "@simplewebauthn/browser";
import { call, json } from "../library/api";

/** Rôle d'un compte dans son instance (homelab#460) : propriétaire, opérateur, lecteur. */
export type Profile = "owner" | "operator" | "reader";

export const ROLE_LABEL: Record<Profile | "manager", string> = {
  owner: "Propriétaire",
  operator: "Opérateur",
  reader: "Lecteur",
  manager: "Gestionnaire de la console",
};

export interface Me {
  id: number;
  username: string;
  email: string | null;
  name: string | null;
  profile: Profile | "manager"; // gestionnaire : dans la console seulement
  must_change_password: boolean;
  activated?: boolean; // faux : invité, n'a pas encore choisi son mot de passe
  created_at: string;
  last_login_at: string | null;
  two_factor?: boolean; // double authentification activée (homelab#419) ; absent pour un gestionnaire
  notify_inbox?: boolean; // e-mail quotidien des photos en attente (propriétaire, homelab#472)
}

/** Un compte de l'instance, tel que le voit son propriétaire. */
export type InstanceAccount = Me & { profile: Profile; activated: boolean };

/** Étape d'une connexion (homelab#419) : complète, en attente du code, ou de l'activation obligatoire. */
export type Step = "full" | "totp" | "enroll";
export type SignedIn = Me & { step: "full" };
/** Réponse à un mot de passe juste ; la console, sans double authentification, ne donne pas d'étape. */
export type SignIn = SignedIn | { step: "totp" | "enroll" } | (Me & { step?: undefined });

/** Secret à enregistrer dans l'application d'authentification, montré une seule fois. */
export interface TotpSetup {
  secret: string;
  uri: string; // otpauth://, pour le QR code
}

/** Double authentification et appareils de confiance du compte connecté. */
export interface Security {
  available: boolean; // faux : pas de clé sur le serveur, ou GalWin
  enabled: boolean;
  enabled_at: string | null;
  required: boolean; // imposée par la photothèque
  recovery_codes: number; // restants
  trusted_days: number;
  devices: { id: string; created_at: string; last_used_at: string; expires_at: string; ip: string | null; user_agent: string | null }[];
}

/** Clés d'accès du compte connecté ; `origin` : la seule adresse où elles servent, s'il y en a une. */
export interface Passkeys {
  origin: string | null;
  passkeys: { id: string; name: string; created_at: string; last_used_at: string | null }[];
}

/** Réglages de sécurité de l'instance (propriétaire) ; `missing` : comptes activés sans double authentification. */
export interface SecurityPolicy {
  available: boolean;
  require_2fa: boolean;
  trusted_days: number;
  missing: { id: number; username: string; name: string | null }[];
}

/** Ce que montre la page d'un lien reçu par e-mail. */
export interface LinkInfo {
  activated: boolean; // faux : invitation ; vrai : nouveau mot de passe
  username: string;
  name: string | null;
  instance: string;
  profile: Profile;
}

export interface AuthStatus {
  authenticated: boolean;
  step?: Step | null; // étape en cours ; absente dans la console
  passkey_origin?: string | null; // adresse où les clés d'accès servent (homelab#419)
  user: Me | null;
  instance: string | null; // nom de l'instance du compte connecté
  no_accounts: boolean;
  cookie_secure: boolean;
  mail: boolean; // des e-mails peuvent partir
  editor: boolean; // moteur local de GalWin (homelab#509) : seul lui modifie la bibliothèque, le serveur la consulte
}

export interface SessionInfo {
  id: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  ip: string | null;
  user_agent: string | null;
  current: boolean;
}

/** Erreur de l'API d'authentification : `code` est le `detail` renvoyé par le serveur ; `retryAfter` en secondes (429). */
export class AuthError extends Error {
  constructor(
    public code: string,
    public retryAfter?: number,
  ) {
    super(code);
  }
}

async function code(r: Response): Promise<AuthError> {
  const body = await r.json().catch(() => ({}));
  const retry = Number(r.headers.get("Retry-After"));
  return new AuthError(typeof body.detail === "string" ? body.detail : r.statusText, retry > 0 ? retry : undefined);
}

/** Comme `call`, mais l'erreur garde le code du serveur au lieu d'un texte. */
export async function coded<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  if (!r.ok) throw await code(r);
  return r.json();
}

export const auth = {
  status: () => call<AuthStatus>("/api/auth/status"),
  login: (username: string, password: string) => coded<SignIn>("/api/auth/login", json("POST", { username, password })),
  logout: () => coded<{ ok: true }>("/api/auth/logout", { method: "POST" }),
  changePassword: (newPassword: string, currentPassword?: string) =>
    coded<{ ok: true }>("/api/account/password", json("POST", { new_password: newPassword, current_password: currentPassword })),
  forgot: (email: string) => coded<{ ok: true }>("/api/auth/forgot", json("POST", { email })),
  linkInfo: (token: string) => coded<LinkInfo>("/api/auth/link", json("POST", { token })),
  useLink: (token: string, password: string) => coded<SignIn>("/api/auth/link/password", json("POST", { token, password })),
  totp: (code: string) => coded<SignedIn>("/api/auth/totp", json("POST", { code })),
  enrollSetup: () => coded<TotpSetup>("/api/auth/enroll/setup", { method: "POST" }),
  enrollEnable: (code: string) => coded<SignedIn & { recovery_codes: string[] }>("/api/auth/enroll/enable", json("POST", { code })),
  trust: () => coded<{ days: number }>("/api/auth/trust", { method: "POST" }),
  security: () => call<Security>("/api/account/security"),
  totpSetup: (password: string) => coded<TotpSetup>("/api/account/totp/setup", json("POST", { password })),
  totpEnable: (code: string) => coded<{ recovery_codes: string[] }>("/api/account/totp/enable", json("POST", { code })),
  totpDisable: (password: string) => coded<{ ok: true }>("/api/account/totp/disable", json("POST", { password })),
  recoveryCodes: (password: string) => coded<{ recovery_codes: string[] }>("/api/account/recovery-codes", json("POST", { password })),
  forgetDevice: (id: string) => coded<{ ok: true }>(`/api/account/devices/${id}`, { method: "DELETE" }),
  passkeyLoginOptions: () => coded<PublicKeyCredentialRequestOptionsJSON>("/api/auth/passkey/options", { method: "POST" }),
  passkeyLogin: (credential: AuthenticationResponseJSON) => coded<SignIn>("/api/auth/passkey", json("POST", { credential })),
  passkeys: () => call<Passkeys>("/api/account/passkeys"),
  passkeyOptions: (password: string) => coded<PublicKeyCredentialCreationOptionsJSON>("/api/account/passkeys/options", json("POST", { password })),
  addPasskey: (name: string, credential: RegistrationResponseJSON) => coded<{ ok: true }>("/api/account/passkeys", json("POST", { name, credential })),
  removePasskey: (id: string) => coded<{ ok: true }>(`/api/account/passkeys/${id}`, { method: "DELETE" }),
  sessions: () => call<SessionInfo[]>("/api/account/sessions"),
  closeSession: (id: string) => coded<{ ok: true }>(`/api/account/sessions/${id}`, { method: "DELETE" }),
  notifications: (inbox: boolean) => coded<{ inbox: boolean }>("/api/account/notifications", json("PUT", { inbox })),
  policy: () => call<SecurityPolicy>("/api/settings/security"),
  setPolicy: (body: { require_2fa: boolean; trusted_days: number }) => coded<SecurityPolicy>("/api/settings/security", json("PUT", body)),
  users: {
    list: () => call<InstanceAccount[]>("/api/users"),
    create: (body: { username: string; name?: string; email?: string; profile: Profile; password?: string }) =>
      coded<{ user: Me; temporary_password: string | null }>("/api/users", json("POST", body)), // null : invité par e-mail
    update: (id: number, body: { username?: string; name?: string; email?: string; profile?: Profile; password?: string }) =>
      coded<Me>(`/api/users/${id}`, json("PATCH", body)),
    remove: (id: number) => coded<{ ok: true }>(`/api/users/${id}`, { method: "DELETE" }),
    sendLink: (id: number) => coded<Me>(`/api/users/${id}/send-link`, { method: "POST" }),
    resetTwoFactor: (id: number, password: string) => coded<Me>(`/api/users/${id}/reset-2fa`, json("POST", { password })),
  },
};

const MESSAGES: Record<string, string> = {
  invalid_credentials: "Identifiant ou mot de passe incorrect.",
  invalid_code: "Code incorrect ou déjà utilisé : attendez le suivant.",
  second_factor_required: "Un code récent est nécessaire : reconnectez-vous.",
  two_factor_unavailable: "La double authentification n'est pas disponible sur ce serveur.",
  two_factor_already_on: "La double authentification est déjà activée.",
  two_factor_off: "La double authentification n'est pas activée.",
  two_factor_not_started: "Activation à recommencer : le QR code n'est plus valable.",
  two_factor_required: "Cette photothèque rend la double authentification obligatoire.",
  two_factor_missing: "Des comptes n'ont pas encore la double authentification : ils doivent d'abord l'activer dans Mon compte.",
  two_factor_unreadable: "Votre double authentification est illisible sur le serveur : utilisez un code de secours, ou faites-la réinitialiser.",
  password_required: "Votre mot de passe est nécessaire pour nommer un propriétaire ou changer son adresse.",
  cannot_reset_self: "Pour votre propre compte, passez par Mon compte.",
  device_not_found: "Appareil introuvable.",
  passkeys_unavailable: "Les clés d'accès ne sont pas disponibles sur ce serveur.",
  passkey_expired: "Demande expirée : recommencez.",
  invalid_passkey: "Clé d'accès refusée.",
  passkey_known: "Cette clé d'accès est déjà enregistrée.",
  passkey_not_found: "Clé d'accès introuvable.",
  passkey_password_first: "Un mot de passe temporaire est à remplacer : connectez-vous avec lui.",
  too_many_attempts: "Trop de tentatives.",
  password_too_short: "Le mot de passe doit faire au moins 12 caractères.",
  password_too_common: "Ce mot de passe figure dans une liste de mots de passe divulgués : choisissez-en un autre.",
  password_same_as_username: "Le mot de passe ne peut pas être l'identifiant.",
  username_taken: "Cet identifiant existe déjà.",
  email_taken: "Cette adresse e-mail est déjà utilisée par un compte.",
  email_elsewhere:
    "Cette personne a déjà un compte dans une autre photothèque de ce serveur, et un compte n'en ouvre qu'une : faites-lui un partage plutôt qu'une invitation.",
  invalid_email: "Adresse e-mail invalide.",
  invalid_link: "Ce lien a expiré, a déjà servi ou n'est plus valable.",
  invalid_public_url: "Adresse attendue : https://…, sans « ? » ni « # ».",
  smtp_password_required: "Le serveur a changé : saisissez de nouveau le mot de passe.",
  invalid_syncthing_url: "Adresse attendue : http://…, sans « ? » ni « # ».",
  syncthing_key_required: "Saisissez la clé de l'API (à redonner si l'adresse change).",
  no_email: "Aucune adresse e-mail enregistrée.",
  mail_disabled: "L'envoi des e-mails n'est pas réglé sur ce serveur.",
  invalid_username: "Identifiant invalide : 2 à 64 caractères, lettres minuscules, chiffres, . _ @ -",
  invalid_profile: "Rôle invalide.",
  last_owner: "Il faut garder au moins un propriétaire.",
  cannot_delete_self: "Vous ne pouvez pas supprimer votre propre compte.",
  user_not_found: "Compte introuvable.",
  session_not_found: "Session introuvable.",
  instance_disabled: "Cette photothèque est désactivée : voyez avec la personne qui gère le serveur.",
  email_required: "Ce compte n'est pas encore activé : il lui faut une adresse e-mail.",
  instance_not_disabled: "Désactivez l'instance avant de la supprimer.",
  confirmation_required: "Recopiez l'identifiant de l'instance pour confirmer.",
  backup_in_progress: "Une sauvegarde de cette instance est en cours : réessayez plus tard.",
  setup_done: "Un gestionnaire existe déjà : connectez-vous.",
  forbidden: "Action non autorisée pour votre rôle.",
  unauthorized: "Session expirée : reconnectez-vous.",
  cross_site: "Requête refusée (autre site).",
};

const delay = (s: number) => (s < 120 ? `${s} s` : `${Math.ceil(s / 60)} min`);

/** Message lisible d'une erreur d'authentification ; pour 429, précise le délai. */
export function authMessage(e: unknown): string {
  if (e instanceof AuthError) {
    if (e.code === "too_many_attempts") return `Trop de tentatives : réessayez dans ${delay(e.retryAfter ?? 60)}.`;
    return MESSAGES[e.code] ?? e.code;
  }
  return (e as Error).message;
}
