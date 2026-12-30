import { useCallback, useEffect, useState } from "react";
import { fmt, photos } from "../library/api";
import { href } from "../router";
import { shares, STATUS_LABEL, type Share, type ShareStatus } from "./api";
import { copyText } from "./copy";
import { SecretLink } from "./SecretLink";
import "./shares.css";

const FILTERS: { value: ShareStatus | "all"; label: string }[] = [
  { value: "all", label: "Tous" },
  { value: "active", label: "Actifs" },
  { value: "expired", label: "Expirés" },
  { value: "disabled", label: "Désactivés" },
];

const when = (iso: string | null) =>
  iso ? new Date(iso + "Z").toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : "jamais";

/** Le lien secret qui vient d'être créé, à copier tout de suite ou à retrouver plus tard (`SecretLink`). */
export function LinkReveal({ link, onClose }: { link: string; onClose: () => void }) {
  const [copied, setCopied] = useState<"ok" | "failed" | null>(null);
  return (
    <div className="share-link" role="status">
      <strong>Lien secret</strong>
      <code>{link}</code>
      <span className="hint">
        Vous pourrez le retrouver dans la liste des partages : « Afficher le lien ». Un nouveau lien, lui, fait cesser de marcher celui-ci.
      </span>
      <div className="row">
        <button className="btn small" onClick={async () => setCopied((await copyText(link)) ? "ok" : "failed")}>
          {copied === "ok" ? "Copié" : copied === "failed" ? "Copie impossible : à recopier" : "Copier"}
        </button>
        <button className="btn small" onClick={onClose}>Fermer</button>
      </div>
    </div>
  );
}

/** Partages d'avant homelab#519, enregistrés sur ce PC au lieu du serveur : signalés, puis retirés sur demande. */
function Stranded({ list, busy, onRemove }: { list: Share[]; busy: boolean; onRemove: () => void }) {
  return (
    <section className="share-link" aria-label="Partages à refaire">
      <strong>{list.length > 1 ? `${list.length} anciens partages n'ont jamais marché` : "Un ancien partage n'a jamais marché"}</strong>
      <span className="hint">
        Les partages se font maintenant sur le serveur. Ceux d'avant n'existent que sur ce PC : leur lien ne s'ouvre nulle part ailleurs et
        personne ne les a reçus. Refaites ceux qui servent encore avec « Nouveau partage », puis retirez les anciens. Les photos ne changent pas.
      </span>
      <ul className="share-stranded">
        {list.map((s) => (
          <li key={s.id}>
            {s.name} <span className="hint">{[...s.folders.map((f) => f.rel_path || "Bibliothèque"), ...s.tags.map((t) => t.name)].join(" · ")}</span>
          </li>
        ))}
      </ul>
      <div className="row">
        <button className="btn small" disabled={busy} onClick={onRemove}>Retirer de ce PC</button>
      </div>
    </section>
  );
}

/** Partages en cours (propriétaire) : périmètre, accès, dernier accès, expiration, statut ; modifier, désactiver, révoquer. */
export function Shares() {
  const [list, setList] = useState<Share[] | null>(null);
  const [gallery, setGallery] = useState<{ of: (id: string) => string; outside: boolean }>();
  const [stranded, setStranded] = useState<Share[]>([]);
  const [filter, setFilter] = useState<ShareStatus | "all">("all");
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [link, setLink] = useState<{ id: string; link: string } | null>(null);
  const [rev, setRev] = useState(0); // après chaque action : un lien affiché peut avoir changé, il se referme

  const load = useCallback(async () => {
    shares.stranded().then(setStranded).catch(() => {}); // ils se relisent à la prochaine ouverture
    await shares
      .list()
      .then((r) => {
        setList(r.list);
        setGallery({ of: r.gallery, outside: r.outside });
      })
      .catch((e) => {
        setList(null); // serveur injoignable : rien à montrer ni à modifier
        setError((e as Error).message);
      });
  }, []);
  useEffect(() => void load(), [load]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      setRev((n) => n + 1);
      await load();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const count = (v: ShareStatus | "all") => (list ?? []).filter((s) => v === "all" || s.status === v).length;
  const shown = (list ?? []).filter((s) => filter === "all" || s.status === filter);

  return (
    <main className="page shares-page">
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>Partages</h1>
          <div className="sub">
            Ce que vous avez ouvert à d'autres : un partage = des dossiers et / ou des tags, vus en lecture seule.
          </div>
        </div>
        {list ? (
          <a className="btn primary" href={href({ name: "share-form" })}>Nouveau partage</a>
        ) : (
          <button className="btn primary" disabled>Nouveau partage</button>
        )}
      </div>
      {error && (
        <p className="error" role="alert">
          {error} {!list && <button className="btn small" disabled={busy} onClick={() => run(async () => {})}>Réessayer</button>}
        </p>
      )}
      {link && <LinkReveal link={link.link} onClose={() => setLink(null)} />}
      {stranded.length > 0 && <Stranded list={stranded} busy={busy} onRemove={() => run(async () => { for (const s of stranded) await shares.removeStranded(s.id); })} />}

      <div className="share-filters" role="group" aria-label="Filtrer par statut">
        {FILTERS.map((f) => (
          <button key={f.value} className={`share-filter${filter === f.value ? " on" : ""}`} aria-pressed={filter === f.value} onClick={() => setFilter(f.value)}>
            {f.label} <span>{count(f.value)}</span>
          </button>
        ))}
        <button className="btn small share-refresh" disabled={busy} title="Relire la liste des partages" onClick={() => run(async () => {})}>
          <span aria-hidden="true">↻</span> Actualiser
        </button>
      </div>

      {list && shown.length === 0 && (
        <div className="notice">
          {list.length === 0 ? "Aucun partage. Créez-en un, ou ouvrez un dossier (Dossiers), puis « Partager ce dossier »." : "Aucun partage dans cet état."}
        </div>
      )}
      <ul className="share-list">
        {shown.map((s) => (
          <li key={s.id} className={`share-row is-${s.status}`}>
            <div className="share-main">
              <div className="share-title">
                <a href={href({ name: "share-form", id: s.id })}>{s.name}</a>
                <span className={`share-status is-${s.status}`}>{STATUS_LABEL[s.status]}</span>
              </div>
              {s.description && <div className="hint">{s.description}</div>}
              <div className="hint">
                {photos(s.photos)} · {s.allow_download ? "téléchargement autorisé" : "téléchargement refusé"} ·{" "}
                {s.hide_gps ? "lieu exact masqué" : "lieu exact visible"} · {s.show_people ? "noms visibles" : "noms masqués"}
              </div>
              <div className="share-chips">
                {s.folders.map((f) => (
                  <span key={`f${f.id}`} className="scope-chip plain"><span className="kind">Dossier</span> {f.rel_path || "Bibliothèque"} <span className="n">{fmt(f.count)}</span></span>
                ))}
                {s.tags.map((t) => (
                  <span key={`t${t.id}`} className="scope-chip plain"><span className="kind">Tag</span> {t.name} <span className="n">{fmt(t.count)}</span></span>
                ))}
              </div>
            </div>
            <div className="share-access">
              <div className="share-people">
                {s.people.map((p) => (
                  <span key={p.id} className="share-person"><span className="avatar" aria-hidden="true">{(p.name || p.username)[0].toUpperCase()}</span>{p.name || p.username}{p.instance && <span className="hint"> · {p.instance}</span>}</span>
                ))}
                {s.people.length === 0 && !s.secret.enabled && <span className="hint">Personne : aucun accès ouvert</span>}
              </div>
              {s.secret.enabled && (
                <span className="share-secret">Lien secret{s.secret.password ? " · mot de passe" : ""}{s.secret.expires_on ? ` · jusqu'au ${s.secret.expires_on}` : ""}</span>
              )}
              <SecretLink key={rev} id={s.id} secret={s.secret} />
            </div>
            <div className="share-last">
              <span>{s.last_access_at ? when(s.last_access_at) : "jamais"}</span>
              <span className="hint">{s.expires_on ? `expire le ${s.expires_on}` : "sans expiration"}</span>
            </div>
            <div className="share-acts">
              {confirm === s.id ? (
                <>
                  <span className="hint">Révoquer ? L'accès est coupé tout de suite.</span>
                  <button className="btn small danger" disabled={busy} onClick={() => run(async () => { await shares.remove(s.id); setConfirm(null); if (link?.id === s.id) setLink(null); })}>Oui</button>
                  <button className="btn small" onClick={() => setConfirm(null)}>Non</button>
                </>
              ) : (
                <>
                  {gallery && <a className="btn small" href={gallery.of(s.id)} target={gallery.outside ? "_blank" : undefined} rel="noreferrer" title={gallery.outside ? "S'ouvre dans votre navigateur, sur le serveur : connectez-vous avec votre compte de propriétaire" : undefined}>Voir la galerie</a>}
                  <a className="btn small" href={href({ name: "share-form", id: s.id })}>Modifier</a>
                  <button className="btn small" disabled={busy} onClick={() => run(async () => { await shares.update(s.id, { active: !s.active }); })}>
                    {s.active ? "Désactiver" : "Activer"}
                  </button>
                  <button className="btn small" disabled={busy} title="Crée un nouveau lien, sans mot de passe ni expiration : l'ancien cesse de marcher" onClick={() => run(async () => { setLink({ id: s.id, link: await shares.rotateSecret(s.id, {}) }); })}>
                    Nouveau lien
                  </button>
                  <button className="btn small danger" onClick={() => setConfirm(s.id)}>Révoquer</button>
                </>
              )}
            </div>
          </li>
        ))}
      </ul>
      <p className="hint share-foot">
        Chaque création, modification, révocation et chaque accès sont inscrits à l'audit. Les photos ne sont jamais copiées ni déplacées.
      </p>
    </main>
  );
}
