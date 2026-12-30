import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fmt, library, photos } from "../library/api";
import { Tile } from "../library/Tile";
import { href } from "../router";
import { published, shares, type Choices, type Person, type Published, type ScopePreview, type Share } from "./api";
import { SecretLink } from "./SecretLink";
import { LinkReveal } from "./Shares";
import "./shares.css";

/** Créer ou modifier un partage : périmètre (dossiers, tags), nom, personnes, lien secret, options, aperçu. */
export function ShareForm({ id, folder }: { id?: string; folder?: number }) {
  const [choices, setChoices] = useState<Choices | null>(null); // ce que le serveur des partages peut partager
  const [state, setState] = useState<Published | null>(null); // ce qui n'y est pas encore, ou plus à jour
  const [absent, setAbsent] = useState<string | null>(null); // dossier demandé que ce serveur n'a pas
  const [people, setPeople] = useState<Person[]>([]); // ceux d'ici, plus ceux d'ailleurs déjà ajoutés
  const [email, setEmail] = useState("");
  const [finding, setFinding] = useState<string | null>(null); // message de la recherche par adresse
  const [loaded, setLoaded] = useState(false); // sans réponse du serveur des partages, pas de formulaire
  const [existing, setExisting] = useState<Share | null>(null);

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [pickedFolders, setPickedFolders] = useState<number[]>([]);
  const [pickedTags, setPickedTags] = useState<number[]>([]);
  const [users, setUsers] = useState<number[]>([]);
  const [expiresOn, setExpiresOn] = useState("");
  const [active, setActive] = useState(true);
  const [allowDownload, setAllowDownload] = useState(false);
  const [hideGps, setHideGps] = useState(false);
  const [showPeople, setShowPeople] = useState(false);
  const [secretOn, setSecretOn] = useState(false);
  const [password, setPassword] = useState("");
  const [secretExpires, setSecretExpires] = useState("");

  const [preview, setPreview] = useState<ScopePreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [link, setLink] = useState<string | null>(null); // lien secret qui vient d'être créé
  const [done, setDone] = useState(false);

  /** Lit ce que l'on peut partager, et retrouve le dossier demandé (« Partager ce dossier ») s'il ne l'est pas encore. */
  const asked = useRef(folder);
  const readScope = useCallback(async () => {
    const [c, local] = await Promise.all([shares.choices(), library.folders()]);
    const now = await published(c, local);
    setChoices(c);
    setState(now);
    const wanted = local.find((f) => f.id === asked.current);
    if (wanted) {
      const there = now.here(wanted);
      setName((n) => n || wanted.name || "Bibliothèque");
      setAbsent(there ? null : wanted.rel_path);
      if (there) {
        setPickedFolders((all) => (all.includes(there.id) ? all : [...all, there.id]));
        asked.current = undefined;
      }
    }
    return c.people;
  }, []);
  const again = () => {
    setError(null);
    readScope().catch((e) => setError((e as Error).message));
  };

  useEffect(() => {
    Promise.all([readScope(), id !== undefined ? shares.get(id) : Promise.resolve(null)])
      .then(([v, s]) => {
        setPeople([...v, ...(s?.people.filter((p) => !v.some((x) => x.id === p.id)) ?? [])]);
        if (s) {
          setExisting(s);
          setName(s.name);
          setDescription(s.description ?? "");
          setPickedFolders(s.folders.map((x) => x.id));
          setPickedTags(s.tags.map((x) => x.id));
          setUsers(s.people.map((x) => x.id));
          setExpiresOn(s.expires_on ?? "");
          setActive(s.active);
          setAllowDownload(s.allow_download);
          setHideGps(s.hide_gps);
          setShowPeople(s.show_people);
        }
        setLoaded(true);
      })
      .catch((e) => setError((e as Error).message));
  }, [id, readScope]);

  // Aperçu du périmètre, recalculé quand il change.
  useEffect(() => {
    setPreview(null);
    if (pickedFolders.length === 0 && pickedTags.length === 0) return;
    let live = true;
    const t = window.setTimeout(() => {
      shares.preview(pickedFolders, pickedTags).then((p) => live && setPreview(p)).catch((e) => live && setError((e as Error).message));
    }, 250);
    return () => {
      live = false;
      window.clearTimeout(t);
    };
  }, [pickedFolders, pickedTags]);

  /** Quelqu'un d'une autre photothèque (ou d'ici), par son adresse exacte : jamais de liste des comptes du serveur. */
  const addByEmail = async () => {
    const address = email.trim();
    if (!address) return;
    setFinding("Recherche…");
    try {
      const p = await shares.recipient(address);
      setPeople((all) => (all.some((x) => x.id === p.id) ? all : [...all, p]));
      setUsers((u) => (u.includes(p.id) ? u : [...u, p.id]));
      setEmail("");
      setFinding(null);
    } catch (e) {
      const code = (e as Error).message;
      setFinding(
        code === "unknown_recipient"
          ? "Personne n'a de compte avec cette adresse : utilisez le lien secret."
          : code === "owner_sees_all"
            ? "C'est le propriétaire de cette photothèque : il voit déjà tout."
            : code === "too_many_attempts"
              ? "Trop de recherches : réessayez plus tard."
              : code,
      );
    }
  };

  const folders = useMemo(() => choices?.folders ?? [], [choices]);
  const tags = useMemo(() => choices?.tags ?? [], [choices]);
  const missing = state?.missing ?? [];
  const stale = pickedFolders.filter((f) => state?.changed(f));
  const folderById = useMemo(() => new Map(folders.map((f) => [f.id, f])), [folders]);
  const tagById = useMemo(() => new Map(tags.map((t) => [t.id, t])), [tags]);
  const valid = name.trim() !== "" && (pickedFolders.length > 0 || pickedTags.length > 0);

  const pickFolder = (value: string) => {
    if (!value) return;
    const local = value.startsWith("local:") ? Number(value.slice(6)) : null;
    if (local === null) setPickedFolders([...pickedFolders, Number(value)]);
    else {
      asked.current = local; // choisi dès qu'il sera publié (« Actualiser »)
      setAbsent(missing.find((f) => f.id === local)?.rel_path ?? null);
    }
  };

  const save = async () => {
    if (!valid) return;
    setBusy(true);
    setError(null);
    try {
      const body = {
        name,
        description: description.trim() || null,
        folders: pickedFolders,
        tags: pickedTags,
        users,
        expires_on: expiresOn || null,
        active,
        allow_download: allowDownload,
        hide_gps: hideGps,
        show_people: showPeople,
      };
      if (id === undefined) {
        const r = await shares.create({ ...body, secret: secretOn ? { password: password || null, expires_on: secretExpires || null } : null });
        if (r.link) setLink(r.link);
        else location.hash = href({ name: "shares" });
        setDone(true);
      } else {
        await shares.update(id, body);
        location.hash = href({ name: "shares" });
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const secretNow = async (fn: () => Promise<string | null>) => {
    setBusy(true);
    setError(null);
    try {
      const l = await fn();
      if (l) setLink(l);
      if (id !== undefined) setExisting(await shares.get(id));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const flabel = (f: { rel_path: string }) => f.rel_path || "Bibliothèque (entière)";
  if (!loaded)
    return (
      <main className="page shares-page">
        {error ? <p className="error" role="alert">{error} <a href={href({ name: "shares" })}>Retour aux partages</a></p> : <p className="hint">Chargement…</p>}
      </main>
    );
  return (
    <main className="page shares-page">
      <nav className="breadcrumb" aria-label="Fil d'Ariane">
        <a href={href({ name: "shares" })}>Partages</a> <span aria-hidden="true">›</span> <span aria-current="page">{id === undefined ? "Nouveau partage" : existing?.name}</span>
      </nav>
      <div className="page-head"><div><h1>{id === undefined ? "Nouveau partage" : "Modifier le partage"}</h1></div></div>
      {error && <p className="error" role="alert">{error}</p>}
      {link && <LinkReveal link={link} onClose={() => { setLink(null); if (done) location.hash = href({ name: "shares" }); }} />}

      <div className="share-layout">
        <form className="share-form" onSubmit={(e) => { e.preventDefault(); void save(); }}>
          <fieldset>
            <legend>1 · Périmètre</legend>
            <p className="hint">Les photos des dossiers (sous-dossiers compris) <strong>et</strong> celles qui portent l'un des tags. Une photo n'est comptée qu'une fois.</p>
            <div className="scope-chips">
              {pickedFolders.map((fid) => (
                <span key={`f${fid}`} className="scope-chip"><span className="kind">Dossier</span> {folderById.get(fid) ? flabel(folderById.get(fid)!) : fid}
                  <button type="button" aria-label={`Retirer ${folderById.get(fid)?.rel_path ?? fid}`} onClick={() => setPickedFolders(pickedFolders.filter((x) => x !== fid))}>×</button></span>
              ))}
              {pickedTags.map((tid) => (
                <span key={`t${tid}`} className="scope-chip"><span className="kind">Tag</span> {tagById.get(tid)?.name ?? tid}
                  <button type="button" aria-label={`Retirer ${tagById.get(tid)?.name ?? tid}`} onClick={() => setPickedTags(pickedTags.filter((x) => x !== tid))}>×</button></span>
              ))}
              {pickedFolders.length + pickedTags.length === 0 && <span className="hint">Rien pour l'instant : ajoutez un dossier ou un tag.</span>}
            </div>
            <div className="share-fields">
              <label>Ajouter un dossier
                <select value="" onChange={(e) => pickFolder(e.target.value)}>
                  <option value="">Choisir un dossier…</option>
                  {folders.filter((f) => !pickedFolders.includes(f.id)).sort((a, b) => a.rel_path.localeCompare(b.rel_path, "fr")).map((f) => (
                    <option key={f.id} value={f.id}>{flabel(f)} ({fmt(f.total)})</option>
                  ))}
                  {missing.length > 0 && (
                    <optgroup label="Pas encore publiés">
                      {missing.map((f) => <option key={`l${f.id}`} value={`local:${f.id}`}>{flabel(f)} ({fmt(f.total)})</option>)}
                    </optgroup>
                  )}
                </select>
              </label>
              <label>Ajouter un tag
                <select value="" onChange={(e) => e.target.value && setPickedTags([...pickedTags, Number(e.target.value)])}>
                  <option value="">Choisir un tag…</option>
                  {tags.filter((t) => !pickedTags.includes(t.id)).map((t) => (
                    <option key={t.id} value={t.id}>{t.name} ({fmt(t.count)})</option>
                  ))}
                </select>
              </label>
            </div>
            {absent !== null && (
              <div className="share-publish" role="status">
                <span>
                  {missing.some((f) => f.rel_path === absent)
                    ? `« ${absent || "Bibliothèque"} » n'est pas encore publié : le serveur n'a pas ses photos, personne ne pourrait les voir. Publiez-le, puis revenez ici.`
                    : `Le serveur ne montre pas encore « ${absent || "Bibliothèque"} ». S'il vient d'être publié, il est en train de le ranger : actualisez dans un instant.`}
                </span>
                <div className="row">
                  <a className="btn small" href={href({ name: "publish" })}>Publier…</a>
                  <button type="button" className="btn small" onClick={again}>Actualiser</button>
                </div>
              </div>
            )}
            {(stale.length > 0 || (state?.pending && pickedTags.length > 0)) && (
              <div className="share-publish" role="status">
                <span>
                  {stale.length > 0 && `${stale.map((f) => `« ${folderById.get(f) ? flabel(folderById.get(f)!) : f} »`).join(", ")} : modifié ici depuis la dernière publication. `}
                  {state?.pending && pickedTags.length > 0 && "Des changements ne sont pas encore publiés : un tag posé depuis n'est pas sur le serveur. "}
                  Le partage montre ce qui est déjà publié ; publiez pour le mettre à jour.
                </span>
                <div className="row"><a className="btn small" href={href({ name: "publish" })}>Publier…</a></div>
              </div>
            )}
          </fieldset>

          <fieldset>
            <legend>2 · Nom</legend>
            <label>Nom du partage<input value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required /></label>
            <label>Description (vue par les personnes qui reçoivent le partage)
              <textarea rows={2} value={description} onChange={(e) => setDescription(e.target.value)} maxLength={2000} />
            </label>
          </fieldset>

          <fieldset>
            <legend>3 · Qui peut voir</legend>
            <div className="share-people-pick">
              <span className="scope-label">Personnes</span>
              <div className="scope-chips">
                {users.map((uid) => {
                  const u = people.find((v) => v.id === uid);
                  return (
                    <span key={uid} className="scope-chip">{u ? u.name || u.username : `compte ${uid}`}
                      {u?.instance && <span className="kind"> · {u.instance}</span>}
                      <button type="button" aria-label={`Retirer ${u?.username ?? uid}`} onClick={() => setUsers(users.filter((x) => x !== uid))}>×</button></span>
                  );
                })}
                {users.length === 0 && <span className="hint">Personne</span>}
              </div>
              <select aria-label="Ajouter une personne" value="" onChange={(e) => e.target.value && setUsers([...users, Number(e.target.value)])}>
                <option value="">+ ajouter une personne…</option>
                {people.filter((v) => !users.includes(v.id) && !v.instance).map((v) => <option key={v.id} value={v.id}>{v.name || v.username}</option>)}
              </select>
              <div className="share-fields">
                <label>Quelqu'un d'une autre photothèque : son adresse e-mail
                  <input type="email" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="off"
                    onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); void addByEmail(); } }} />
                </label>
                <button type="button" className="btn small" disabled={!email.trim() || finding === "Recherche…"} onClick={() => void addByEmail()}>Ajouter</button>
              </div>
              {finding && <span className="hint" role="status">{finding}</span>}
              <span className="hint">Le partage apparaît dans « Partagés avec moi ».{choices?.mail && " Chacun est prévenu par e-mail s'il a une adresse."} Le propriétaire d'une autre photothèque peut aussi copier les photos chez lui si le téléchargement est autorisé. Pour quelqu'un qui n'a pas de compte, utilisez le lien secret.</span>
            </div>

            {id === undefined ? (
              <div className="share-secret-pick">
                <label className="check"><input type="checkbox" checked={secretOn} onChange={(e) => setSecretOn(e.target.checked)} /> Ajouter un lien secret</label>
                <span className="hint">Pour quelqu'un qui n'a pas de compte. Le lien est long et impossible à deviner ; vous pourrez le réafficher.</span>
                {secretOn && (
                  <div className="share-fields">
                    <label>Mot de passe (facultatif)<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" /></label>
                    <label>Le lien expire le (facultatif)<input type="date" value={secretExpires} onChange={(e) => setSecretExpires(e.target.value)} /></label>
                  </div>
                )}
              </div>
            ) : (
              <div className="share-secret-pick">
                <span className="scope-label">Lien secret</span>
                {existing?.secret.enabled ? (
                  <>
                    <span className="hint">Actif{existing.secret.password ? ", protégé par un mot de passe" : ""}{existing.secret.expires_on ? `, valable jusqu'au ${existing.secret.expires_on}` : ""}.</span>
                    {/* renouvelé : `link` change, et l'ancien lien affiché se referme */}
                    <SecretLink key={link ?? ""} id={id} secret={existing.secret} />
                    <div className="row">
                      <button type="button" className="btn small" disabled={busy} title="Crée un nouveau lien, sans mot de passe ni expiration : l'ancien cesse de marcher" onClick={() => secretNow(() => shares.rotateSecret(id, {}))}>Nouveau lien</button>
                      <button type="button" className="btn small danger" disabled={busy} onClick={() => secretNow(async () => { await shares.dropSecret(id); setLink(null); return null; })}>Supprimer le lien</button>
                    </div>
                  </>
                ) : (
                  <>
                    <span className="hint">Aucun lien secret.</span>
                    <div className="share-fields">
                      <label>Mot de passe (facultatif)<input type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" /></label>
                      <label>Expire le (facultatif)<input type="date" value={secretExpires} onChange={(e) => setSecretExpires(e.target.value)} /></label>
                    </div>
                    <div className="row">
                      <button type="button" className="btn small" disabled={busy} onClick={() => secretNow(() => shares.rotateSecret(id, { password: password || null, expires_on: secretExpires || null }))}>Créer un lien secret</button>
                    </div>
                  </>
                )}
              </div>
            )}
          </fieldset>

          <fieldset>
            <legend>4 · Options</legend>
            <label className="check"><input type="checkbox" checked={allowDownload} onChange={(e) => setAllowDownload(e.target.checked)} />
              <span><strong>Autoriser le téléchargement</strong><span className="hint">Les JPEG en pleine taille ; jamais les RAW ni les originaux.</span></span></label>
            <label className="check"><input type="checkbox" checked={hideGps} onChange={(e) => setHideGps(e.target.checked)} />
              <span><strong>Ne pas montrer le lieu exact</strong><span className="hint">Le nom du lieu reste affiché, mais pas les coordonnées GPS (ni à l'écran, ni dans les fichiers servis).</span></span></label>
            <label className="check"><input type="checkbox" checked={showPeople} onChange={(e) => setShowPeople(e.target.checked)} />
              <span><strong>Montrer le nom des personnes</strong><span className="hint">Décoché : aucun tag de personne à l'écran, dans la recherche ni dans les fichiers servis. Un nom écrit dans un dossier, un nom de fichier, une description ou un tag de thème reste visible.</span></span></label>
            <label className="check"><input type="checkbox" checked={active} onChange={(e) => setActive(e.target.checked)} />
              <span><strong>Partage actif</strong><span className="hint">Décoché : plus personne n'y accède, sans le supprimer.</span></span></label>
            <label className="narrow">Le partage expire le (facultatif)<input type="date" value={expiresOn} onChange={(e) => setExpiresOn(e.target.value)} /></label>
          </fieldset>

          <div className="share-actions">
            <a className="btn" href={href({ name: "shares" })}>Annuler</a>
            <button className="btn primary" type="submit" disabled={!valid || busy || done}>{id === undefined ? "Créer le partage" : "Enregistrer"}</button>
          </div>
        </form>

        <aside className="share-preview" aria-label="Aperçu du périmètre">
          <h2>Ce qui sera partagé</h2>
          {preview ? (
            <>
              <div className="big">{fmt(preview.photos)} <span>{preview.photos > 1 ? "photos" : "photo"}</span></div>
              <div className="share-covers">{preview.cover.map((u) => <Tile key={u} uid={u} />)}</div>
              <dl>
                {preview.first_year !== null && <><dt>de {preview.first_year} à {preview.last_year}</dt><dd /></>}
                <dt>avec un lieu</dt><dd>{fmt(preview.with_place)}</dd>
                <dt>avec des coordonnées GPS</dt><dd>{fmt(preview.with_gps)}</dd>
                <dt>sans date</dt><dd className={preview.undated ? "warn" : ""}>{fmt(preview.undated)}</dd>
              </dl>
              {preview.undated > 0 && <p className="hint">{photos(preview.undated)} sans date : rangées à la fin de la galerie.</p>}
            </>
          ) : (
            <p className="hint">{pickedFolders.length + pickedTags.length ? "Calcul…" : "Choisissez un dossier ou un tag."}</p>
          )}
        </aside>
      </div>
    </main>
  );
}
