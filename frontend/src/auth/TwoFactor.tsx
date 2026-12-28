import { useEffect, useState } from "react";
import { QrCode } from "../settings/QrCode";
import { auth, AuthError, authMessage, type SignedIn, type TotpSetup } from "./api";
import { Brand } from "./Brand";
import { copyText } from "./clipboard";

/** Écrans de la double authentification (homelab#419) pendant la connexion : code, activation obligatoire, appareil de
 * confiance ; et les deux morceaux repris par « Mon compte » : le QR code avec son premier code, les codes de secours. */

const expired = (e: unknown) => e instanceof AuthError && e.code === "unauthorized";

function Card({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <div className="auth-screen">
      <div className="auth-card">
        <div className="auth-brand"><Brand size={26} /></div>
        <h1>{title}</h1>
        {children}
      </div>
    </div>
  );
}

/** Champ du code et son bouton. `recovery` : accepte aussi un code de secours. */
export function CodeForm({ label, action, recovery, onCode }: { label: string; action: string; recovery?: boolean; onCode: (code: string) => Promise<void> }) {
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await onCode(code);
    } catch (err) {
      setError(authMessage(err));
      setCode("");
      setBusy(false);
    }
  };
  return (
    <form className="auth-form" onSubmit={submit}>
      <label>
        {label}
        <input className="tf-code" value={code} onChange={(e) => setCode(e.target.value)} autoComplete="one-time-code" inputMode={recovery ? "text" : "numeric"}
          autoCapitalize="characters" spellCheck={false} maxLength={20} autoFocus required />
        {recovery && <span className="hint">Six chiffres. Sans votre téléphone : l'un de vos codes de secours, qui ne sert qu'une fois.</span>}
      </label>
      {error && <p className="error" role="alert">{error}</p>}
      <div>
        <button className="btn primary" type="submit" disabled={busy || code.trim().length < 6}>{busy ? "Vérification…" : action}</button>
      </div>
    </form>
  );
}

/** QR code à lire avec l'application d'authentification, secret en texte, puis premier code. */
export function TotpEnroll({ setup, onCode }: { setup: TotpSetup; onCode: (code: string) => Promise<void> }) {
  return (
    <div className="tf-enroll">
      <div className="tf-qr"><QrCode value={setup.uri} label="QR code à lire avec votre application d'authentification" /></div>
      <div className="tf-steps">
        <p className="ph-text">1. Lisez ce QR code avec une application d'authentification (Google Authenticator, Aegis, 2FAS, gestionnaire de mots de passe…).</p>
        <p className="hint">Sur ce téléphone, ou sans appareil photo, saisissez cette clé : <code className="tf-secret">{setup.secret.replace(/(.{4})/g, "$1 ").trim()}</code></p>
        <CodeForm label="2. Code affiché par l'application" action="Activer" onCode={onCode} />
      </div>
    </div>
  );
}

/** Les dix codes de secours, montrés une seule fois. */
export function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone: () => void }) {
  const [copied, setCopied] = useState<string | null>(null);
  const copy = () => copyText(codes.join("\n")).then(() => setCopied("Copiés"), () => setCopied("Copie impossible : à recopier"));
  return (
    <div className="temp-pw" role="status">
      <strong>Vos codes de secours</strong>
      <div className="hint">
        Ils ne seront plus jamais affichés. Chacun remplace une fois le code de votre téléphone, s'il est perdu : gardez-les ailleurs
        que dessus, imprimés ou dans un gestionnaire de mots de passe.
      </div>
      <ul className="tf-codes">{codes.map((c) => <li key={c}><code>{c}</code></li>)}</ul>
      <div className="row">
        <button type="button" className="btn small" onClick={copy}>{copied ?? "Copier"}</button>
        <button type="button" className="btn small primary" onClick={onDone}>Je les ai notés</button>
      </div>
    </div>
  );
}

interface StepProps {
  /** Connexion complète. */
  onDone: (user: SignedIn) => void;
  /** Abandon, ou session en attente expirée : retour à la connexion. */
  onCancel: () => void;
}

/** Deuxième étape de la connexion : le code. */
export function TotpStep({ onDone, onCancel }: StepProps) {
  return (
    <Card title="Votre code">
      <p className="hint">Ouvrez votre application d'authentification et saisissez le code de Galadriel.</p>
      <CodeForm label="Code" action="Se connecter" recovery onCode={async (code) => {
        try {
          onDone(await auth.totp(code));
        } catch (e) {
          if (expired(e)) onCancel();
          throw e;
        }
      }} />
      <button className="auth-link" type="button" onClick={onCancel}>Revenir à la connexion</button>
    </Card>
  );
}

/** Double authentification obligatoire : à activer avant d'entrer. */
export function EnrollStep({ onDone, onCancel }: StepProps) {
  const [setup, setSetup] = useState<TotpSetup | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [entered, setEntered] = useState<{ user: SignedIn; codes: string[] } | null>(null);
  useEffect(() => {
    auth.enrollSetup().then(setSetup).catch((e) => (expired(e) ? onCancel() : setError(authMessage(e))));
    // une seule fois : chaque appel change le secret
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  return (
    <Card title="Double authentification">
      {entered ? (
        <RecoveryCodes codes={entered.codes} onDone={() => onDone(entered.user)} />
      ) : (
        <>
          <p className="hint">Cette photothèque la demande à tous ses comptes : en plus du mot de passe, un code donné par votre téléphone.</p>
          {error && <p className="error" role="alert">{error}</p>}
          {setup && <TotpEnroll setup={setup} onCode={async (code) => {
            const { recovery_codes: codes, ...user } = await auth.enrollEnable(code);
            setEntered({ user, codes });
          }} />}
          <button className="auth-link" type="button" onClick={onCancel}>Revenir à la connexion</button>
        </>
      )}
    </Card>
  );
}

/** Juste après une connexion par code : ne plus le demander sur cet appareil pendant quelques jours. */
export function TrustQuestion({ onDone }: { onDone: () => void }) {
  const [days, setDays] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    auth.security().then((s) => setDays(s.trusted_days)).catch(onDone);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  if (days === null) return <div className="auth-screen" role="status">Chargement…</div>;
  return (
    <Card title="Faire confiance à cet appareil ?">
      <p className="hint">
        Le code n'y sera plus demandé pendant {days} jour{days > 1 ? "s" : ""} ; le mot de passe, si. À réserver à un appareil qui
        n'est qu'à vous. Vous pourrez changer d'avis dans Mon compte.
      </p>
      <button className="btn primary wide" type="button" disabled={busy} onClick={() => {
        setBusy(true);
        auth.trust().catch(() => undefined).finally(onDone); // un échec ne coûte qu'un code la prochaine fois
      }}>Oui, c'est mon appareil</button>
      <button className="btn wide" type="button" disabled={busy} onClick={onDone}>Non</button>
    </Card>
  );
}
