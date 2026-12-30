import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { CSSProperties, ReactNode } from "react";
import { formatDate, type PhotoDetail, type PhotoItem } from "./api";
import { store } from "./folderParts";
import { useSource } from "./source";
import { hostFullscreen } from "./hostWindow";
import { SlideshowMap, type Spot } from "./SlideshowMap";
import "./slideshow.css";
import { VideoSlide } from "../video";

type Order = "name" | "date" | "list" | "random";
type Duration = 3 | 5 | 8 | 15;
type Captions = "all" | "date" | "none";
type Motion = "none" | "light" | "marked";
type ViewerMore = () => Promise<PhotoItem[]>;

type KenBurnsStyle = CSSProperties & {
  "--kb-from": string;
  "--kb-to": string;
  "--kb-dx": string;
  "--kb-dy": string;
};

interface Session {
  source: "folder" | "viewer";
  folderId: number | null;
  title: string;
  uid: string;
  order: Order;
  /** Server sort of the folder pages; kept when switching to random so the cursor stays valid. */
  paging: "name" | "date";
  items: PhotoItem[];
  sourceItems: PhotoItem[] | null;
  viewerMore: ViewerMore | null;
  next: string | null;
}

interface SlideshowActions {
  active: boolean;
  start: (folderId: number, title: string) => Promise<void>;
  startFromViewer: (folderId: number, title: string, uid: string, items: PhotoItem[], more: ViewerMore | null) => void;
}

const SlideshowContext = createContext<SlideshowActions | null>(null);
const PAGE_SIZE = 500;
const DURATIONS = [3, 5, 8, 15] as const;
const MAX_ZOOM = 1.18; // mouvement marqué

function shuffle(items: PhotoItem[]): PhotoItem[] {
  const shuffled = [...items];
  for (let i = shuffled.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
  }
  return shuffled;
}

function randomOrder(items: PhotoItem[], firstUid: string): PhotoItem[] {
  const first = items.find((item) => item.uid === firstUid);
  const rest = items.filter((item) => item.uid !== firstUid);
  return first ? [first, ...shuffle(rest)] : shuffle(items);
}

function sourceOrder(order: Order): "name" | "date" {
  return order === "date" ? "date" : "name";
}

/** Appends a page. In random order, the not-yet-seen tail is redrawn with it; seen photos keep their place. */
function mergePage(session: Session, added: PhotoItem[], seen: Set<string>): PhotoItem[] {
  if (session.order !== "random") return [...session.items, ...added];
  let last = session.items.findIndex((item) => item.uid === session.uid);
  session.items.forEach((item, index) => {
    if (index > last && seen.has(item.uid)) last = index;
  });
  return [...session.items.slice(0, last + 1), ...shuffle([...session.items.slice(last + 1), ...added])];
}

function hasMore(session: Session): boolean {
  return session.next !== null || session.viewerMore !== null;
}

function savedDuration(): Duration {
  const value = Number(store.get("gal.show.duration"));
  return DURATIONS.find((duration) => duration === value) ?? 5;
}

function savedCaptions(): Captions {
  const value = store.get("gal.show.captions");
  return value === "date" || value === "none" ? value : "all";
}

function savedLoop(): boolean {
  const value = store.get("gal.show.loop");
  return value === null || value === "true";
}

function savedMotion(): Motion {
  const value = store.get("gal.show.motion");
  return value === "light" || value === "marked" ? value : "none";
}

function savedMap(): boolean {
  return store.get("gal.show.map") === "true";
}

function kenBurnsStyle(uid: string, motion: Motion, duration: Duration, playing: boolean): KenBurnsStyle | null {
  if (motion === "none") return null;
  let hash = 2166136261;
  for (let index = 0; index < uid.length; index += 1) {
    hash = Math.imul(hash ^ uid.charCodeAt(index), 16777619);
  }
  const value = hash >>> 0;
  const distance = motion === "light" ? 1.5 : 3;
  const scale = motion === "light" ? 1.08 : MAX_ZOOM;
  const zoomIn = (value & 4) === 0;
  return {
    "--kb-from": String(zoomIn ? 1 : scale),
    "--kb-to": String(zoomIn ? scale : 1),
    "--kb-dx": `${value & 1 ? -distance : distance}%`,
    "--kb-dy": `${value & 2 ? -distance : distance}%`,
    animationDuration: `${duration}s`,
    animationPlayState: playing ? "running" : "paused",
  };
}

/** Photo en mouvement, dessinée dans un canvas : une seule texture à agrandir. Une `<img>` animée est découpée en tuiles par
 * le navigateur, et leurs jointures apparaissaient en traits fins sur la photo. */
function MovingPhoto({ image, label, style }: { image: HTMLImageElement; label: string; style: KenBurnsStyle }) {
  const el = useRef<HTMLCanvasElement>(null);
  useLayoutEffect(() => {
    const canvas = el.current;
    const context = canvas?.getContext("2d");
    if (!canvas || !context) return;
    // Taille à l'écran, au plus fort du zoom ; celle de l'écran et non de la fenêtre, le plein écran s'ouvrant en même temps.
    const fit = Math.min(screen.width / image.naturalWidth, screen.height / image.naturalHeight);
    const scale = Math.min(1, fit * devicePixelRatio * MAX_ZOOM);
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    context.imageSmoothingQuality = "high";
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
  }, [image]);
  return <canvas ref={el} className="ken-burns" role="img" aria-label={label} style={style} />;
}

function isAbort(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}

function fromAddress(): Session | null {
  const query = new URLSearchParams(location.hash.split("?")[1] ?? "");
  const uid = query.get("diaporama");
  if (!uid || !/^[0-9a-f]{16}$/i.test(uid)) return null;
  const order = query.get("diaporama-order");
  const restored: Order = order === "random" ? "random" : order === "date" || order === "list" ? "date" : "name";
  return {
    source: "folder",
    folderId: null,
    title: "",
    uid,
    order: restored,
    paging: sourceOrder(restored),
    items: [],
    sourceItems: null,
    viewerMore: null,
    next: null,
  };
}

function address(uid: string | null, order: Order): string {
  const [path, query = ""] = location.hash.split("?");
  const params = new URLSearchParams(query);
  if (uid) {
    params.set("diaporama", uid);
    params.set("diaporama-order", order);
  } else {
    params.delete("diaporama");
    params.delete("diaporama-order");
  }
  const value = params.toString();
  return `${path || "#/"}${value ? `?${value}` : ""}`;
}

function requestFullscreen(): void {
  if (hostFullscreen(true)) return;
  const element = document.documentElement;
  if (!document.fullscreenElement && typeof element.requestFullscreen === "function") {
    void element.requestFullscreen().catch(() => {});
  }
}

function exitFullscreen(): void {
  if (hostFullscreen(false)) return;
  if (document.fullscreenElement && typeof document.exitFullscreen === "function") {
    void document.exitFullscreen().catch(() => {});
  }
}

export function useSlideshow() {
  const context = useContext(SlideshowContext);
  if (!context) throw new Error("useSlideshow doit être utilisé dans SlideshowProvider.");
  return context;
}

export function SlideshowProvider({ children }: { children: ReactNode }) {
  const { client } = useSource();
  const [session, setSession] = useState<Session | null>(fromAddress);
  const [opening, setOpening] = useState(false);
  const [startError, setStartError] = useState<string | null>(null);
  const sessionRef = useRef(session);
  const pushed = useRef(false);
  const closing = useRef(false);
  const openingRef = useRef(false);
  const openingController = useRef<AbortController | null>(null);
  sessionRef.current = session;

  const replaceSession = useCallback((next: Session | null) => {
    sessionRef.current = next;
    setSession(next);
  }, []);

  useEffect(
    () => () => {
      openingRef.current = false;
      openingController.current?.abort();
      openingController.current = null;
    },
    [],
  );

  const start = useCallback(
    async (folderId: number, title: string) => {
      if (openingRef.current) return;
      closing.current = false;
      requestFullscreen();
      const controller = new AbortController();
      openingRef.current = true;
      openingController.current = controller;
      setStartError(null);
      setOpening(true);
      try {
        const page = await client.photos({ folder: folderId, sort: "name" }, null, PAGE_SIZE, controller.signal);
        const first = page.items[0];
        if (!first) {
          setStartError("Ce dossier ne contient aucune photo à présenter.");
          exitFullscreen();
          return;
        }
        const next: Session = {
          source: "folder",
          folderId,
          title,
          uid: first.uid,
          order: "name",
          paging: "name",
          items: page.items,
          sourceItems: null,
          viewerMore: null,
          next: page.next,
        };
        history.pushState(null, "", address(first.uid, next.order));
        pushed.current = true;
        replaceSession(next);
      } catch (e) {
        if (!isAbort(e)) {
          setStartError(`Impossible d’ouvrir le diaporama : ${(e as Error).message}`);
          exitFullscreen();
        }
      } finally {
        if (openingController.current === controller) {
          openingController.current = null;
          openingRef.current = false;
          setOpening(false);
        }
      }
    },
    [client, replaceSession],
  );

  const startFromViewer = useCallback(
    (folderId: number, title: string, uid: string, items: PhotoItem[], more: ViewerMore | null) => {
      if (openingRef.current) return;
      if (!items.some((item) => item.uid === uid)) {
        setStartError("Impossible de démarrer la présentation : la photo n’est plus dans la liste.");
        return;
      }
      closing.current = false;
      requestFullscreen();
      const next: Session = {
        source: "viewer",
        folderId,
        title,
        uid,
        order: "list",
        paging: "name",
        items: [...items],
        sourceItems: [...items],
        viewerMore: more,
        next: null,
      };
      setStartError(null);
      history.pushState(null, "", address(uid, next.order));
      pushed.current = true;
      replaceSession(next);
    },
    [replaceSession],
  );

  const close = useCallback(() => {
    if (closing.current) return;
    closing.current = true;
    exitFullscreen();
    if (pushed.current) {
      pushed.current = false;
      history.back();
      return;
    }
    const current = sessionRef.current;
    if (current) history.replaceState(null, "", address(null, current.order));
    replaceSession(null);
  }, [replaceSession]);

  useEffect(() => {
    if (!session) return;
    const onFullscreenChange = () => {
      if (!document.fullscreenElement && !closing.current) close();
    };
    document.addEventListener("fullscreenchange", onFullscreenChange);
    return () => document.removeEventListener("fullscreenchange", onFullscreenChange);
  }, [session !== null, close]);

  useEffect(() => {
    const sync = () => {
      const next = fromAddress();
      if (!next) {
        pushed.current = false;
        exitFullscreen();
        replaceSession(null);
        return;
      }
      const current = sessionRef.current;
      if (current?.uid === next.uid && current.order === next.order) return;
      pushed.current = false;
      replaceSession(next);
    };
    addEventListener("popstate", sync);
    addEventListener("hashchange", sync);
    return () => {
      removeEventListener("popstate", sync);
      removeEventListener("hashchange", sync);
    };
  }, [replaceSession]);

  useEffect(() => {
    if (!session) return;
    const previous = document.body.style.overflow;
    const rootOverflow = document.documentElement.style.overflow;
    document.body.style.overflow = "hidden";
    document.documentElement.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previous;
      document.documentElement.style.overflow = rootOverflow;
    };
  }, [session !== null]);

  const actions = { active: session !== null, start, startFromViewer };
  return (
    <SlideshowContext.Provider value={actions}>
      {children}
      {startError && (
        <div className="slideshow-start-error" role="alert">
          {startError}
          <button aria-label="Fermer le message" onClick={() => setStartError(null)}>×</button>
        </div>
      )}
      {opening && <div className="slideshow-opening" role="status">Ouverture du diaporama…</div>}
      {session && <Slideshow session={session} update={replaceSession} close={close} client={client} />}
    </SlideshowContext.Provider>
  );
}

function Slideshow({
  session,
  update,
  close,
  client,
}: {
  session: Session;
  update: (next: Session | null) => void;
  close: () => void;
  client: ReturnType<typeof useSource>["client"];
}) {
  const mapAllowed = !useSource().share?.hideGps; // partage sans lieu exact : ni carte ni interrupteur
  const [playing, setPlaying] = useState(true);
  const [displayed, setDisplayed] = useState<{ uid: string; image: HTMLImageElement } | null>(null);
  const displayedUid = displayed?.uid ?? null;
  const [detail, setDetail] = useState<PhotoDetail | null>(null);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [duration, setDuration] = useState<Duration>(savedDuration);
  const [captions, setCaptions] = useState<Captions>(savedCaptions);
  const [motion, setMotion] = useState<Motion>(savedMotion);
  const [reducedMotion, setReducedMotion] = useState(() => window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  const [loop, setLoop] = useState(savedLoop);
  const [mapOn, setMapOn] = useState(savedMap);
  const [spot, setSpot] = useState<Spot | null>(null);
  const [controlsVisible, setControlsVisible] = useState(true);
  const [wakeLockActive, setWakeLockActive] = useState(false);
  const inactivityTimer = useRef<number | null>(null);
  const controlsVisibleRef = useRef(true);
  const wakeLock = useRef<WakeLockSentinel | null>(null);
  const wasPlayingBeforeHidden = useRef(false);
  const touchStart = useRef<{ x: number; y: number; controlsVisible: boolean } | null>(null);
  const failures = useRef(0);
  const pending = useRef<Promise<PhotoItem[]> | null>(null);
  const pendingController = useRef<AbortController | null>(null);
  const alive = useRef(true);
  const sessionRef = useRef(session);
  sessionRef.current = session;
  const seen = useRef(new Set<string>());
  seen.current.add(session.uid);
  const tabFocus = useRef(false);
  const captionsRef = useRef(captions);
  captionsRef.current = captions;

  useEffect(() => {
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    const updatePreference = () => setReducedMotion(preference.matches);
    preference.addEventListener("change", updatePreference);
    return () => preference.removeEventListener("change", updatePreference);
  }, []);

  const currentIndex = session.items.findIndex((item) => item.uid === session.uid);
  const current = currentIndex >= 0 ? session.items[currentIndex] : null;
  const [unplayable, setUnplayable] = useState<string | null>(null); // vidéo que l'appareil ne sait pas lire : montrée comme une photo
  const isVideo = !!current && unplayable !== current.uid && (current.video ?? (detail?.uid === current.uid && detail.video));
  const next = currentIndex >= 0 ? session.items[currentIndex + 1] : null;
  const previous = currentIndex > 0 ? session.items[currentIndex - 1] : null;

  useEffect(() => {
    let live = true;
    const request = async () => {
      if (!navigator.wakeLock || document.visibilityState !== "visible") return;
      try {
        const lock = await navigator.wakeLock.request("screen");
        if (!live || document.visibilityState !== "visible") {
          await lock.release();
          return;
        }
        wakeLock.current = lock;
        setWakeLockActive(true);
        lock.addEventListener("release", () => {
          if (wakeLock.current !== lock) return;
          wakeLock.current = null;
          if (live) setWakeLockActive(false);
        });
      } catch {
        if (live) setWakeLockActive(false);
      }
    };
    const release = () => {
      const lock = wakeLock.current;
      wakeLock.current = null;
      if (live) setWakeLockActive(false);
      if (lock && !lock.released) void lock.release().catch(() => {});
    };
    const onVisibilityChange = () => {
      if (document.visibilityState === "visible") void request();
      else release();
    };
    void request();
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => {
      live = false;
      document.removeEventListener("visibilitychange", onVisibilityChange);
      release();
    };
  }, []);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.visibilityState === "hidden") {
        wasPlayingBeforeHidden.current = playing;
        if (playing) setPlaying(false);
      } else if (wasPlayingBeforeHidden.current) {
        wasPlayingBeforeHidden.current = false;
        setPlaying(true);
      }
    };
    if (document.visibilityState === "hidden" && playing) {
      wasPlayingBeforeHidden.current = true;
      setPlaying(false);
    }
    document.addEventListener("visibilitychange", onVisibilityChange);
    return () => document.removeEventListener("visibilitychange", onVisibilityChange);
  }, [playing]);

  const updateUrl = useCallback((uid: string, order: Order) => {
    history.replaceState(null, "", address(uid, order));
  }, []);

  useEffect(
    () => {
      alive.current = true;
      return () => {
        alive.current = false;
        pendingController.current?.abort();
        pendingController.current = null;
        pending.current = null;
      };
    },
    [],
  );

  const loadMore = useCallback(async (): Promise<PhotoItem[]> => {
    if (pending.current) return pending.current;
    const before = sessionRef.current;
    if (before.source === "viewer" && before.viewerMore) {
      const request = before.viewerMore().then((items) => {
        const latest = sessionRef.current;
        if (!alive.current || latest.source !== "viewer") return [];
        const existing = new Set(latest.items.map((item) => item.uid));
        const added = items.filter((item) => !existing.has(item.uid));
        const updated = {
          ...latest,
          items: mergePage(latest, added, seen.current),
          sourceItems: [...(latest.sourceItems ?? latest.items), ...added],
          viewerMore: items.length ? latest.viewerMore : null,
        };
        sessionRef.current = updated;
        update(updated);
        return added;
      });
      pending.current = request;
      try {
        return await request;
      } finally {
        if (pending.current === request) pending.current = null;
      }
    }
    if (before.source !== "folder" || before.folderId === null || !before.next) return [];
    const controller = new AbortController();
    pendingController.current = controller;
    const request = client
      .photos({ folder: before.folderId, sort: before.paging }, before.next, PAGE_SIZE, controller.signal)
      .then((page) => {
        const latest = sessionRef.current;
        if (!alive.current || latest.folderId !== before.folderId || latest.paging !== before.paging || latest.next !== before.next) return [];
        const existing = new Set(latest.items.map((item) => item.uid));
        const added = page.items.filter((item) => !existing.has(item.uid));
        const updated = { ...latest, items: mergePage(latest, added, seen.current), next: page.next };
        sessionRef.current = updated;
        update(updated);
        return added;
      });
    pending.current = request;
    try {
      return await request;
    } finally {
      if (pending.current === request) {
        pending.current = null;
        pendingController.current = null;
      }
    }
  }, [client, update]);

  const navigate = useCallback(
    async (direction: -1 | 1): Promise<boolean> => {
      const before = sessionRef.current;
      const index = before.items.findIndex((item) => item.uid === before.uid);
      if (index < 0) return false;
      let target = before.items[index + direction];
      if (!target && direction === 1 && hasMore(before)) {
        try {
          await loadMore();
        } catch (e) {
          if (isAbort(e)) return false;
          setMessage(`Impossible de charger la suite : ${(e as Error).message}`);
          setPlaying(false);
          return false;
        }
        const latest = sessionRef.current;
        const latestIndex = latest.items.findIndex((item) => item.uid === latest.uid);
        target = latest.items[latestIndex + direction];
      }
      if (!target && direction === 1 && !hasMore(sessionRef.current) && loop) {
        target = sessionRef.current.items[0];
      }
      if (!target) {
        if (direction === 1) setPlaying(false);
        return false;
      }
      const updated = { ...sessionRef.current, uid: target.uid };
      update(updated);
      updateUrl(target.uid, updated.order);
      setMessage(null);
      return true;
    },
    [loadMore, loop, update, updateUrl],
  );

  useEffect(() => {
    if (session.folderId !== null && session.items.length) return;
    let live = true;
    const uid = session.uid;
    const order = session.order;
    const paging = session.paging;
    const controller = new AbortController();
    const load = async () => {
      setMessage(null);
      const photo = await client.photo(uid, controller.signal);
      const folderId = session.folderId ?? photo.folder.id;
      let page = await client.photos({ folder: folderId, sort: paging }, null, PAGE_SIZE, controller.signal);
      let items = page.items;
      while (page.next && !items.some((item) => item.uid === uid)) {
        page = await client.photos({ folder: folderId, sort: paging }, page.next, PAGE_SIZE, controller.signal);
        items = [...items, ...page.items];
      }
      if (!items.some((item) => item.uid === uid)) throw new Error("La photo n’existe plus dans ce dossier.");
      if (!live) return;
      if (order === "random") items = randomOrder(items, uid);
      const updated = {
        ...sessionRef.current,
        folderId,
        title: sessionRef.current.title || photo.folder.name,
        items,
        next: page.next,
      };
      sessionRef.current = updated;
      update(updated);
    };
    load().catch((e) => {
      if (live) setMessage(`Impossible de reprendre le diaporama : ${(e as Error).message}`);
    });
    return () => {
      live = false;
      controller.abort();
    };
  }, [client, session.uid, session.order, session.folderId, session.items.length, update]);

  useEffect(() => {
    let live = true;
    const controller = new AbortController();
    setDetail(null);
    setDetailError(null);
    client
      .photo(session.uid, controller.signal)
      .then((value) => live && setDetail(value))
      .catch((e) => live && setDetailError((e as Error).message));
    return () => {
      live = false;
      controller.abort();
    };
  }, [client, session.uid]);

  // La carte change avec la photo, pas avant : elle garde l'ancienne position pendant le chargement.
  useEffect(() => {
    if (displayedUid !== session.uid) return;
    if (detail?.uid === session.uid) {
      setSpot(detail.lat !== null && detail.lon !== null ? { lat: detail.lat, lon: detail.lon } : null);
    } else if (detailError) setSpot(null);
  }, [detail, detailError, displayedUid, session.uid]);

  useEffect(() => {
    if (!session.items.length || currentIndex < 0 || !hasMore(session)) return;
    // Random draws over the whole list: fetch every page in the background, not only near the end.
    if (session.order !== "random" && currentIndex < session.items.length - 2) return;
    void loadMore().catch((e) => !isAbort(e) && setMessage(`Impossible de charger la suite : ${(e as Error).message}`));
  }, [currentIndex, loadMore, session.items.length, session.next, session.order, session.viewerMore]);

  useEffect(() => {
    if (!session.uid) return;
    let live = true;
    const image = new Image();
    image.onload = () => {
      if (!live || sessionRef.current.uid !== session.uid) return;
      failures.current = 0;
      setDisplayed({ uid: session.uid, image });
    };
    image.onerror = () => {
      if (!live || sessionRef.current.uid !== session.uid) return;
      failures.current += 1;
      if (failures.current >= 5) {
        setPlaying(false);
        setMessage("Cinq photos consécutives n’ont pas pu être affichées. Le diaporama est en pause.");
        return;
      }
      void navigate(1).then((moved) => {
        if (!moved) {
          setPlaying(false);
          setMessage("La photo n’a pas pu être affichée et il n’y a pas de suivante.");
        }
      });
    };
    image.src = client.image(session.uid);
    return () => {
      live = false;
      image.onload = null;
      image.onerror = null;
    };
  }, [client, navigate, session.uid]);

  useEffect(() => {
    if (next) new Image().src = client.image(next.uid);
  }, [client, next]);

  useEffect(() => {
    if (!playing || displayedUid !== session.uid || !current || isVideo) return; // une vidéo passe à la suite à sa fin
    const timer = window.setTimeout(() => {
      void navigate(1);
    }, duration * 1000);
    return () => window.clearTimeout(timer);
  }, [current, displayedUid, duration, isVideo, navigate, playing, session.uid]);

  const revealControls = useCallback(() => {
    controlsVisibleRef.current = true;
    setControlsVisible(true);
    if (inactivityTimer.current !== null) window.clearTimeout(inactivityTimer.current);
    inactivityTimer.current = playing
      ? window.setTimeout(() => {
          controlsVisibleRef.current = false;
          setControlsVisible(false);
        }, 3000)
      : null;
  }, [playing]);

  useEffect(() => {
    if (!playing) {
      if (inactivityTimer.current !== null) window.clearTimeout(inactivityTimer.current);
      inactivityTimer.current = null;
      controlsVisibleRef.current = true;
      setControlsVisible(true);
      return;
    }
    revealControls();
    return () => {
      if (inactivityTimer.current !== null) window.clearTimeout(inactivityTimer.current);
      inactivityTimer.current = null;
    };
  }, [playing, revealControls]);

  useEffect(
    () => () => {
      if (inactivityTimer.current !== null) window.clearTimeout(inactivityTimer.current);
    },
    [],
  );

  useEffect(() => {
    const key = (event: KeyboardEvent) => {
      revealControls();
      if (event.key === "Tab") tabFocus.current = true;
      const target = event.target;
      const control = target instanceof HTMLElement ? target.closest<HTMLElement>("input, select") : null;
      // A control reached with Tab keeps Space; one left focused by the mouse must not swallow the shortcuts.
      if (control && event.code === "Space" && tabFocus.current) return;
      if (control && (event.code === "Space" || ["ArrowLeft", "ArrowRight", "Escape", "i", "I"].includes(event.key))) {
        control.blur();
      }
      if (event.code === "Space") {
        event.preventDefault();
        setPlaying((value) => !value);
      } else if (event.key === "Escape") {
        event.preventDefault();
        close();
      } else if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        void navigate(event.key === "ArrowRight" ? 1 : -1);
      } else if (event.key.toLowerCase() === "i" && !event.ctrlKey && !event.metaKey && !event.altKey) {
        // Légendes : tout, date seulement, aucune, puis de nouveau tout.
        const next: Captions = captionsRef.current === "all" ? "date" : captionsRef.current === "date" ? "none" : "all";
        setCaptions(next);
        store.set("gal.show.captions", next);
      }
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [close, navigate, revealControls]);

  const changeOrder = (order: Order) => {
    if (order === session.order) return;
    if (order === "random") {
      seen.current = new Set([session.uid]);
      const updated = { ...session, order, items: randomOrder(session.items, session.uid) };
      update(updated);
      updateUrl(session.uid, order);
      return;
    }
    if (order === "list" && session.source === "viewer" && session.sourceItems) {
      const updated = { ...session, order, items: session.sourceItems };
      update(updated);
      updateUrl(session.uid, order);
      return;
    }
    pendingController.current?.abort();
    pendingController.current = null;
    pending.current = null;
    const updated = { ...session, order, paging: sourceOrder(order), items: [], next: null };
    update(updated);
    updateUrl(session.uid, order);
  };

  const changeDuration = (value: string) => {
    const selected = DURATIONS.find((seconds) => String(seconds) === value);
    if (!selected) return;
    setDuration(selected);
    store.set("gal.show.duration", String(selected));
  };

  const changeCaptions = (value: string) => {
    const selected: Captions = value === "date" || value === "none" ? value : "all";
    setCaptions(selected);
    store.set("gal.show.captions", selected);
  };

  const changeMotion = (value: string) => {
    const selected: Motion = value === "light" || value === "marked" ? value : "none";
    setMotion(selected);
    store.set("gal.show.motion", selected);
  };

  const changeLoop = (checked: boolean) => {
    setLoop(checked);
    store.set("gal.show.loop", String(checked));
  };

  const changeMap = (checked: boolean) => {
    setMapOn(checked);
    store.set("gal.show.map", String(checked));
  };

  const photoItem: PhotoItem | null = current
    ? detail
      ? { ...detail, folder_id: detail.folder.id, folder: detail.folder.name }
      : current
    : null;
  const captionDate = photoItem ? formatDate(photoItem) : "";
  const imageMotion = displayedUid ? kenBurnsStyle(displayedUid, reducedMotion ? "none" : motion, duration, playing) : null;

  return (
    <div
      className={`slideshow${controlsVisible ? "" : " controls-hidden"}`}
      role="dialog"
      aria-modal="true"
      aria-label="Diaporama"
      onPointerMove={revealControls}
      onPointerDown={() => {
        tabFocus.current = false;
        revealControls();
      }}
      onTouchStart={(event) => {
        const touch = event.touches[0];
        touchStart.current = touch
          ? { x: touch.clientX, y: touch.clientY, controlsVisible: controlsVisibleRef.current }
          : null;
        revealControls();
      }}
      onTouchEnd={(event) => {
        const from = touchStart.current;
        const touch = event.changedTouches[0];
        touchStart.current = null;
        if (!from || !touch) return;
        const target = event.target;
        if (target instanceof Element && target.closest(".slideshow-head, .slideshow-toolbar, .slideshow-nav, .slideshow-hints")) return;
        const dx = touch.clientX - from.x;
        const dy = touch.clientY - from.y;
        if (Math.abs(dx) >= 50 && Math.abs(dx) >= Math.abs(dy) * 1.5) {
          void navigate(dx < 0 ? 1 : -1);
        } else if (Math.abs(dx) < 12 && Math.abs(dy) < 12) {
          if (from.controlsVisible) {
            if (inactivityTimer.current !== null) window.clearTimeout(inactivityTimer.current);
            controlsVisibleRef.current = false;
            setControlsVisible(false);
          } else {
            revealControls();
          }
        }
      }}
      onTouchCancel={() => {
        touchStart.current = null;
      }}
      onFocusCapture={revealControls}
    >
      <div className="slideshow-progress" aria-hidden="true">
        <span
          key={`${session.uid}-${playing}-${duration}`}
          className={playing && displayedUid === session.uid && !isVideo ? "running" : ""}
          style={{ animationDuration: `${duration}s`, animationPlayState: playing ? "running" : "paused" }}
        />
      </div>
      <header className="slideshow-head">
        <button className="slideshow-exit" onClick={close} aria-label="Quitter le diaporama (Échap)">
          <span aria-hidden="true">×</span> Quitter <kbd>Échap</kbd>
        </button>
      </header>

      <div className="slideshow-stage">
        {isVideo && displayedUid === session.uid ? (
          <VideoSlide
            key={session.uid}
            src={client.video(session.uid)}
            poster={client.image(session.uid)}
            label={detail?.description ?? detail?.file_name ?? "Vidéo"}
            playing={playing}
            onEnded={() => navigate(1)}
            onFail={() => setUnplayable(session.uid)}
          />
        ) : displayed && imageMotion ? (
          <MovingPhoto
            key={displayed.uid}
            image={displayed.image}
            label={detail?.description ?? detail?.file_name ?? "Photo"}
            style={imageMotion}
          />
        ) : displayed ? (
          <img key={displayed.uid} src={client.image(displayed.uid)} alt={detail?.description ?? detail?.file_name ?? ""} />
        ) : (
          <span className="slideshow-loading">Chargement…</span>
        )}
        {detailError && <span className="slideshow-detail-error" role="status">{detailError}</span>}
        {previous && (
          <button className="slideshow-nav previous" aria-label="Photo précédente" onClick={() => void navigate(-1)}>
            <span aria-hidden="true">‹</span>
          </button>
        )}
        <button
          className="slideshow-nav following"
          aria-label="Photo suivante"
          disabled={!next && !hasMore(session) && !loop}
          onClick={() => void navigate(1)}
        >
          <span aria-hidden="true">›</span>
        </button>
      </div>

      {mapAllowed && mapOn && <SlideshowMap spot={spot} />}

      <span className="slideshow-count" aria-hidden="true">
        {currentIndex >= 0 ? `${currentIndex + 1} / ${hasMore(session) ? `${session.items.length}+` : session.items.length}` : "…"}
      </span>

      <div className="slideshow-caption">
        {captions !== "none" && captionDate && (
          <span className="slideshow-when">{[captionDate, captions === "all" ? detail?.place : null].filter(Boolean).join(" · ")}</span>
        )}
        {captions === "all" && detail?.description && <span className="slideshow-description">{detail.description}</span>}
        {message && <span className="slideshow-message" role="status">{message}</span>}
      </div>

      <div className="slideshow-toolbar">
        <button className="slideshow-play" aria-label={playing ? "Mettre en pause" : "Lire"} onClick={() => setPlaying((value) => !value)}>
          {playing ? "Ⅱ" : "▶"}
        </button>
        <label>
          Durée
          <select value={duration} onChange={(event) => changeDuration(event.target.value)}>
            {DURATIONS.map((seconds) => <option key={seconds} value={seconds}>{seconds} s</option>)}
          </select>
        </label>
        <label>
          Ordre
          <select
            value={session.order}
            onChange={(event) => {
              const value = event.target.value;
              if (value === "name" || value === "date" || value === "list" || value === "random") changeOrder(value);
            }}
          >
            {session.source === "viewer" ? (
              <>
                <option value="list">Liste affichée</option>
                <option value="random">Aléatoire</option>
              </>
            ) : (
              <>
                <option value="name">Celui du dossier</option>
                <option value="date">Par date</option>
                <option value="random">Aléatoire</option>
              </>
            )}
          </select>
        </label>
        <label className="slideshow-legend">
          Légendes
          <select value={captions} onChange={(event) => changeCaptions(event.target.value)}>
            <option value="all">Date, lieu, description</option>
            <option value="date">Date seulement</option>
            <option value="none">Aucune</option>
          </select>
        </label>
        <label className="slideshow-motion">
          Mouvement
          <select value={motion} disabled={reducedMotion} onChange={(event) => changeMotion(event.target.value)}>
            <option value="none">Aucun</option>
            <option value="light">Léger</option>
            <option value="marked">Marqué</option>
          </select>
        </label>
        <label className="slideshow-loop">
          <input type="checkbox" checked={loop} onChange={(event) => changeLoop(event.target.checked)} />
          Boucler
        </label>
        {mapAllowed && (
          <label className="slideshow-switch">
            <input type="checkbox" role="switch" checked={mapOn} onChange={(event) => changeMap(event.target.checked)} />
            Minimap
          </label>
        )}
        {wakeLockActive && (
          <span className="slideshow-wake">
            <span aria-hidden="true" />
            Écran maintenu allumé
          </span>
        )}
      </div>
      <div className="slideshow-hints" aria-hidden="true">
        <span><kbd>espace</kbd> pause</span>
        <span><kbd>←</kbd> <kbd>→</kbd> naviguer</span>
        <span><kbd>i</kbd> légendes</span>
      </div>
    </div>
  );
}
