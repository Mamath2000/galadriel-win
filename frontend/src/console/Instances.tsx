import { useCallback, useEffect, useRef, useState } from "react";
import { authMessage } from "../auth/api";
import { useAuth } from "../auth/AuthProvider";
import { SendLink } from "../auth/SendLink";
import { TempPassword } from "../auth/TempPassword";
import { hosting, type InstanceInfo, type Overview, type Owner } from "./api";
import { DeletePanel } from "./DeletePanel";
import { EditForm } from "./EditForm";
import { bytes, count, when } from "../format";
import { InstanceForm } from "./InstanceForm";

type Secret = { username: string; password: string };
const HOLDS = { instances: "instances", inbox: "arrivée", archives: "archives" } as const;

/** Panneau latéral ouvert. */
type Panel = { kind: "create" } | { kind: "edit" | "delete"; id: string };

/** Les instances du serveur : propriétaire, comptes, nombre de photos, occupation (maquette 16, homelab#469). */
export function Instances() {
  const { mail } = useAuth();
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [panel, setPanel] = useState<Panel | null>(null);
  const [secret, setSecret] = useState<Secret | null>(null);
  const [told, setTold] = useState<string | null>(null); // ce qui vient d'être fait

  const load = useCallback(
    (background = false) =>
      hosting.overview(background).then(setData).catch((e) => setError(authMessage(e))),
    [],
  );
  useEffect(() => void load(), [load]);
  // serveur neuf : le formulaire de la première instance s'ouvre de lui-même, une fois
  const offered = useRef(false);
  useEffect(() => {
    if (!data || offered.current) return;
    offered.current = true;
    if (data.instances.length === 0) setPanel({ kind: "create" });
  }, [data]);
  // l'occupation se mesure en tâche de fond sur le serveur : on revient la chercher
  useEffect(() => {
    if (!data?.measuring) return;
    const t = setTimeout(() => void load(true), 2000);
    return () => clearTimeout(t);
  }, [data, load]);

  const act = async (fn: () => Promise<void>) => {
    setError(null);
    setTold(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(authMessage(e));
    }
  };

  const done = (message: string) => {
    setPanel(null);
    setError(null);
    setTold(message);
    void load();
  };
  const chosen = panel && panel.kind !== "create" ? data?.instances.find((x) => x.id === panel.id) : undefined;

  const used = data?.instances.reduce((n, i) => n + (i.size ?? 0), 0) ?? 0;
  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">Console · gestion des instances</div>
          <h1>Instances</h1>
        </div>
        {data && (
          <div className="sub">
            {count(data.instances.length)} {data.instances.length > 1 ? "instances" : "instance"} · {bytes(used)} utilisés ·{" "}
            {data.disks.map((d) => `${bytes(d.free)} libres sur ${bytes(d.total)}${data.disks.length > 1 ? ` (${d.holds.map((h) => HOLDS[h]).join(", ")})` : ""}`).join(" · ")}
          </div>
        )}
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {secret && <TempPassword username={secret.username} password={secret.password} onClose={() => setSecret(null)} />}
      {told && <p className="notice cs-next" role="status">{told}</p>}
      <div className="cs-columns">
        <section className="cs-panel cs-list" aria-label="Liste des instances">
          <div className="cs-panel-head">
            <span>Le gestionnaire voit des tailles et des nombres, jamais les photos.</span>
            <button className="btn primary" onClick={() => setPanel({ kind: "create" })} disabled={panel?.kind === "create"}>Nouvelle instance</button>
          </div>
          <div className="cs-scroll">
            <table className="acc-table cs-table">
              <thead>
                <tr>
                  <th>Instance</th>
                  <th>Propriétaire</th>
                  <th>Comptes</th>
                  <th>Photos</th>
                  <th>Occupation</th>
                  <th>État</th>
                  <th><span className="sr">Actions</span></th>
                </tr>
              </thead>
              <tbody>
                {data?.instances.map((i) => (
                  <Row
                    key={i.id}
                    instance={i}
                    total={data.disks.reduce((n, d) => n + d.total, 0)}
                    mail={mail}
                    onEdit={() => setPanel({ kind: "edit", id: i.id })}
                    onDelete={() => setPanel({ kind: "delete", id: i.id })}
                    onDisable={(disabled) => act(async () => void (await hosting.update(i.id, { disabled })))}
                    onReset={(o) =>
                      act(async () => {
                        await hosting.resetTwoFactor(i.id, o.id);
                        setTold(`Double authentification de ${o.username} réinitialisée : son mot de passe suffit de nouveau, ses sessions sont fermées.`);
                      })
                    }
                    onLink={(o) =>
                      act(async () => {
                        await hosting.sendLink(i.id, o.id);
                        setTold(`${o.activated ? "Lien de connexion envoyé" : "Nouvelle invitation envoyée"} à ${o.email}.`);
                      })
                    }
                  />
                ))}
                {data && data.instances.length === 0 && (
                  <tr><td colSpan={7} className="hint">Aucune instance : créez la première avec son propriétaire.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>
        {chosen && panel?.kind === "edit" && (
          <EditForm key={chosen.id} instance={chosen} onClose={() => setPanel(null)} onSaved={done} />
        )}
        {chosen && panel?.kind === "delete" && (
          <DeletePanel key={chosen.id} instance={chosen} onClose={() => setPanel(null)} onDeleted={done} />
        )}
        {panel?.kind === "create" && (
          <InstanceForm
            mail={mail}
            onClose={() => setPanel(null)}
            onCreated={(created) => {
              setPanel(null);
              setError(null);
              const { owner, temporary_password: password } = created;
              setSecret(password === null ? null : { username: owner.username, password });
              setTold(
                `Instance « ${created.name} » créée. ` +
                  (password === null
                    ? `Une invitation part à ${owner.email} : son propriétaire choisira son mot de passe.`
                    : "Son propriétaire peut se connecter à Galadriel dès maintenant, sans redémarrage."),
              );
              void load();
            }}
          />
        )}
      </div>
    </>
  );
}

interface RowProps {
  instance: InstanceInfo;
  total: number;
  mail: boolean;
  onLink: (owner: Owner) => Promise<void>;
  onReset: (owner: Owner) => Promise<void>;
  onEdit: () => void;
  onDisable: (disabled: boolean) => Promise<void>;
  onDelete: () => void;
}

function Row({ instance: i, total, mail, onLink, onReset, onEdit, onDisable, onDelete }: RowProps) {
  const [confirming, setConfirming] = useState(false); // désactivation à confirmer
  const [resetting, setResetting] = useState<Owner | null>(null); // double authentification à réinitialiser
  const [busy, setBusy] = useState(false);
  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    await fn();
    setBusy(false);
    setConfirming(false);
    setResetting(null);
  };
  // le propriétaire s'est-il déjà connecté ?
  const active = i.owners.some((o) => o.last_login_at);

  return (
    <tr>
      <td>
        <div className="cs-name">
          <span className="cs-initial" aria-hidden="true">{i.name[0]?.toUpperCase()}</span>
          <div>
            <div className="who">{i.name}</div>
            <div className="hint">{i.id} · créée le {when(i.created_at)}</div>
          </div>
        </div>
      </td>
      <td>
        {i.owners.map((o) => (
          <div key={o.id}>
            {o.name || o.username}
            <div className="hint">{[o.name && o.username, o.email].filter(Boolean).join(" · ")}</div>
          </div>
        ))}
        {i.owners.length === 0 && <span className="acc-badge is-warn">Aucun</span>}
      </td>
      <td>{count(i.accounts)}</td>
      <td>{i.photos === null ? <span className="acc-badge is-warn">Base illisible</span> : count(i.photos)}</td>
      <td>
        {i.size === null ? (
          <span className="hint">Mesure en cours…</span>
        ) : (
          <div title={i.measured_at ? `Mesurée le ${when(i.measured_at)}` : undefined}>
            {bytes(i.size)}
            <div className="cs-bar"><span style={{ width: `${Math.min(100, (i.size / total) * 100)}%` }} /></div>
          </div>
        )}
      </td>
      <td>
        {i.disabled ? (
          <span className="acc-badge is-warn">Désactivée</span>
        ) : (
          <span className={`acc-badge ${active ? "cs-ok" : "is-admin"}`}>
            {active ? "Active" : i.owners.some((o) => !o.activated) ? "Invitation en attente" : "Jamais connecté"}
          </span>
        )}
      </td>
      <td className="acts">
        {resetting ? (
          <>
            <span className="hint">Retirer la double authentification de {resetting.username} ? Vérifiez que la demande vient bien de cette personne.</span>
            <button type="button" className="btn small danger" disabled={busy} onClick={() => run(() => onReset(resetting))}>Oui</button>
            <button type="button" className="btn small" onClick={() => setResetting(null)}>Non</button>
          </>
        ) : confirming ? (
          <>
            <span className="hint">Désactiver ? Ses comptes sont déconnectés ; les photos restent.</span>
            <button type="button" className="btn small danger" disabled={busy} onClick={() => run(() => onDisable(true))}>Oui</button>
            <button type="button" className="btn small" onClick={() => setConfirming(false)}>Non</button>
          </>
        ) : (
          <>
            <button type="button" className="btn small" onClick={onEdit}>Modifier</button>
            {i.disabled ? (
              <>
                <button type="button" className="btn small" disabled={busy} onClick={() => run(() => onDisable(false))}>Réactiver</button>
                <button type="button" className="btn small danger" onClick={onDelete}>Supprimer</button>
              </>
            ) : (
              <>
                {i.owners.map((o) => (
                  <SendLink key={o.id} account={o} mail={mail} busy={busy} named={i.owners.length > 1} onSend={() => run(() => onLink(o))} />
                ))}
                {i.owners.filter((o) => o.two_factor).map((o) => (
                  <button key={o.id} type="button" className="btn small" onClick={() => setResetting(o)}>
                    Réinitialiser la double authentification{i.owners.length > 1 ? ` (${o.username})` : ""}
                  </button>
                ))}
                <button type="button" className="btn small" onClick={() => setConfirming(true)}>Désactiver</button>
              </>
            )}
          </>
        )}
      </td>
    </tr>
  );
}
