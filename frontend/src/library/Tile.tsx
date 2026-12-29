import { useState } from "react";
import { VideoMark } from "../video";
import { useSource } from "./source";

/** Case de mosaïque : miniature chargée à la demande, fond neutre si absente (pas encore générée, erreur).
 * `src` : image hors bibliothèque (atelier). Avec `onOpen`, un clic ouvre la photo (visionneuse). */
export function Tile({
  uid,
  src,
  size = 320,
  children,
  onOpen,
  label,
  video,
}: {
  uid?: string;
  src?: string; // image hors bibliothèque (atelier) ; sinon la miniature de `uid`
  size?: 320 | 1280;
  children?: React.ReactNode;
  onOpen?: () => void;
  label?: string;
  video?: boolean;
}) {
  const { client } = useSource();
  const [failed, setFailed] = useState(false);
  return (
    <div className="tile">
      {(src || uid) && !failed && (
        <img src={src ?? client.thumb(uid!, size)} alt="" loading="lazy" decoding="async" onError={() => setFailed(true)} />
      )}
      {video && <VideoMark />}
      {children}
      {onOpen && <button className="tile-open" aria-label={label ?? "Ouvrir la photo"} onClick={onOpen} />}
    </div>
  );
}
