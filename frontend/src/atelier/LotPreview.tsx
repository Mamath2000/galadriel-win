import { useEffect, useRef, useState } from "react";
import { photos as nPhotos } from "../library/api";
import { atelier, photoTransform, STATE_LABEL, type AtelierPhoto, type LotSummary } from "./api";
import { AtelierVideo, TileImage } from "./Mosaic";

/** Les photos d'un lot avant de le traiter (homelab#502) : miniatures à gauche, la photo choisie à droite. Flèches pour
 * passer de l'une à l'autre ; Échap, × ou un clic à côté ferment. */
export function LotPreview({ lot, action, onClose }: { lot: LotSummary; action: React.ReactNode; onClose: () => void }) {
  const [list, setList] = useState<AtelierPhoto[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [index, setIndex] = useState(0);
  const thumbs = useRef<HTMLDivElement>(null);
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    let live = true;
    atelier.lot(lot.id).then(
      (r) => live && setList(r.photos),
      (e) => live && setError((e as Error).message),
    );
    return () => {
      live = false;
    };
  }, [lot.id]);
  const count = list?.length ?? 0;
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === "Escape") close.current();
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") setIndex((i) => Math.max(0, i - 1));
      else if (e.key === "ArrowRight" || e.key === "ArrowDown") setIndex((i) => Math.max(0, Math.min(count - 1, i + 1)));
      else return;
      e.preventDefault();
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [count]);
  useEffect(() => {
    thumbs.current?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: "nearest" });
  }, [index]);

  const photo = list?.[index];
  return (
    <div className="dialog-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="dialog at-preview" role="dialog" aria-modal="true" aria-labelledby="at-preview-title">
        <div className="tp-head">
          <div>
            <h2 id="at-preview-title">{lot.name}</h2>
            <p className="dialog-sub">
              {nPhotos(lot.total)}
              {photo && ` · ${index + 1} : ${photo.name}, ${STATE_LABEL[photo.state].toLowerCase()}`}
            </p>
          </div>
          <button type="button" className="icon-btn" aria-label="Fermer" autoFocus onClick={onClose}>×</button>
        </div>
        {error && <p className="error">{error}</p>}
        <div className="at-preview-body">
          <div className="at-preview-thumbs" ref={thumbs}>
            {list?.map((p, i) => (
              <button key={p.id} className={`at-thumb${i === index ? " on" : ""}`} aria-label={`Photo ${i + 1}`} aria-current={i === index ? "true" : undefined} onClick={() => setIndex(i)}>
                <TileImage photo={p} />
              </button>
            ))}
          </div>
          <div className="at-preview-view">
            {!list && !error && <span className="at-meta" role="status">Lecture…</span>}
            {photo?.video && <AtelierVideo photo={photo} />}
            {photo && !photo.video && (
              <img
                key={photo.id}
                src={atelier.image(photo.id)}
                alt={photo.name}
                className={photo.rotate % 180 ? "turned" : undefined}
                style={{ transform: photoTransform(photo), filter: photo.bw ? "grayscale(1)" : undefined }}
              />
            )}
          </div>
        </div>
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={onClose}>Fermer</button>
          {action}
        </div>
      </div>
    </div>
  );
}
