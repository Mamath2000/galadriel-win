import { useCallback, useEffect, useRef, useState } from "react";
import { libraryWritten } from "../auth/http";
import { store } from "../library/folderParts";
import { people, type Action, type Look } from "./api";
import { FaceFrames, FacePanel, type Faces } from "./AtelierFaces";

/** Personnes d'une photo de la bibliothèque, dans la visionneuse (GalWin seulement, jamais dans un partage) : cadres sur
 * l'image, et leur liste dans la colonne d'informations. */

const KEY = "gal.faces";
/** L'image affichée est déjà à l'endroit et entière. */
const WHOLE = { rotate: 0, flip: false, corners: null } as const;
const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

export interface PhotoFaces extends Faces {
  shown: boolean;
  toggle: () => void;
  /** Personnes privilégiées sur cette photo (`favour`), null si on ne l'a pas demandé. */
  among: number[] | null;
  /** Cherche de nouveau qui sont les visages sans nom sûr, parmi ces personnes d'abord ; vaut tant que la photo est affichée. */
  favour: (people: number[]) => void;
  /** En passant à la photo suivante (« Modifier le dossier ») : les noms sûrs affichés sont acceptés. `failed` : la photo
   * n'est plus à l'écran, c'est à l'appelant de dire l'échec. */
  accept: (failed: (why: string) => void) => void;
}

/** `uid` : null si l'on ne peut pas modifier la photo. `rev` : change quand l'image a changé. `onNamed` : les noms sont
 * écrits dans la photo. */
export function usePhotoFaces(uid: string | null, rev: number, onNamed: () => void): PhotoFaces {
  const [state, setState] = useState<{ uid: string; rev: number; look: Look } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selected, select] = useState<number | null>(null);
  const [shown, setShown] = useState(() => store.get(KEY) !== "0");
  const [turn, setTurn] = useState(0); // relire maintenant
  const [favoured, setFavoured] = useState<{ uid: string; people: number[] } | null>(null);
  const among = favoured && favoured.uid === uid ? favoured.people : null;
  const now = useRef(uid);
  now.current = uid;
  const named = useRef(onNamed);
  named.current = onNamed;

  useEffect(() => {
    select(null);
    setError(null);
    setFavoured(null);
  }, [uid]);

  useEffect(() => {
    if (!uid) return;
    let live = true;
    let timer = 0;
    const tick = async () => {
      try {
        const look = await people.photo(uid, among ?? []);
        if (!live) return;
        setState({ uid, rev, look });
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
  }, [uid, rev, turn, among]);

  const run = useCallback(async (what: () => Promise<unknown>) => {
    const at = now.current;
    let ok = false;
    try {
      await what();
      ok = true;
      if (now.current === at) {
        setError(null);
        select(null);
      }
    } catch (e) {
      if (now.current === at) setError((e as Error).message);
    }
    setTurn((t) => t + 1);
    return ok;
  }, []);

  const asked = useRef(0);
  const following = useRef(false);
  /** Les tags sont écrits en tâche de fond : la photo affichée est relue ensuite, une seule fois si l'on enchaîne. */
  const follow = async () => {
    asked.current++;
    if (following.current) return;
    following.current = true;
    for (let i = 0, seen = asked.current; i < 20; i++) {
      await wait(500);
      if (seen !== asked.current) [seen, i] = [asked.current, 0];
      const names = await people.poll().then((o) => o.names, () => null);
      if (seen === asked.current && !(names && (names.writing || names.pending))) break;
    }
    following.current = false;
    libraryWritten();
    named.current();
  };

  const act = async (a: Action) => {
    if (await run(() => people.act(a))) await follow();
  };

  const look = state && state.uid === uid && state.rev === rev ? state.look : null;

  return {
    look,
    error,
    selected,
    select,
    act,
    ignore: (f) => void act({ kind: f.excluded ? "restore" : "exclude", faces: [f.id] }),
    search: () => uid && void run(() => people.analyze({ uids: [uid] })),
    shown,
    among,
    favour: (ids) => uid && setFavoured({ uid, people: ids }),
    toggle: () => {
      store.set(KEY, shown ? "0" : "1");
      setShown(!shown);
    },
    accept: (failed) => {
      const pairs = (look?.status === "done" ? look.faces : [])
        .filter((f) => f.state === "auto" && f.person && !f.excluded)
        .map((f): [number, number] => [f.id, f.person!.id]);
      if (!pairs.length) return;
      people.act({ kind: "confirm", pairs }).then(
        () => {
          setTurn((t) => t + 1); // les noms proposés sur la photo suivante ont pu changer
          void follow();
        },
        (e: Error) => failed(e.message),
      );
    },
  };
}

/** Y a-t-il des cadres à montrer ? Pas sans visage, ni quand la détection est coupée (les noms gardés restent dans la liste). */
const framed = (faces: PhotoFaces) => !!faces.look?.faces.length && faces.look.status !== "off";

/** Cadres posés sur l'image telle qu'elle est affichée. `ready` : image chargée. */
export function PhotoFrames({ img, ready, faces, disabled = false }: { img: React.RefObject<HTMLImageElement | null>; ready: boolean; faces: PhotoFaces; disabled?: boolean }) {
  const [box, setBox] = useState<React.CSSProperties | null>(null);
  useEffect(() => {
    const el = img.current;
    if (!ready || !el) return setBox(null);
    const place = () => {
      const scale = Math.min(el.clientWidth / el.naturalWidth, el.clientHeight / el.naturalHeight); // object-fit: contain
      const [width, height] = [el.naturalWidth * scale, el.naturalHeight * scale];
      setBox({ width, height, left: el.offsetLeft + (el.clientWidth - width) / 2, top: el.offsetTop + (el.clientHeight - height) / 2 });
    };
    place();
    const watch = new ResizeObserver(place);
    watch.observe(el);
    if (el.parentElement) watch.observe(el.parentElement);
    return () => watch.disconnect();
  }, [img, ready, faces.look]);
  if (!box || !faces.shown || !framed(faces)) return null;
  return (
    <div className="ppl-over" style={box}>
      <FaceFrames photo={WHOLE} faces={faces} disabled={disabled} />
    </div>
  );
}

/** `accepted`, `first` : voir `FacePanel`. */
export function PhotoPeople({ faces, accepted, first }: { faces: PhotoFaces; accepted?: string; first?: string[] }) {
  return <FacePanel photo={WHOLE} faces={faces} disabled={false} library accepted={accepted} first={first} />;
}

/** Affiche ou masque les cadres ; le choix est gardé. Absent quand il n'y a pas de cadre. */
export function FacesToggle({ faces }: { faces: PhotoFaces }) {
  if (!framed(faces)) return null;
  return (
    <button
      className={`icon-btn ${faces.shown ? "fav" : ""}`}
      aria-pressed={faces.shown}
      aria-label="Cadres et noms des personnes"
      title={faces.shown ? "Masquer les cadres et les noms" : "Montrer les cadres et les noms"}
      onClick={faces.toggle}
    >
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3" />
        <circle cx="12" cy="10" r="2.6" />
        <path d="M7.5 17c.6-2.4 2.3-3.6 4.5-3.6s3.9 1.2 4.5 3.6" />
      </svg>
    </button>
  );
}
