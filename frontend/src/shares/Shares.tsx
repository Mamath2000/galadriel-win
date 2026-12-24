import { useCallback, useEffect, useState } from "react";
import { fmt, photos } from "../library/api";
import { href } from "../router";
import { linkOf, shares, STATUS_LABEL, type Share, type ShareStatus } from "./api";
import "./shares.css";

const FILTERS: { value: ShareStatus | "all"; label: string }[] = [
  { value: "all", label: "Tous" },
  { value: "active", label: "Actifs" },
  { value: "expired", label: "Expirés" },
  { value: "disabled", label: "Désactivés" },
];

const when = (iso: string | null) =>
  iso ? new Date(iso + "Z").toLocaleString("fr-FR", { dateStyle: "short", timeStyle: "short" }) : "jamais";

/** Copie dans le presse-papiers ; repli sur execCommand en contexte non sécurisé (http). */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    const area = document.createElement("textarea");
    area.value = text;
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

/** Le lien secret n'est montré qu'une fois : on ne le garde nulle part. */
export function LinkReveal({ token, onClose }: { token: string; onClose: () => void }) {
  const [copied, setCopied] = useState<"ok" | "failed" | null>(null);
  const link = linkOf(token);
  return (
    <div className="share-link" role="status">
      <strong>Lien secret</strong>
      <code>{link}</code>
      <span className="hint">
        Il n'est affiché qu'une seule fois : copiez-le maintenant. Pour en obtenir un autre, créez un nouveau lien (l'ancien cesse de marcher).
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

/** Partages en cours (propriétaire) : périmètre, accès, dernier accès, expiration, statut ; modifier, désactiver, révoquer. */
export function Shares() {
  const [list, setList] = useState<Share[] | null>(null);
  const [filter, setFilter] = useState<ShareStatus | "all">("all");
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [link, setLink] = useState<{ id: string; token: string } | null>(null);

  const load = useCallback(() => {
    shares.list().then(setList).catch((e) => setError((e as Error).message));
  }, []);
  useEffect(load, [load]);

  const run = async (fn: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
      load();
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
        <a className="btn primary" href={href({ name: "share-form" })}>Nouveau partage</a>
      </div>
      {error && <p className="error" role="alert">{error}</p>}
      {link && <LinkReveal token={link.token} onClose={() => setLink(null)} />}

      <div className="share-filters" role="group" aria-label="Filtrer par statut">
        {FILTERS.map((f) => (
          <button key={f.value} className={`share-filter${filter === f.value ? " on" : ""}`} aria-pressed={filter === f.value} onClick={() => setFilter(f.value)}>
            {f.label} <span>{count(f.value)}</span>
          </button>
        ))}
      </div>

      {list && shown.length === 0 && (
        <div className="notice">
          {list.length === 0 ? "Aucun partage. Créez-en un, ou partagez un dossier depuis Dossiers › Dossier ▾." : "Aucun partage dans cet état."}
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
                  <span key={`f${f.id}`} className="scope-chip plain"><span className="kind">Dossier</span> {f.rel_path || "Archives"} <span className="n">{fmt(f.count)}</span></span>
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
            </div>
            <div className="share-last">
              <span>{s.last_access_at ? when(s.last_access_at) : "jamais"}</span>
              <span className="hint">{s.expires_on ? `expire le ${s.expires_on}` : "sans expiration"}</span>
            </div>
            <div className="share-acts">
              {confirm === s.id ? (
                <>
                  <span className="hint">Révoquer ? L'accès est coupé tout de suite.</span>
                  <button className="btn small danger" disabled={busy} onClick={() => run(async () => { await shares.remove(s.id); setConfirm(null); })}>Oui</button>
                  <button className="btn small" onClick={() => setConfirm(null)}>Non</button>
                </>
              ) : (
                <>
                  <a className="btn small" href={href({ name: "shared", id: s.id })}>Voir la galerie</a>
                  <a className="btn small" href={href({ name: "share-form", id: s.id })}>Modifier</a>
                  <button className="btn small" disabled={busy} onClick={() => run(async () => { await shares.update(s.id, { active: !s.active }); })}>
                    {s.active ? "Désactiver" : "Activer"}
                  </button>
                  <button className="btn small" disabled={busy} title="Crée un nouveau lien : l'ancien cesse de marcher" onClick={() => run(async () => { setLink({ id: s.id, token: (await shares.rotateSecret(s.id, {})).link_token }); })}>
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
