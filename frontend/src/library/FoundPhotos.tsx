import { useState } from "react";
import { fmt, type FoundPhoto, type PhotoItem } from "./api";
import { ops } from "./ops";
import { Tile } from "./Tile";
import { useViewer } from "./viewer";
import "./ops.css";

const FIRST = 24; // vignettes montrées avant « Tout afficher »

const base = (rel: string) => rel.split("/").pop() ?? rel;
const parent = (rel: string) => rel.split("/").slice(0, -1).join("/") || "Bibliothèque";
/** Ce que la visionneuse attend d'une liste ; elle lit le reste (date, lieu…) elle-même. */
export const item = (p: FoundPhoto): PhotoItem => ({
  uid: p.uid, name: base(p.rel), taken_at: null, precision: null, width: null, height: null, folder_id: 0, folder: parent(p.rel),
});

/** Photos nommées par un rapport (scan, publication, corbeille), avec leurs miniatures. Celles de la bibliothèque
 * s'ouvrent dans la visionneuse ; celles qui n'y sont plus (`trash`) prennent leur miniature dans la corbeille. */
export function FoundPhotos({ list, total, caption }: { list: FoundPhoto[]; total?: number; caption?: (p: FoundPhoto) => string }) {
  const viewer = useViewer();
  const [all, setAll] = useState(false);
  const live = list.filter((p) => p.trash === undefined);
  const shown = all ? list : list.slice(0, FIRST);
  const count = total ?? list.length;
  return (
    <>
      <ul className="found">
        {shown.map((p) => (
          <li key={`${p.trash ?? ""}-${p.rel}`} title={p.from ? `${p.from} → ${p.rel}` : p.rel}>
            {p.trash === undefined ? (
              <Tile uid={p.uid} label={`Ouvrir la photo ${p.rel}`} onOpen={() => viewer.open(p.uid, { items: live.map(item) })} />
            ) : p.trash === null ? (
              <Tile>
                <span className="found-none">sans miniature</span>
              </Tile>
            ) : (
              <Tile src={ops.trashThumb(p.trash, p.uid)} />
            )}
            <span className="found-name">{base(p.rel)}</span>
            <span className="found-folder">{caption ? caption(p) : parent(p.rel)}</span>
          </li>
        ))}
      </ul>
      {!all && list.length > FIRST && (
        <button type="button" className="btn small found-more" onClick={() => setAll(true)}>
          Tout afficher ({fmt(list.length)})
        </button>
      )}
      {count > list.length && (all || list.length <= FIRST) && (
        <p className="muted small">
          Les {fmt(list.length)} premières seulement, sur {fmt(count)}.
        </p>
      )}
    </>
  );
}
