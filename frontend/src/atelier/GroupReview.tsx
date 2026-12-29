import { useCallback, useEffect, useState } from "react";
import { href } from "../router";
import { atelier, formatGroupDate, groupLine, isDone, STATE_LABEL, type AtelierPhoto, type Group } from "./api";
import "./atelier.css";
import { GroupEdit } from "./GroupEdit";
import { AtelierVideo, TileImage } from "./Mosaic";
import { ResetDialog } from "./ResetDialog";
import { Steps } from "./Steps";

/** Numéro du fichier de la photo `i` : la numérotation part de `first` (elle continue dans un dossier existant). */
const num = (i: number, n: number, first = 1) => String(first + i).padStart(Math.max(3, String(first + n - 1).length), "0");
/** Extension du fichier exporté : une vidéo garde la sienne. */
const ext = (p?: AtelierPhoto) => (p?.video ? p.files.find((f) => !/\.(json|xmp)$/i.test(f))?.match(/\.[^.]+$/)?.[0].toLowerCase() : ".jpg") ?? ".jpg";

/** Atelier, étape 4 : un groupe en détail — l'ordre de ses photos (glisser-déposer, Alt+← →), qui donne les numéros des
 * fichiers. Le groupe se modifie ici comme dans Groupes ; les valeurs propres à une photo, dans Retoucher. */
export function GroupReview({ id }: { id: string }) {
  const [group, setGroup] = useState<Group | null>(null);
  const [list, setList] = useState<AtelierPhoto[]>([]);
  const [all, setAll] = useState<Group[]>([]); // pour Précédent / Suivant
  const [cur, setCur] = useState<string | null>(null);
  const [drag, setDrag] = useState<number | null>(null);
  const [over, setOver] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [editing, setEditing] = useState(false);
  const [resetting, setResetting] = useState<{ busy: boolean; error: string | null } | null>(null);
  const [version, setVersion] = useState(0);

  const reload = useCallback(async () => {
    try {
      const [g, pl] = await Promise.all([atelier.group(id), atelier.plan()]);
      setGroup(g.group);
      setList(g.photos);
      setAll(pl.groups.filter(isDone));
      setCur((c) => (c && g.photos.some((p) => p.id === c) ? c : g.photos[0]?.id ?? null));
      setVersion((v) => v + 1);
    } catch (e) {
      setError((e as Error).message);
    }
  }, [id]);
  useEffect(() => {
    void reload();
  }, [reload]);

  // Nouvel ordre affiché tout de suite, puis enregistré ; en cas de refus, l'ordre du serveur revient.
  const order = async (next: AtelierPhoto[]) => {
    setList(next);
    setBusy(true);
    setError(null);
    try {
      setGroup(await atelier.reorder(id, next.map((p) => p.id)));
    } catch (e) {
      setError((e as Error).message);
      await reload();
    }
    setBusy(false);
  };
  const move = (from: number, to: number) => {
    if (from === to || from < 0 || to < 0 || to >= list.length) return;
    const next = list.slice();
    const [x] = next.splice(from, 1);
    next.splice(to, 0, x);
    void order(next);
  };

  const idx = list.findIndex((p) => p.id === cur);
  const photo = idx >= 0 ? list[idx] : null;

  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement;
      if (t.closest("input, textarea, select, .dialog") || idx < 0) return;
      if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
      e.preventDefault();
      const to = e.key === "ArrowLeft" ? idx - 1 : idx + 1;
      if (e.altKey) move(idx, to);
      else if (list[to]) setCur(list[to].id);
    };
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  });

  const reset = async () => {
    setResetting({ busy: true, error: null });
    try {
      await atelier.resetGroup(id);
      location.hash = href(list[0] ? { name: "atelier-lot", id: list[0].lot, group: id } : { name: "atelier" });
    } catch (e) {
      setResetting({ busy: false, error: (e as Error).message });
    }
  };

  if (error && !group) return <><Steps current="group" /><main className="page"><p className="error">{error}</p></main></>;
  if (!group) return <Steps current="group" />;

  const pos = all.findIndex((g) => g.id === id);
  const prev = all[pos - 1];
  const next = pos >= 0 ? all[pos + 1] : undefined;
  const n = list.length;
  const v = photo?.values;

  return (
    <>
      <Steps current="group" version={version} />
      <div className="at-split">
        <main className="at-left" aria-label="Photos du groupe">
          <div className="at-row">
            <a className="btn small" href={href({ name: "atelier-group" })}>← Groupes</a>
            {pos >= 0 && <span className="at-meta">Groupe {pos + 1} sur {all.length}</span>}
            <div className="at-grow" />
            {prev && <a className="btn small" href={href({ name: "atelier-review", id: prev.id })}>← Précédent</a>}
            {next && <a className="btn small" href={href({ name: "atelier-review", id: next.id })}>Suivant →</a>}
          </div>

          <section className="at-gvalid" aria-label={group.name}>
            {editing ? (
              <GroupEdit
                group={group}
                busy={busy}
                onCancel={() => setEditing(false)}
                onReset={() => setResetting({ busy: false, error: null })}
                onSave={async (body) => {
                  await atelier.editGroup(id, body);
                  await reload();
                  setEditing(false);
                }}
              />
            ) : (
              <div className="at-gvalid-head">
                <div className="at-grow">
                  <h2>{group.label ?? group.name}</h2>
                  <span className="at-gvalid-line">{groupLine(group)}</span>
                  <span className="at-meta at-paths">
                    {group.path ? <span>Dossier <code>{group.path}/</code></span> : <span>Pas encore de dossier : {group.blocked.join(" ; ")}.</span>}
                    {group.path && n > 0 && (
                      <span>
                        Fichiers <code>{group.name} - {num(0, n, group.first)}{ext(list[0])}</code>{n > 1 && <> à <code>- {num(n - 1, n, group.first)}{ext(list[n - 1])}</code></>}
                      </span>
                    )}
                    {group.lots > 1 && <span>Photos de {group.lots} lots</span>}
                  </span>
                  {group.path && group.blocked.map((b) => <span key={b} className="at-warn">Pas exportable : {b}.</span>)}
                  {group.exists && <span className="at-warn">Ce dossier existe déjà dans la bibliothèque : la numérotation y continue à partir de {num(0, n, group.first)}.</span>}
                  {group.missing.length > 0 && <span className="error">Absentes de l'atelier (fichiers retirés à la main) : {group.missing.join(", ")}.</span>}
                </div>
                {isDone(group) && <button className="btn small" disabled={busy} onClick={() => setEditing(true)}>Modifier</button>}
              </div>
            )}
          </section>
          {error && <p className="error">{error}</p>}

          <div className="at-row">
            <span className="at-meta">Glissez une photo pour changer sa place (ou Alt+← →). L'ordre donne les numéros des fichiers.</span>
            <div className="at-grow" />
            <button className="btn small" disabled={busy || n < 2} onClick={() => order(list.slice().sort((a, b) => a.lot_name.localeCompare(b.lot_name) || a.name.localeCompare(b.name)))}>
              Trier par nom d'origine
            </button>
            <button className="btn small" disabled={busy || n < 2} onClick={() => order(list.slice().reverse())}>Inverser</button>
          </div>

          <div className="at-order" role="listbox" aria-label="Ordre des photos du groupe">
            {list.map((p, i) => (
              // div et non button : Firefox ne fait pas glisser un bouton.
              <div
                key={p.id}
                role="option"
                tabIndex={p.id === cur || (!cur && i === 0) ? 0 : -1}
                aria-selected={p.id === cur}
                aria-label={`Position ${i + 1}, ${p.name}`}
                className={`at-tile${p.id === cur ? " on" : ""}${over === i && drag !== null && drag !== i ? " drop" : ""}${drag === i ? " dragging" : ""}`}
                draggable
                onClick={() => setCur(p.id)}
                onDragStart={(e) => {
                  e.dataTransfer.effectAllowed = "move";
                  e.dataTransfer.setData("text/plain", String(i));
                  setDrag(i);
                }}
                onDragOver={(e) => {
                  e.preventDefault();
                  if (over !== i) setOver(i);
                }}
                onDrop={(e) => {
                  e.preventDefault();
                  if (drag !== null) move(drag, i);
                  setDrag(null);
                  setOver(null);
                }}
                onDragEnd={() => {
                  setDrag(null);
                  setOver(null);
                }}
              >
                <TileImage photo={p} />
                <span className="at-num">{num(i, n, group.first)}</span>
                {(p.date || p.place || p.inherited) && (
                  <span className="at-own">{p.date || p.place ? "valeurs propres" : "ancien groupe"}</span>
                )}
                {p.state !== "checked" && <span className="at-own warn">{STATE_LABEL[p.state].toLowerCase()}</span>}
              </div>
            ))}
          </div>
        </main>

        <aside className="at-right" aria-label="Photo choisie">
          {photo && v ? (
            <>
              <div className="at-rv-preview">
                {photo.video ? <AtelierVideo photo={photo} /> : <img src={atelier.rendered(photo.id, version)} alt="" />}
              </div>
              <div className="at-block">
                <span className="at-name">Position {idx + 1} · fichier {num(idx, n, group.first)} · {photo.files.join(" + ")}</span>
                <span className="at-meta">Lot {photo.lot_name} · {STATE_LABEL[photo.state].toLowerCase()} · {photo.video ? "vidéo gardée telle quelle" : photo.kind === "phone" ? "EXIF conservé" : "EXIF effacé"}</span>
              </div>
              <div className="at-block">
                <span>{[v.date ? formatGroupDate(v.date) : "sans date", v.place].filter(Boolean).join(" · ")}{v.geo && <span className="at-gps"> GPS</span>}</span>
                {photo.description && <span className="at-meta">{photo.description}</span>}
              </div>
              <a className="btn at-center" href={href({ name: "atelier-edit", id: photo.lot, group: id, n: idx })} title={photo.video ? "Propriétés et tags de cette vidéo" : "Cadre, couleurs, propriétés et tags de cette photo"}>{photo.video ? "Voir cette vidéo" : "Retoucher cette photo"}</a>
            </>
          ) : (
            <div className="at-meta">Choisissez une photo.</div>
          )}
        </aside>
      </div>
      {resetting && (
        <ResetDialog name={group.name} checked={n - group.unchecked} lots={group.lots} busy={resetting.busy} error={resetting.error} onClose={() => setResetting(null)} onConfirm={reset} />
      )}
    </>
  );
}
