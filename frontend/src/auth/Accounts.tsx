import { useCallback, useEffect, useRef, useState } from "react";
import { href } from "../router";
import { auth, AuthError, authMessage, ROLE_LABEL, type InstanceAccount, type Profile } from "./api";
import { useAuth } from "./AuthProvider";
import { PasswordAgain } from "./Security";
import { SendLink } from "./SendLink";
import { TempPassword } from "./TempPassword";

const ROLES: { role: Profile; plural: string; what: string }[] = [
  { role: "reader", plural: "lecteurs", what: "Consulte toutes les photos, lance un diaporama." },
  { role: "operator", plural: "opérateurs", what: "En plus : importe des lots dans l'Atelier, date, tague, édite, range et supprime (corbeille)." },
  { role: "owner", plural: "propriétaires", what: "Tout, y compris les utilisateurs et les partages." },
];
const BADGE: Record<Profile, string> = { owner: "is-admin", operator: "is-operator", reader: "" };

/** « 1 propriétaire, 2 lecteurs ». */
function tally(users: InstanceAccount[]): string {
  return [...ROLES]
    .reverse()
    .map(({ role, plural }) => ({ n: users.filter((u) => u.profile === role).length, role, plural }))
    .filter((x) => x.n > 0)
    .map((x) => `${x.n} ${x.n > 1 ? x.plural : ROLE_LABEL[x.role].toLowerCase()}`)
    .join(", ");
}

/** Identifiant proposé d'après une adresse : `Anne.Martin@exemple.fr` donne `anne.martin`. */
const usernameOf = (email: string) => email.split("@")[0].trim().toLowerCase().replace(/[^a-z0-9._-]/g, "");
const when = (iso: string | null) => (iso ? new Date(iso + "Z").toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : "Jamais");

/** Paramètres › Utilisateurs : les comptes de cette instance et leur rôle (propriétaire ; maquette 20, homelab#460). */
export function Accounts() {
  const { user: me, mail } = useAuth();
  const [users, setUsers] = useState<InstanceAccount[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [elsewhere, setElsewhere] = useState(false); // adresse d'une autre instance : proposer un partage
  const [temp, setTemp] = useState<{ username: string; password: string } | null>(null);
  const [told, setTold] = useState<string | null>(null); // e-mail qui vient d'être demandé
  const [editing, setEditing] = useState<number | null>(null);
  const [confirm, setConfirm] = useState<number | null>(null); // suppression à confirmer
  const [resetting, setResetting] = useState<InstanceAccount | null>(null); // double authentification à réinitialiser
  const [adding, setAdding] = useState(false); // fenêtre d'ajout ouverte
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    auth.users.list().then(setUsers).catch((e) => setError(authMessage(e)));
  }, []);
  useEffect(load, [load]);

  /** Vrai si l'action a abouti. */
  const run = async (fn: () => Promise<void>): Promise<boolean> => {
    setBusy(true);
    setError(null);
    setTold(null);
    setElsewhere(false);
    try {
      await fn();
      load();
      return true;
    } catch (e) {
      setError(authMessage(e));
      setElsewhere(e instanceof AuthError && e.code === "email_elsewhere");
      return false;
    } finally {
      setBusy(false);
    }
  };

  const problem = error && (
    <p className="error" role="alert">
      {error} {elsewhere && <a className="auth-link" href={href({ name: "share-form" })}>Créer un partage</a>}
    </p>
  );
  return (
    <div className="accounts">
      {!adding && problem}
      {temp && <TempPassword {...temp} onClose={() => setTemp(null)} />}
      {told && <p className="notice acc-told" role="status">{told}</p>}
      <section className="acc-list" aria-label="Utilisateurs de l'instance">
        <div className="acc-count acc-bar">
          <span>{users ? `${users.length} utilisateur${users.length > 1 ? "s" : ""} · ${tally(users)}` : "Chargement…"}</span>
          <button type="button" className="btn primary" onClick={() => { setError(null); setAdding(true); }}>Ajouter un utilisateur</button>
        </div>
      <table className="acc-table">
        <thead>
          <tr>
            <th>Utilisateur</th>
            <th>Rôle</th>
            <th>Dernière connexion</th>
            <th>État</th>
            <th><span className="sr">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          {users?.map((u) =>
            editing === u.id ? (
              <EditRow key={u.id} user={u} busy={busy} onCancel={() => setEditing(null)} onSave={(body) => run(async () => {
                await auth.users.update(u.id, body);
                setEditing(null);
              })} />
            ) : (
              <tr key={u.id}>
                <td>
                  <div className="who">{u.name || u.username}</div>
                  {u.name && <div className="hint">{u.username}</div>}
                  {u.email && <div className="hint">{u.email}</div>}
                </td>
                <td><span className={`acc-badge ${BADGE[u.profile]}`}>{ROLE_LABEL[u.profile]}</span></td>
                <td>{when(u.last_login_at)}</td>
                <td>
                  {!u.activated ? <span className="acc-state is-wait">Invitation envoyée</span>
                    : u.must_change_password ? <span className="acc-state is-wait">Mot de passe temporaire</span>
                    : <span className="acc-state is-on">Actif</span>}
                  <div className="hint">Double authentification : {u.two_factor ? "oui" : "non"}</div>
                </td>
                <td className="acts">
                  {confirm === u.id ? (
                    <>
                      <span className="hint">Supprimer ce compte ?</span>
                      <button className="btn small danger" disabled={busy} onClick={() => run(async () => {
                        await auth.users.remove(u.id);
                        setConfirm(null);
                      })}>Oui</button>
                      <button className="btn small" onClick={() => setConfirm(null)}>Non</button>
                    </>
                  ) : (
                    <>
                      <button className="btn small" onClick={() => setEditing(u.id)}>Modifier</button>
                      <SendLink account={u} mail={mail} busy={busy} onSend={() => run(async () => {
                        await auth.users.sendLink(u.id);
                        setTold(`${u.activated ? "Lien de connexion envoyé" : "Nouvelle invitation envoyée"} à ${u.email}.`);
                      })} />
                      {u.id !== me.id && u.two_factor && <button className="btn small" onClick={() => setResetting(u)} title="Téléphone et codes de secours perdus">Réinitialiser la double authentification</button>}
                      {u.id !== me.id && <button className="btn small danger" onClick={() => setConfirm(u.id)}>Supprimer</button>}
                    </>
                  )}
                </td>
              </tr>
            ),
          )}
        </tbody>
      </table>
      </section>
      {resetting && (
        <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && setResetting(null)}>
          <div className="dialog acc-invite" role="dialog" aria-modal="true" aria-labelledby="reset-2fa">
            <h2 id="reset-2fa">Double authentification de {resetting.name || resetting.username}</h2>
            <PasswordAgain
              text="Téléphone et codes de secours perdus : le mot de passe de cette personne suffira de nouveau, ses sessions sont fermées et ses appareils de confiance oubliés. Assurez-vous que la demande vient bien d'elle."
              action="Réinitialiser" danger onCancel={() => setResetting(null)}
              onConfirm={async (password) => {
                await auth.users.resetTwoFactor(resetting.id, password);
                setTold(`Double authentification de ${resetting.username} réinitialisée.`);
                setResetting(null);
                load();
              }}
            />
          </div>
        </div>
      )}
      {adding && (
        <NewUser busy={busy} mail={mail} problem={problem} onClose={() => { setAdding(false); setError(null); }} onCreate={(body) => run(async () => {
          const r = await auth.users.create(body);
          setAdding(false);
          if (r.temporary_password === null) {
            setTemp(null);
            setTold(`Invitation envoyée à ${r.user.email} : le compte ${r.user.username} s'ouvrira quand la personne aura choisi son mot de passe.`);
          } else setTemp({ username: r.user.username, password: r.temporary_password });
        })} />
      )}
    </div>
  );
}

/** Avec la double authentification, le mot de passe est redemandé pour ce qui donnerait la photothèque à quelqu'un d'autre
 * (homelab#419) : nommer un propriétaire, changer l'adresse d'un propriétaire. Le serveur le vérifie. */
function OwnPassword({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  return <input type="password" aria-label="Votre mot de passe" placeholder="Votre mot de passe" value={value} onChange={(e) => onChange(e.target.value)} autoComplete="current-password" required />;
}

/** Fenêtre d'ajout : invitation par e-mail si c'est possible, sinon mot de passe temporaire. */
function NewUser({ busy, mail, problem, onClose, onCreate }: { busy: boolean; mail: boolean; problem: React.ReactNode; onClose: () => void; onCreate: (b: { username: string; name?: string; email?: string; profile: Profile; password?: string }) => Promise<boolean> }) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [typed, setTyped] = useState<string | null>(null); // identifiant choisi à la main ; sinon, d'après l'adresse
  const [profile, setProfile] = useState<Profile>("reader");
  const username = typed ?? usernameOf(email);
  const guarded = !!useAuth().user.two_factor && profile === "owner";
  const [password, setPassword] = useState("");
  const invite = mail && !!email.trim();
  const first = useRef<HTMLInputElement>(null);
  const close = useRef(onClose);
  close.current = () => !busy && onClose();
  useEffect(() => {
    first.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && close.current();
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, []);
  return (
    <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && close.current()}>
    <form
      className="dialog acc-invite"
      role="dialog"
      aria-modal="true"
      aria-labelledby="new-user"
      onSubmit={(e) => {
        e.preventDefault();
        void onCreate({ username, name: name || undefined, email: email || undefined, profile, password: guarded ? password : undefined });
      }}
    >
      <h2 id="new-user">Ajouter un utilisateur</h2>
      <label className="f">E-mail<input ref={first} type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder={mail ? "" : "Facultatif"} autoCapitalize="none" /></label>
      <label className="f">Nom affiché<input value={name} onChange={(e) => setName(e.target.value)} placeholder="Facultatif" /></label>
      <label className="f">
        Identifiant de connexion
        <input value={username} onChange={(e) => setTyped(e.target.value || null)} autoCapitalize="none" required />
      </label>
      <fieldset className="acc-roles">
        <legend>Rôle dans cette instance</legend>
        {ROLES.map(({ role, what }) => (
          <label key={role}>
            <input type="radio" name="role" checked={profile === role} onChange={() => setProfile(role)} />
            <span><strong>{ROLE_LABEL[role]}</strong><span className="hint">{what}</span></span>
          </label>
        ))}
      </fieldset>
      <p className="hint">
        Un compte n'appartient qu'à une photothèque. Quelqu'un qui en a déjà un ailleurs sur ce serveur verra vos photos par un
        partage plutôt que comme utilisateur.
      </p>
      {guarded && <label className="f">Votre mot de passe, pour nommer un propriétaire<OwnPassword value={password} onChange={setPassword} /></label>}
      {problem}
      <div className="dialog-actions">
        <button className="btn" type="button" disabled={busy} onClick={onClose}>Annuler</button>
        <button className="btn primary" type="submit" disabled={busy || !username || (guarded && !password)}>{invite ? "Envoyer l'invitation" : "Créer le compte"}</button>
      </div>
    </form>
    </div>
  );
}

function EditRow({ user, busy, onSave, onCancel }: { user: InstanceAccount; busy: boolean; onSave: (b: { username: string; name: string; email: string; profile: Profile; password?: string }) => void; onCancel: () => void }) {
  const [username, setUsername] = useState(user.username);
  const [name, setName] = useState(user.name ?? "");
  const [email, setEmail] = useState(user.email ?? "");
  const [profile, setProfile] = useState<Profile>(user.profile);
  const [password, setPassword] = useState("");
  const guarded = !!useAuth().user.two_factor
    && (user.profile === "owner" ? email.trim().toLowerCase() !== (user.email ?? "") : profile === "owner");
  return (
    <tr className="editing">
      <td>
        <input aria-label="Identifiant" value={username} onChange={(e) => setUsername(e.target.value)} autoCapitalize="none" />
        <input aria-label="Nom" value={name} onChange={(e) => setName(e.target.value)} placeholder="Nom" />
        <input aria-label="E-mail" type="email" value={email} onChange={(e) => setEmail(e.target.value)} placeholder="E-mail" autoCapitalize="none" />
      </td>
      <td>
        <select className="select" aria-label="Rôle" value={profile} onChange={(e) => setProfile(e.target.value as Profile)}>
          {ROLES.map(({ role }) => <option key={role} value={role}>{ROLE_LABEL[role]}</option>)}
        </select>
        {profile !== user.profile && <div className="hint">Changer de rôle déconnecte ce compte.</div>}
      </td>
      <td colSpan={2}>{guarded && <OwnPassword value={password} onChange={setPassword} />}</td>
      <td className="acts">
        <button className="btn small primary" disabled={busy || (guarded && !password)} onClick={() => onSave({ username, name, email, profile, password: guarded ? password : undefined })}>Enregistrer</button>
        <button className="btn small" onClick={onCancel}>Annuler</button>
      </td>
    </tr>
  );
}
