import { useEffect, useRef, useState } from "react";

/** Repère « vidéo » sur une vignette (placée en `position: relative`). */
export const VideoMark = () => (
  <i className="video-mark" role="img" aria-label="Vidéo">
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M8 5.5v13l11-6.5z" /></svg>
  </i>
);

/** Lecture d'une vidéo, telle quelle : Galadriel ne la convertit pas, c'est donc l'appareil qui sait ou non la lire
 * (HEVC, AVI, 3GP…). S'il ne sait pas, l'image reste, avec un message et `download` s'il est donné. */
export function VideoPlayer(p: {
  src: string;
  poster: string;
  label: string;
  download?: string | null;
  sealed?: boolean; // partage sans téléchargement : pas de bouton « Télécharger » dans le lecteur
  onReady?: () => void;
}) {
  const [failed, setFailed] = useState(false);
  if (failed)
    return (
      <div className="player" onClick={(e) => e.stopPropagation()}>
        <img src={p.poster} alt={p.label} onLoad={p.onReady} />
        <div className="player-note" role="status">
          Cet appareil ne sait pas lire cette vidéo.
          {p.download && <a className="btn small" href={p.download} download>Télécharger la vidéo</a>}
        </div>
      </div>
    );
  return (
    <div className="player">
      <video
        src={p.src}
        poster={p.poster}
        aria-label={p.label}
        controls
        playsInline
        preload="metadata"
        controlsList={p.sealed ? "nodownload" : undefined}
        onContextMenu={p.sealed ? (e) => e.preventDefault() : undefined}
        onClick={(e) => e.stopPropagation()}
        onLoadedMetadata={(e) => {
          if (!e.currentTarget.videoWidth) setFailed(true); // le son seul est lu : image dans un format inconnu
          p.onReady?.();
        }}
        onError={() => {
          setFailed(true);
          p.onReady?.();
        }}
      />
    </div>
  );
}

/** Vidéo du diaporama : sans commandes, suit la lecture et la pause du diaporama, et prévient à sa fin. */
export function VideoSlide(p: { src: string; poster: string; label: string; playing: boolean; onEnded: () => Promise<boolean>; onFail: () => void }) {
  const video = useRef<HTMLVideoElement>(null);
  const fail = useRef(p.onFail);
  fail.current = p.onFail;
  useEffect(() => {
    const v = video.current;
    if (!v) return;
    if (!p.playing) return v.pause();
    let live = true;
    v.play().catch((e: Error) => {
      // Le navigateur refuse le son sans geste de l'utilisateur : lecture muette.
      if (!live || e.name !== "NotAllowedError") return;
      v.muted = true;
      v.play().catch(() => live && fail.current());
    });
    return () => {
      live = false;
    };
  }, [p.playing]);
  return (
    <video
      ref={video}
      src={p.src}
      poster={p.poster}
      aria-label={p.label}
      playsInline
      onLoadedMetadata={(e) => !e.currentTarget.videoWidth && p.onFail()}
      onError={p.onFail}
      onEnded={async (e) => {
        const v = e.currentTarget;
        // Une seule vidéo en boucle : la suivante est elle-même.
        if ((await p.onEnded()) && v.isConnected && v.ended) void v.play().catch(() => {});
      }}
    />
  );
}
