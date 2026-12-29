import { createContext, useCallback, useContext, useEffect, useMemo, useState } from "react";
import { hostSignIn, inHost } from "../library/hostWindow";
import { auth, type AuthStatus, type Me } from "./api";
import { Brand } from "./Brand";
import { PASSWORD_CHANGE, UNAUTHORIZED } from "./http";
import { Login } from "./Login";
import { PasswordForm } from "./PasswordForm";
import { EnrollStep, TotpStep, TrustQuestion } from "./TwoFactor";
import "./auth.css";

interface Ctx {
  user: Me;
  /** Peut modifier la bibliothèque et faire l'atelier : opérateur ou propriétaire, et seulement dans GalWin (`editor`).
   * Le serveur vérifie chaque requête : l'interface ne fait que masquer. */
  canEdit: boolean;
  /** Opérateur ou propriétaire, même sur le serveur : présentation, fichiers d'origine, téléphone. */
  staff: boolean;
  /** Moteur local de GalWin (homelab#509) ; le serveur n'est qu'un visualiseur : ni atelier, ni modification. */
  editor: boolean;
  /** Propriétaire de l'instance : en plus, les utilisateurs et les partages. */
  isOwner: boolean;
  /** Nom de l'instance ; aucun dans la console. */
  instance: string | null;
  /** Des e-mails peuvent partir du serveur : invitation, lien de mot de passe. */
  mail: boolean;
  /** Version de Galadriel installée sur le serveur. */
  version: string | null;
  logout: () => Promise<void>;
}

const AuthContext = createContext<Ctx | null>(null);

export function useAuth(): Ctx {
  const c = useContext(AuthContext);
  if (!c) throw new Error("useAuth hors de AuthGate");
  return c;
}

/** Droit de modifier, y compris hors de `AuthGate` (galerie ouverte par un lien secret) : alors non. */
export function useCanEdit(): boolean {
  return useContext(AuthContext)?.canEdit ?? false;
}

/** Opérateur ou propriétaire (même sur le serveur), hors de `AuthGate` : non. */
export function useStaff(): boolean {
  return useContext(AuthContext)?.staff ?? false;
}

type Phase =
  | { name: "loading" }
  | { name: "stuck" } // GalWin n'a pas pu ouvrir la session de son propriétaire local
  | { name: "step"; step: "totp" | "enroll" } // mot de passe donné, second facteur attendu (homelab#419)
  | { name: "out"; status: AuthStatus | null } | { name: "in"; user: Me; instance: string | null; mail: boolean; editor: boolean; version: string | null };

const NO_ACCOUNTS =
  "Ce serveur n'a encore aucune photothèque. La première, avec son propriétaire, est créée par le gestionnaire du serveur, depuis la console de gestion des instances.";

interface GateProps {
  children: React.ReactNode;
  badge?: string;
  noAccounts?: React.ReactNode;
  /** Écran de premier démarrage, à la place de la connexion tant qu'aucun compte n'existe (console). */
  setup?: (done: () => void) => React.ReactNode;
}

/** Porte de l'application (et de la console, avec son badge) : connexion, mot de passe temporaire à remplacer, puis
 * l'application selon le rôle. */
export function AuthGate({ children, badge, noAccounts = NO_ACCOUNTS, setup }: GateProps) {
  const [phase, setPhase] = useState<Phase>({ name: "loading" });
  // connexion par code à l'instant : proposer de faire confiance à l'appareil, une fois le mot de passe temporaire remplacé
  const [trust, setTrust] = useState(false);

  const refresh = useCallback(async () => {
    try {
      let s = await auth.status();
      // GalWin : pas d'écran de connexion, la session du propriétaire local s'ouvre seule
      if (!s.authenticated && inHost()) {
        const creds = await hostSignIn();
        if (creds) {
          await auth.login(creds.username, creds.password).catch(() => undefined);
          s = await auth.status();
        }
        if (!s.authenticated) {
          setPhase({ name: "stuck" });
          return;
        }
      }
      if (s.step === "totp" || s.step === "enroll") {
        setPhase({ name: "step", step: s.step });
        return;
      }
      setPhase(s.authenticated && s.user ? { name: "in", user: s.user, instance: s.instance, mail: s.mail, editor: !!s.editor, version: s.version ?? null } : { name: "out", status: s });
    } catch {
      setPhase({ name: "out", status: null });
    }
  }, []);

  useEffect(() => {
    void refresh();
    // session expirée : GalWin la rouvre seul, ailleurs l'écran de connexion revient
    const out = () => (inHost() ? void refresh() : setPhase((p) => (p.name === "in" ? { name: "out", status: null } : p)));
    const pwd = () => void refresh();
    addEventListener(UNAUTHORIZED, out);
    addEventListener(PASSWORD_CHANGE, pwd);
    return () => {
      removeEventListener(UNAUTHORIZED, out);
      removeEventListener(PASSWORD_CHANGE, pwd);
    };
  }, [refresh]);

  const logout = useCallback(async () => {
    await auth.logout().catch(() => undefined);
    location.hash = "";
    setTrust(false);
    await refresh();
  }, [refresh]);

  const value = useMemo<Ctx | null>(
    () => {
      if (phase.name !== "in") return null;
      const { user, instance, mail, editor, version } = phase;
      const isOwner = user.profile === "owner";
      const staff = isOwner || user.profile === "operator";
      return { user, isOwner, staff, editor, canEdit: editor && staff, instance, mail, version, logout };
    },
    [phase, logout],
  );

  if (phase.name === "loading") return <div className="auth-screen" role="status">Chargement…</div>;
  if (phase.name === "stuck")
    return (
      <div className="auth-screen" role="alert" style={{ flexDirection: "column", gap: 12 }}>
        <p>GalWin n'arrive pas à ouvrir la photothèque de ce PC.</p>
        <button className="btn" onClick={() => void refresh()}>Réessayer</button>
      </div>
    );
  if (phase.name === "out" && setup && phase.status?.no_accounts) return <>{setup(refresh)}</>;
  if (phase.name === "out") return <Login status={phase.status} onLogin={refresh} badge={badge} noAccounts={noAccounts} />;
  if (phase.name === "step") {
    const Step = phase.step === "totp" ? TotpStep : EnrollStep;
    return <Step onCancel={() => void logout()} onDone={() => {
      setTrust(true);
      void refresh();
    }} />;
  }
  const user = phase.user;
  if (trust && !user.must_change_password) return <TrustQuestion onDone={() => setTrust(false)} />;
  return (
    <AuthContext.Provider value={value}>
      {user.must_change_password ? (
        <Simple title="Choisissez votre mot de passe" badge={badge} onLogout={logout}>
          <p className="sub">Vous êtes connecté avec un mot de passe temporaire : choisissez le vôtre avant de continuer.</p>
          <PasswordForm forced onDone={refresh} />
        </Simple>
      ) : (
        children
      )}
    </AuthContext.Provider>
  );
}

/** Écran réduit (sans la navigation de l'application) : mot de passe temporaire. */
function Simple({ title, badge, onLogout, children }: { title: string; badge?: string; onLogout: () => void; children: React.ReactNode }) {
  return (
    <div className="shell">
      <header className="topbar">
        <span className="brand">
          <Brand badge={badge} />
        </span>
        <span style={{ flex: 1 }} />
        <button className="btn" onClick={onLogout}>Déconnexion</button>
      </header>
      <main className="page auth-page">
        <div className="page-head">
          <div>
            <h1>{title}</h1>
          </div>
        </div>
        {children}
      </main>
    </div>
  );
}
