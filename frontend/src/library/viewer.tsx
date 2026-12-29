import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import { href } from "../router";
import { CATEGORIES, formatDate, library, type PhotoDetail, type PhotoItem, type YearDetail } from "./api";
import { useCanEdit, useStaff } from "../auth/AuthProvider";
import { PhotoEditor } from "./PhotoEditor";
import { MiniMap } from "./MiniMap";
import { useSource } from "./source";
import { TagPicker } from "./TagPicker";
import { useSlideshow } from "./Slideshow";
import { VideoMark, VideoPlayer } from "../video";
import { FacesToggle, PhotoFrames, PhotoPeople, usePhotoFaces } from "../people/PhotoFaces";

/** Liste parcourue par la visionneuse : les photos de l'écran d'où on l'ouvre (une page chargée, plus la suite). */
interface Source {
  items: PhotoItem[];
  more?: () => Promise<PhotoItem[]>; // photos suivantes de la même liste, [] quand il n'y en a plus
}

interface Ctx {
  open: (uid: string, source: Source) => void;
}

const ViewerContext = createContext<Ctx>({ open: () => {} });
export const useViewer = () => useContext(ViewerContext);

const ABBR = ["Jan", "Fév", "Mar", "Avr", "Mai", "Juin", "Juil", "Août", "Sep", "Oct", "Nov", "Déc"];
const SOURCE_LABEL: Record<string, string> = {
  exif: "Lue dans les métadonnées du fichier.",
  path: "Déduite du nom du dossier ou du fichier.",
  manual: "Saisie dans Galadriel.",
  unknown: "Aucune date dans le fichier ni dans le chemin.",
};
const CAT_LABEL = Object.fromEntries(CATEGORIES.map((c) => [c.value, c.label]));

/** `?photo=<uid>` dans l'adresse : la visionneuse est ouverte (retour arrière : fermée, lien partageable). */
function photoParam(): string | null {
  const q = location.hash.split("?")[1] ?? "";
  return new URLSearchParams(q).get("photo");
}

function withPhoto(uid: string | null): string {
  const [path, q = ""] = location.hash.split("?");
  const params = new URLSearchParams(q);
  if (uid) params.set("photo", uid);
  else params.delete("photo");
  const s = params.toString();
  return `${path || "#/"}${s ? `?${s}` : ""}`;
}

export function ViewerProvider({ children, onChanged }: { children: React.ReactNode; onChanged: () => void }) {
  const [uid, setUid] = useState<string | null>(photoParam);
  const [source, setSource] = useState<Source | null>(null);
  const pushed = useRef(false); // ouverte depuis l'appli : fermer = revenir en arrière
  const changed = useRef(false);

  useEffect(() => {
    const on = () => setUid(photoParam());
    addEventListener("hashchange", on);
    addEventListener("popstate", on);
    return () => {
      removeEventListener("hashchange", on);
      removeEventListener("popstate", on);
    };
  }, []);

  useEffect(() => {
    if (!uid && changed.current) {
      changed.current = false;
      onChanged();
    }
  }, [uid, onChanged]);

  const open = useCallback((next: string, src: Source) => {
    setSource(src);
    history.pushState(null, "", withPhoto(next));
    pushed.current = true;
    setUid(next);
  }, []);

  const show = useCallback((next: string) => {
    history.replaceState(null, "", withPhoto(next));
    setUid(next);
  }, []);

  const close = useCallback(() => {
    if (pushed.current) {
      pushed.current = false;
      history.back();
    } else {
      history.replaceState(null, "", withPhoto(null));
      setUid(null);
    }
  }, []);

  const ctx = useMemo(() => ({ open }), [open]);
  return (
    <ViewerContext.Provider value={ctx}>
      {children}
      {uid && <Viewer uid={uid} source={source} onShow={show} onClose={close} onChanged={() => (changed.current = true)} />}
    </ViewerContext.Provider>
  );
}

function Viewer(p: { uid: string; source: Source | null; onShow: (uid: string) => void; onClose: () => void; onChanged: () => void }) {
  const { client, share } = useSource();
  const slideshow = useSlideshow();
  const mayEdit = useCanEdit();
  const canEdit = mayEdit && !share; // lecteur, serveur (homelab#509) ou partage : ni modification ni historique
  const staff = useStaff() && !share; // opérateur ou propriétaire, même sur le serveur : présentation, fichiers d'origine
  const swipe = useRef<{ x: number; y: number } | null>(null);
  const [list, setList] = useState<PhotoItem[]>(p.source?.items ?? []);
  const [ended, setEnded] = useState(!p.source?.more);
  const [detail, setDetail] = useState<PhotoDetail | null>(null);
  const [year, setYear] = useState<YearDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tagging, setTagging] = useState(false);
  const [editing, setEditing] = useState(false); // éditeur de photo (rotation, miroir, métadonnées)
  const [rev, setRev] = useState(0); // incrémenté à chaque enregistrement de l'éditeur : recharge l'image
  const [busy, setBusy] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const moreRef = useRef(p.source?.more);
  const listRef = useRef(list);
  const pendingMore = useRef<Promise<PhotoItem[]> | null>(null);
  listRef.current = list;

  const loadMore = useCallback(async (): Promise<PhotoItem[]> => {
    if (pendingMore.current) return pendingMore.current;
    const more = moreRef.current;
    if (!more) return [];
    const request = (async () => {
      const items = await more();
      if (!items.length) {
        setEnded(true);
        return [];
      }
      const existing = new Set(listRef.current.map((item) => item.uid));
      const added = items.filter((item) => !existing.has(item.uid));
      if (added.length) {
        const updated = [...listRef.current, ...added];
        listRef.current = updated;
        setList(updated);
      }
      return added;
    })();
    pendingMore.current = request;
    try {
      return await request;
    } finally {
      if (pendingMore.current === request) pendingMore.current = null;
    }
  }, []);

  const reload = useCallback(() => {
    return client
      .photo(p.uid)
      .then((d) => {
        setDetail(d);
        setError(null);
        return d;
      })
      .catch((e) => {
        setError((e as Error).message);
        return null;
      });
  }, [p.uid, client]);

  useEffect(() => {
    setLoaded(false);
    reload();
  }, [reload]);

  // Lien direct (sans écran d'origine) : on parcourt le dossier de la photo, par date.
  useEffect(() => {
    if (list.length || !detail) return;
    let cursor: string | null = null;
    let done = false;
    moreRef.current = async () => {
      if (done) return [];
      const page = await client.photos({ folder: detail.folder.id }, cursor, 200);
      cursor = page.next;
      done = !page.next;
      return page.items;
    };
    moreRef.current().then((items) => {
      listRef.current = items;
      setList(items);
      setEnded(false);
    });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.folder.id]);

  const img = useRef<HTMLImageElement>(null);
  const index = list.findIndex((i) => i.uid === p.uid);
  const video = list[index]?.video ?? (detail?.uid === p.uid && detail.video);
  const faces = usePhotoFaces(canEdit && !video ? p.uid : null, rev, () => {
    p.onChanged();
    void reload();
  });

  // Fin de liste chargée : on demande la suite à l'écran d'origine.
  useEffect(() => {
    if (ended || index < 0 || index < list.length - 3 || !moreRef.current) return;
    let live = true;
    void loadMore().catch((e) => live && setError((e as Error).message));
    return () => {
      live = false;
    };
  }, [index, list.length, ended, loadMore]);

  const y = detail?.taken_at ? new Date(detail.taken_at).getFullYear() : null;
  useEffect(() => {
    if (y === null) return setYear(null);
    client.year(y).then(setYear).catch(() => setYear(null));
  }, [y, client]);

  const prev = index > 0 ? list[index - 1] : undefined;
  const next = index >= 0 && index < list.length - 1 ? list[index + 1] : undefined;

  // Images voisines préchargées.
  useEffect(() => {
    for (const n of [prev, next]) if (n) new Image().src = client.image(n.uid);
  }, [prev, next, client]);

  const toggleFavorite = useCallback(async () => {
    if (!detail || !canEdit) return;
    await library.favorite(detail.uid, !detail.favorite);
    p.onChanged();
    reload();
  }, [detail, p, reload, canEdit]);

  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (slideshow.active) return;
      const el = e.target as HTMLElement;
      if (tagging || editing || el.closest("input, textarea, select")) return;
      if (e.key === "ArrowLeft" && prev) p.onShow(prev.uid);
      else if (e.key === "ArrowRight" && next) p.onShow(next.uid);
      else if (e.key === "Escape") p.onClose();
      else if (e.key.toLowerCase() === "f") toggleFavorite();
      else return;
      e.preventDefault();
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [prev, next, p, tagging, editing, toggleFavorite, slideshow.active]);

  useEffect(() => {
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = prevOverflow;
    };
  }, []);

  const tag = async (add: { name: string; category: PhotoDetail["tags"][number]["category"] }[], remove: typeof add = []) => {
    setBusy(true);
    try {
      const r = await library.applyTags({ uids: [p.uid] }, add, remove);
      if (r.failed.length) setError(r.failed[0].error);
      setTagging(false);
      p.onChanged();
      await reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const imageSrc = rev ? `${client.image(p.uid)}${client.image(p.uid).includes("?") ? "&" : "?"}v=${rev}` : client.image(p.uid);
  const strip = index >= 0 ? list.slice(Math.max(0, index - 7), index + 8) : [];
  const month = detail?.taken_at && detail.precision && detail.precision !== "year" ? new Date(detail.taken_at).getMonth() : null;
  const max = Math.max(1, ...(year?.months.map((m) => m.count) ?? []));
  const item: PhotoItem | null = detail && { ...detail, folder_id: detail.folder.id, folder: detail.folder.name };
  const when = item ? formatDate(item) : "";
  const position = index >= 0 ? `${index + 1} sur ${list.length}${ended ? "" : "+"}` : "";

  return (
    <div className="viewer" role="dialog" aria-modal="true" aria-label="Visionneuse">
      <section className="vw-stage">
        <header className="vw-head">
          <button className="btn" onClick={p.onClose}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M15 6l-6 6 6 6" />
            </svg>
            Retour
          </button>
          <div className="vw-title">
            <span className="t">{detail?.folder.name || share?.name || "Bibliothèque"}</span>
            <span className="s">{[when, position].filter(Boolean).join(" · ")}</span>
          </div>
          <div className="vw-actions">
            {detail && list.some((item) => item.uid === p.uid) && (staff || share) && (
              <button
                className="btn"
                onClick={() =>
                  slideshow.startFromViewer(
                    detail.folder.id,
                    detail.folder.name || share?.name || "Bibliothèque",
                    p.uid,
                    list,
                    moreRef.current ? loadMore : null,
                  )
                }
              >
                Présentation
              </button>
            )}
            {share?.download && (
              <a className="btn primary" href={share.download(p.uid)} download>
                Télécharger
              </a>
            )}
            {share?.copy && <CopyPhoto key={p.uid} uid={p.uid} copy={share.copy} />}
            {canEdit && (
            <>
            {!video && <FacesToggle faces={faces} />}
            <button className={`icon-btn ${detail?.favorite ? "fav" : ""}`} aria-pressed={!!detail?.favorite} aria-label={detail?.favorite ? "Retirer des favoris (F)" : "Ajouter aux favoris (F)"} onClick={toggleFavorite} disabled={!detail}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill={detail?.favorite ? "currentColor" : "none"} stroke="currentColor" strokeWidth="2" strokeLinejoin="round" aria-hidden="true">
                <path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.8-5.2 2.8 1-5.8-4.3-4.1 5.9-.9z" />
              </svg>
            </button>
            <button className="btn-edit" aria-label={video ? "Modifier la vidéo : date, lieu…" : "Modifier la photo : rotation, miroir, date, lieu…"} title={video ? "Modifier la vidéo" : "Modifier la photo"} onClick={() => setEditing(true)} disabled={!detail || busy}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M4 20h4L19 9l-4-4L4 16z" />
                <path d="M13.5 6.5l4 4" />
              </svg>
              Modifier
            </button>
            <button className="icon-btn" aria-label="Ajouter un tag" onClick={() => setTagging(true)} disabled={!detail || busy}>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M3 12V4h8l10 10-8 8z" />
                <circle cx="7.5" cy="8.5" r="1.2" />
              </svg>
            </button>
            <a className="icon-btn" aria-label="Télécharger l'original" href={library.original(p.uid)} download>
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M12 4v11M7 11l5 5 5-5M5 20h14" />
              </svg>
            </a>
            </>
            )}
          </div>
        </header>

        <div
          className="vw-image"
          onTouchStart={(e) => {
            swipe.current = e.touches.length === 1 ? { x: e.touches[0].clientX, y: e.touches[0].clientY } : null;
            // barre du lecteur vidéo : on avance dans la vidéo, on ne change pas de photo
            if (e.target instanceof HTMLVideoElement && e.touches[0].clientY > e.target.getBoundingClientRect().bottom - 90) swipe.current = null;
          }}
          onTouchEnd={(e) => {
            // balayage horizontal : photo suivante (vers la gauche) ou précédente
            const from = swipe.current;
            swipe.current = null;
            if (!from) return;
            const dx = e.changedTouches[0].clientX - from.x;
            const dy = e.changedTouches[0].clientY - from.y;
            if (Math.abs(dx) < 50 || Math.abs(dx) < 1.5 * Math.abs(dy)) return;
            const to = dx < 0 ? next : prev;
            if (to) p.onShow(to.uid);
          }}
        >
          {!loaded && <span className="vw-loading">Chargement…</span>}
          {video && !slideshow.active ? (
            <VideoPlayer
              key={p.uid}
              src={client.video(p.uid)}
              poster={imageSrc}
              label={detail?.description ?? detail?.file_name ?? "Vidéo"}
              download={share ? share.download?.(p.uid) : staff ? library.original(p.uid) : null}
              sealed={!!share && !share.download}
              onReady={() => setLoaded(true)}
            />
          ) : (
            <img key={p.uid} ref={img} src={imageSrc} alt={detail?.description ?? detail?.file_name ?? ""} onLoad={() => setLoaded(true)} style={{ opacity: loaded ? 1 : 0 }} />
          )}
          {canEdit && !video && <PhotoFrames img={img} ready={loaded} faces={faces} />}
          {prev && (
            <button className="vw-nav prev" aria-label="Photo précédente (←)" onClick={() => p.onShow(prev.uid)}>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M15 6l-6 6 6 6" />
              </svg>
            </button>
          )}
          {next && (
            <button className="vw-nav next" aria-label="Photo suivante (→)" onClick={() => p.onShow(next.uid)}>
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                <path d="M9 6l6 6-6 6" />
              </svg>
            </button>
          )}
        </div>

        <div className="vw-strip">
          {strip.map((s) => (
            <button key={s.uid} className={`vw-thumb ${s.uid === p.uid ? "on" : ""}`} aria-label={`Photo ${list.indexOf(s) + 1}, ${formatDate(s)}`} aria-current={s.uid === p.uid ? "true" : undefined} onClick={() => p.onShow(s.uid)}>
              <img src={client.thumb(s.uid)} alt="" loading="lazy" />
              {s.video && <VideoMark />}
            </button>
          ))}
        </div>

        <div className="vw-frise">
          <span className="y">{y ?? "Sans date"}</span>
          <div className="bars" role="img" aria-label={y ? `Position dans l'année : ${when}` : "Photo sans date"}>
            {ABBR.map((a, i) => {
              const n = year?.months[i]?.count ?? 0;
              return (
                <div key={a} className={`m ${i === month ? "on" : ""}`}>
                  <div className="bar" style={{ height: n ? Math.max(3, Math.round((n / max) * 22)) : 2 }} />
                  <div className="abbr">{a}</div>
                </div>
              );
            })}
          </div>
          <span className="d">{y && month === null ? `${when} · mois inconnu` : when}</span>
        </div>
      </section>

      <aside className="vw-info" aria-label="Informations sur la photo">
        <h2>Informations</h2>
        {error && <p className="error" role="alert">{error}</p>}
        {detail && (
          <>
            <div className="vw-block">
              <span className="lbl">Date</span>
              <div className="vw-date">{when}</div>
              <div className="hint">
                {SOURCE_LABEL[detail.date_source] ?? ""}
                {detail.precision === "year" && " Précision : l'année."}
                {detail.precision === "month" && " Précision : le mois."}
              </div>
            </div>

            <div className="vw-block">
              <span className="lbl">Lieu</span>
              <div className={detail.place ? "vw-val" : "vw-val muted"}>{detail.place || "Non renseigné"}</div>
              {share?.hideGps ? (
                <span className="hint">Lieu exact non communiqué.</span>
              ) : detail.lat !== null && detail.lon !== null ? (
                <>
                  <MiniMap lat={detail.lat} lon={detail.lon} />
                  <span className="hint">GPS {detail.lat.toFixed(5)}, {detail.lon.toFixed(5)}</span>
                </>
              ) : (
                <span className="hint">Pas de coordonnées GPS.</span>
              )}
            </div>

            {detail.description && (
              <div className="vw-block">
                <span className="lbl">Description</span>
                <div className="vw-val vw-desc">{detail.description}</div>
              </div>
            )}

            <div className="vw-block">
              <span className="lbl">Tags</span>
              <div className="vw-chips">
                {detail.tags.map((t) => (
                  <span key={t.id} className="tag" title={CAT_LABEL[t.category]}>
                    {share ? (
                      t.name
                    ) : (
                      <a href={href({ name: "tag", id: t.id })} onClick={p.onClose}>
                        {t.name}
                      </a>
                    )}
                  </span>
                ))}
                {!detail.tags.length && <span className="muted">Aucun tag</span>}
              </div>
            </div>

            {canEdit && !video && <PhotoPeople faces={faces} />}

            {!share && (
              <div className="vw-block">
                <span className="lbl">Dans les albums (d'après les tags)</span>
                <div className="vw-chips">
                  {detail.albums.length ? detail.albums.map((a) => <span key={a.id} className="album">{a.name}</span>) : <span className="muted">Aucun album</span>}
                </div>
              </div>
            )}

            <dl className="vw-file">
              <dt>Fichier</dt>
              <dd>
                {staff ? (
                  <a href={library.original(detail.uid)} download>
                    {detail.file_name}
                  </a>
                ) : (
                  detail.file_name
                )}
              </dd>
              {detail.width && detail.height && (
                <>
                  <dt>Taille</dt>
                  <dd>
                    {detail.width} × {detail.height} · {(detail.size / 1048576).toFixed(1).replace(".", ",")} Mo
                  </dd>
                </>
              )}
              {!share && (
                <>
                  <dt>Original</dt>
                  <dd>
                    {detail.raw_path ? (
                      staff ? (
                        <a href={library.original(detail.uid, true)} download>
                          RAW conservé ({detail.raw_path.split("/").pop()})
                        </a>
                      ) : (
                        "RAW conservé"
                      )
                    ) : (
                      "Pas de RAW"
                    )}
                  </dd>
                  <dt>Dossier</dt>
                  <dd>
                    <a href={href({ name: "folder", id: detail.folder.id })} onClick={p.onClose}>
                      {detail.folder.rel_path || "Bibliothèque"}
                    </a>
                  </dd>
                  {canEdit && (
                    <>
                      <dt>Historique</dt>
                      <dd>
                        <a href={href({ name: "history", photo: detail.uid })} onClick={p.onClose}>
                          Modifications de cette photo
                        </a>
                      </dd>
                    </>
                  )}
                </>
              )}
            </dl>
          </>
        )}
      </aside>

      {editing && detail && (
        <PhotoEditor
          detail={detail}
          src={imageSrc}
          onClose={() => setEditing(false)}
          onSaved={(d) => {
            setDetail(d);
            setRev((v) => v + 1);
            setEditing(false);
            p.onChanged();
          }}
        />
      )}
      {tagging && detail && (
        <TagPicker busy={busy} target="Pour cette photo" current={detail.tags} onClose={() => setTagging(false)} onSubmit={(add, remove) => tag(add, remove)} />
      )}
    </div>
  );
}

/** Partage (homelab#461) : copie de la photo dans la boîte d'arrivée de sa propre photothèque. */
function CopyPhoto({ uid, copy }: { uid: string; copy: (uids: string[]) => Promise<{ lot: string; photos: number }> }) {
  const [state, setState] = useState<"idle" | "busy" | "done" | "error">("idle");
  const [message, setMessage] = useState("");
  const run = async () => {
    setState("busy");
    try {
      const r = await copy([uid]);
      setState("done");
      setMessage(`Copiée dans votre boîte d'arrivée : lot « ${r.lot} ».`);
    } catch (e) {
      setState("error");
      setMessage((e as Error).message);
    }
  };
  return (
    <button
      className="btn"
      onClick={() => void run()}
      disabled={state === "busy" || state === "done"}
      title={message || "Une copie, à ranger depuis l'Atelier de votre photothèque"}
    >
      {state === "busy" ? "Copie…" : state === "done" ? "Copiée" : state === "error" ? "Copie impossible" : "Copier chez moi"}
    </button>
  );
}
