import { useCallback, useEffect, useState } from "react";
import { photos as nPhotos } from "../library/api";
import { href } from "../router";
import { VideoMark, VideoPlayer } from "../video";
import { atelier, photoTransform, STATE_LABEL, type AtelierPhoto, type Group } from "./api";

const LOT_KEY = "galadriel.atelier.lot";

/** Dernier lot traité (Trier, Retoucher) : la barre des étapes y renvoie depuis les autres écrans. */
export function rememberLot(id: string) {
  try {
    localStorage.setItem(LOT_KEY, id);
  } catch {
    /* stockage indisponible */
  }
}
export function rememberedLot(): string | null {
  try {
    return localStorage.getItem(LOT_KEY);
  } catch {
    return null;
  }
}

/** Un groupe et ses photos, dans l'ordre d'export. */
export function useGroup(id: string, aside = false) {
  const [group, setGroup] = useState<Group | null>(null);
  const [list, setList] = useState<AtelierPhoto[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** Relit le groupe ; rend ses photos. */
  const reload = useCallback(
    () =>
      atelier.group(id, aside).then((r) => {
        setGroup(r.group);
        setList(r.photos);
        return r.photos;
      }),
    [id, aside],
  );
  useEffect(() => {
    reload().catch((e) => setError((e as Error).message));
  }, [reload]);
  /** Remplace une photo de la liste (réponse du serveur ou modification affichée tout de suite). */
  const put = useCallback((id: string, patch: Partial<AtelierPhoto>) => {
    setList((l) => l && l.map((p) => (p.id === id ? { ...p, ...patch } : p)));
  }, []);
  return { group, list, error, setError, put, reload };
}

const SIZE_KEY = "galadriel.atelier.tile";

/** Taille des vignettes des mosaïques (px), gardée dans le navigateur. */
export function useTileSize(): [number, (n: number) => void] {
  const [size, setSize] = useState(() => {
    try {
      return Number(localStorage.getItem(SIZE_KEY)) || 180;
    } catch {
      return 180;
    }
  });
  const set = (n: number) => {
    setSize(n);
    try {
      localStorage.setItem(SIZE_KEY, String(n));
    } catch {
      /* stockage indisponible : la taille n'est pas gardée */
    }
  };
  return [size, set];
}

export function TileSize({ size, onChange }: { size: number; onChange: (n: number) => void }) {
  return (
    <label className="at-size">
      Taille
      <input type="range" min={110} max={340} step={10} value={size} onChange={(e) => onChange(Number(e.target.value))} />
    </label>
  );
}

/** Vignette d'une photo telle qu'elle sera rendue : rotation et noir et blanc appliqués (image entière). */
export function TileImage({ photo }: { photo: AtelierPhoto }) {
  return (
    <>
      <img
        src={atelier.thumb(photo.id, photo.v)}
        alt=""
        loading="lazy"
        decoding="async"
        draggable={false}
        className={photo.rotate % 180 ? "turned" : undefined}
        style={{ transform: photoTransform(photo), filter: photo.bw ? "grayscale(1)" : undefined }}
      />
      {photo.video && <VideoMark />}
    </>
  );
}

/** Vidéo d'un lot, lue telle quelle. */
export const AtelierVideo = ({ photo }: { photo: AtelierPhoto }) => (
  <VideoPlayer key={photo.id} src={atelier.video(photo.id)} poster={atelier.image(photo.id)} label={photo.name} />
);

export const Loupe = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
    <circle cx="10.5" cy="10.5" r="6.5" />
    <path d="M15.5 15.5L21 21" />
  </svg>
);

/** Photos du lot en zone d'attente (homelab#491) : hors de tout groupe, elles ne se voient que dans Groupes. */
export function WaitingNote({ n }: { n: number }) {
  return (
    <>
      {nPhotos(n)} de ce lot en zone d'attente, à reposer dans un groupe : <a className="at-link" href={href({ name: "atelier-group" })}>Groupes</a>
    </>
  );
}

/** Photo agrandie par-dessus la mosaïque : ← → pour naviguer, Échap pour fermer ; `actions` sous l'image. */
export function Lightbox(p: {
  list: AtelierPhoto[];
  index: number;
  onIndex: (i: number) => void;
  onClose: () => void;
  onKey?: (e: KeyboardEvent, photo: AtelierPhoto) => boolean; // vrai si la touche est traitée
  actions?: (photo: AtelierPhoto) => React.ReactNode;
  src?: (photo: AtelierPhoto) => string; // image déjà rendue ; absent : l'original, sens et noir et blanc appliqués ici
}) {
  const photo = p.list[p.index];
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape") p.onClose();
      else if (e.key === "ArrowLeft") p.onIndex(Math.max(0, p.index - 1));
      else if (e.key === "ArrowRight") p.onIndex(Math.min(p.list.length - 1, p.index + 1));
      else if (!(photo && p.onKey?.(e, photo))) return;
      e.preventDefault();
      e.stopPropagation();
    };
    addEventListener("keydown", on, true);
    return () => removeEventListener("keydown", on, true);
  });
  if (!photo) return null;
  return (
    <div className="at-lightbox" role="dialog" aria-modal="true" aria-label={`Photo ${p.index + 1} sur ${p.list.length}`} onClick={p.onClose}>
      <div className="at-lb-head" onClick={(e) => e.stopPropagation()}>
        <span>{photo.name}</span>
        <span className="at-meta">Photo {p.index + 1} sur {p.list.length} · {STATE_LABEL[photo.state]}</span>
        <div className="at-grow" />
        <button className="icon-btn" aria-label="Fermer" onClick={p.onClose}>×</button>
      </div>
      <div className="at-lb-image">
        {photo.video ? (
          <AtelierVideo photo={photo} />
        ) : p.src ? (
          <img src={p.src(photo)} alt="" onClick={(e) => e.stopPropagation()} />
        ) : (
          <img
            src={atelier.image(photo.id)}
            alt=""
            className={photo.rotate % 180 ? "turned" : undefined}
            style={{ transform: photoTransform(photo), filter: photo.bw ? "grayscale(1)" : undefined }}
            onClick={(e) => e.stopPropagation()}
          />
        )}
        <button className="at-nav prev" aria-label="Photo précédente" disabled={p.index === 0} onClick={(e) => { e.stopPropagation(); p.onIndex(p.index - 1); }}>‹</button>
        <button className="at-nav next" aria-label="Photo suivante" disabled={p.index === p.list.length - 1} onClick={(e) => { e.stopPropagation(); p.onIndex(p.index + 1); }}>›</button>
      </div>
      {p.actions && <div className="at-lb-actions" onClick={(e) => e.stopPropagation()}>{p.actions(photo)}</div>}
    </div>
  );
}

/** Résultat recadré en plein écran, le reste de l'application grisé. Échap, clic ailleurs ou × pour fermer. */
export function Result(p: { src: string; name: string; onClose: () => void }) {
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape") p.onClose();
      e.preventDefault(); // les raccourcis de l'écran dessous restent inactifs
      e.stopPropagation();
    };
    addEventListener("keydown", on, true);
    return () => removeEventListener("keydown", on, true);
  });
  return (
    <div className="at-lightbox" role="dialog" aria-modal="true" aria-label="Résultat recadré" onClick={p.onClose}>
      <div className="at-lb-head" onClick={(e) => e.stopPropagation()}>
        <span>{p.name}</span>
        <span className="at-meta">Résultat recadré</span>
        <div className="at-grow" />
        <button className="icon-btn" aria-label="Fermer" autoFocus onClick={p.onClose}>×</button>
      </div>
      <div className="at-lb-image">
        {failed ? <p className="error">Aperçu indisponible.</p> : <img src={p.src} alt="Photo recadrée" onError={() => setFailed(true)} onClick={(e) => e.stopPropagation()} />}
      </div>
    </div>
  );
}
