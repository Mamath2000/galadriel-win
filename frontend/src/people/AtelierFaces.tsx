import { useCallback, useEffect, useRef, useState } from "react";
import type { AtelierPhoto, Point } from "../atelier/api";
import { bounds, FULL, toView } from "../atelier/crop";
import { fmt } from "../library/api";
import { people, type Action, type AtelierFace, type Job, type Look, type PersonInfo } from "./api";
import { FaceStrip } from "./FaceStrip";
import { PersonPicker } from "./PersonPicker";
import "./people.css";

/** Personnes d'une photo dans Retoucher (GalWin) : cadres sur l'image, et leur liste dans la colonne de droite.
 * L'écran n'en connaît que `useAtelierFaces`, `FaceFrames`, `FacePanel` et `PeopleJob`. */

const corners = ([x, y, w, h]: AtelierFace["box"]): Point[] => [[x, y], [x + w, y], [x + w, y + h], [x, y + h]];

/** Le recadrage garde-t-il ce visage ? Son centre est dans le cadre (même règle que le serveur à l'export). */
function inFrame({ box: [x, y, w, h] }: AtelierFace, frame: Point[] | null): boolean {
  const [cx, cy] = [x + w / 2, y + h / 2];
  const sides = (frame ?? FULL).map(([ax, ay], i, all) => {
    const [bx, by] = all[(i + 1) % all.length];
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax);
  });
  return sides.every((s) => s >= 0) || sides.every((s) => s <= 0);
}

/** Ce que les cadres et la liste savent d'une photo, de l'atelier ou de la bibliothèque. */
export interface Faces {
  look: Look | null;
  error: string | null;
  selected: number | null;
  select: (face: number | null) => void;
  act: (a: Action) => Promise<void>;
  ignore: (f: AtelierFace) => void;
  search: () => void;
}

export interface AtelierFaces extends Faces {
  /** En validant la photo : les noms proposés sûrs, tels qu'affichés et gardés par le cadre, sont acceptés. */
  accept: () => void;
}

type Placed = Pick<AtelierPhoto, "rotate" | "flip" | "corners">;

/** `flush` : enregistre la photo d'abord ; le sens qu'on lui donne compte pour trouver les visages. */
export function useAtelierFaces(photo: AtelierPhoto | undefined, flush: () => Promise<void>): AtelierFaces {
  const id = photo && !photo.error && photo.state !== "discarded" ? photo.id : null;
  const rotate = photo?.rotate ?? 0;
  const [state, setState] = useState<{ id: string; look: Look } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, select] = useState<number | null>(null);
  const [turn, setTurn] = useState(0); // relire maintenant
  const now = useRef(id);
  now.current = id;

  useEffect(() => {
    select(null);
    setError(null);
  }, [id]);

  useEffect(() => {
    if (!id) return;
    let live = true;
    let timer = 0;
    const tick = async () => {
      try {
        let look = await people.look(id);
        if (live && look.status !== "off" && look.rotate !== rotate) {
          await flush();
          look = await people.look(id);
        }
        if (!live) return;
        setState({ id, look });
        if (look.status === "waiting") timer = window.setTimeout(tick, 700);
      } catch (e) {
        if (live) setError((e as Error).message);
      }
    };
    void tick();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [id, rotate, turn, flush]);

  const run = useCallback(async (what: () => Promise<unknown>) => {
    const at = now.current;
    try {
      await what();
      if (now.current === at) {
        setError(null);
        select(null);
      }
    } catch (e) {
      if (now.current === at) setError((e as Error).message);
    }
    setTurn((t) => t + 1);
  }, []);

  const look = state && state.id === id ? state.look : null;
  const act = (a: Action) => run(() => people.act(a));
  return {
    look,
    error,
    selected,
    select,
    act,
    ignore: (f) => void act({ kind: f.excluded ? "restore" : "exclude", faces: [f.id] }),
    search: () => id && void run(async () => {
      await flush();
      await people.detect(id);
    }),
    accept: () => {
      const pairs = (look?.faces ?? [])
        .filter((f) => f.state === "auto" && f.person && !f.excluded && inFrame(f, photo?.corners ?? null))
        .map((f): [number, number] => [f.id, f.person!.id]);
      if (pairs.length) void act({ kind: "confirm", pairs });
    },
  };
}

/** Le choix du nom s'ouvre dans une colonne qui défile. */
const reveal = (el: HTMLElement | null) => el?.scrollIntoView({ block: "center" });

/** Le « ? » dit un doute, et seulement un doute. */
const label = (f: AtelierFace) => (f.excluded ? "Ignoré" : f.person ? `${f.person.name}${f.state === "guess" ? " ?" : ""}` : "Qui est-ce ?");

/** Cadres des visages, posés sur l'image tournée ; à placer dans la zone de recadrage, qui porte le miroir. */
export function FaceFrames({ photo, faces, disabled }: { photo: Placed; faces: Faces; disabled: boolean }) {
  return (
    <>
      {faces.look?.faces.map((f) => {
        const b = bounds(corners(f.box).map((c) => toView(c, photo.rotate)));
        const cls = [f.excluded && "off", !inFrame(f, photo.corners) && "out", (f.state === "confirmed" || f.state === "auto") && "sure", faces.selected === f.id && "on"];
        return (
          <div
            key={f.id}
            className={["ppl-frame", ...cls].filter(Boolean).join(" ")}
            style={{ left: `${b.left * 100}%`, top: `${b.top * 100}%`, width: `${(b.right - b.left) * 100}%`, height: `${(b.bottom - b.top) * 100}%` }}
          >
            <span className="ppl-tag" onPointerDown={(e) => e.stopPropagation()} style={photo.flip ? { transform: "translateX(-50%) scaleX(-1)" } : undefined}>
              <button disabled={disabled || f.excluded} title={f.excluded ? undefined : "Choisir la personne"} onClick={() => faces.select(faces.selected === f.id ? null : f.id)}>
                {label(f)}
              </button>
              <button
                disabled={disabled}
                aria-label={f.excluded ? "Reprendre ce visage" : `Ignorer ce visage (${label(f)})`}
                title={f.excluded ? "Reprendre ce visage" : "Ignorer ce visage : aucun tag"}
                onClick={() => faces.ignore(f)}
              >
                {f.excluded ? "↺" : "×"}
              </button>
            </span>
          </div>
        );
      })}
    </>
  );
}

/** `library` : photo de la bibliothèque. `accepted` : ce qui accepte les noms sûrs ; sans lui (visionneuse), un nom proposé
 * se confirme toujours d'un clic. `first` : noms des personnes du dossier, proposés avant les autres. */
export function FacePanel({ photo, faces, disabled, library = false, accepted, first }: { photo: Placed; faces: Faces; disabled: boolean; library?: boolean; accepted?: string; first?: string[] }) {
  const { look } = faces;
  const [known, setKnown] = useState<PersonInfo[]>([]);
  useEffect(() => {
    if (faces.selected !== null) people.overview().then((o) => setKnown(o.people)).catch(() => {});
  }, [faces.selected]);
  if (!look && !faces.error) return null;
  const list = look?.faces ?? [];
  return (
    <div className={`${library ? "vw-block" : "at-block"} ppl-panel`}>
      {library ? <span className="lbl">Personnes</span> : <h2>Personnes</h2>}
      {faces.error && <span className="error">{faces.error}</span>}
      {look?.status === "waiting" && <span className="at-meta" role="status">Recherche des visages…</span>}
      {look?.status === "error" && <span className="error">Visages non cherchés : {look.error}</span>}
      {look?.status === "off" && <span className="at-meta">{library ? "Détection coupée. Elle se règle dans « Modifier le dossier »." : "Ce groupe n'est pas identifié."}</span>}
      {look?.status === "new" && <span className="at-meta">Visages pas encore cherchés sur cette photo.</span>}
      {look?.status === "done" && !list.length && <span className="at-meta">Aucun visage trouvé.</span>}
      {list.map((f) => {
        const cut = !inFrame(f, photo.corners);
        const open = faces.selected === f.id;
        const ask = !f.excluded && !cut;
        return (
          <div key={f.id} className={`ppl-row${f.excluded || cut ? " off" : ""}`}>
            <img src={people.image(f.id)} alt="" width={40} height={40} />
            <div className="ppl-who">
              <strong>{label(f)}</strong>
              {cut ? (
                <span>Hors du cadre : pas de tag</span>
              ) : f.excluded ? (
                <span>Pas de tag</span>
              ) : f.state === "auto" ? (
                <span>{accepted ?? "Proposé : à confirmer"}</span>
              ) : f.state === "guess" ? (
                <span>Pas sûr : à confirmer</span>
              ) : null}
            </div>
            {ask && f.person && (f.state === "guess" || (!accepted && f.state === "auto")) && (
              <button className="btn small primary" disabled={disabled} onClick={() => void faces.act({ kind: "name", faces: [f.id], person: f.person!.id })}>
                Oui
              </button>
            )}
            {!f.excluded && (
              <button className="btn small" disabled={disabled} aria-expanded={open} onClick={() => faces.select(open ? null : f.id)}>
                {f.person ? "Changer" : "Nommer"}
              </button>
            )}
            <button className="btn small" disabled={disabled} onClick={() => faces.ignore(f)}>
              {f.excluded ? "Reprendre" : "Ignorer"}
            </button>
            {open && (
              <div className="ppl-choose" ref={reveal} onKeyDown={(e) => e.key === "Escape" && (e.stopPropagation(), faces.select(null))}>
                <PersonPicker ask="C'est :" people={known} first={first} busy={false} onPick={(who) => void faces.act({ kind: "name", faces: [f.id], ...who })} />
              </div>
            )}
          </div>
        );
      })}
      {look && look.status !== "waiting" && !(library && (look.status === "done" || look.status === "off")) && (
        <button className="btn small" disabled={disabled} onClick={faces.search}>
          {look.status === "new" ? "Identifier les personnes" : look.status === "off" ? "Détecter sur cette photo" : look.status === "error" ? "Réessayer" : "Chercher de nouveau"}
        </button>
      )}
    </div>
  );
}

/** Étape Lots : recherche des personnes en cours dans l'atelier. */
export function PeopleJob() {
  const [job, setJob] = useState<Job | null>(null);
  useEffect(() => {
    let live = true;
    let timer = 0;
    const tick = async () => {
      const next = await people.job().catch(() => null);
      if (!live) return;
      setJob(next);
      timer = window.setTimeout(tick, next?.running ? 700 : 2000);
    };
    void tick();
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, []);
  if (!job?.atelier) return null;
  if (job.error) return <p className="error">Recherche des personnes interrompue : {job.error}</p>;
  if (!job.running) return null;
  const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
  return (
    <div className="ppl-search">
      <div className="at-job" role="progressbar" aria-label="Recherche des personnes" aria-valuemin={0} aria-valuemax={100} aria-valuenow={pct}>
        <div className="at-job-text">
          <span>{job.phase === "models" ? "Préparation de la recherche des personnes" : "Recherche des personnes"}. Vous pouvez déjà trier.</span>
          <span className="at-meta">
            {fmt(job.done)} / {fmt(job.total)} photos, {fmt(job.faces)} {job.faces > 1 ? "visages" : "visage"}
          </span>
        </div>
        <div className="at-job-track">
          <div className="at-job-fill" style={{ width: `${pct}%` }} />
        </div>
      </div>
      <FaceStrip recent={job.recent} />
    </div>
  );
}
