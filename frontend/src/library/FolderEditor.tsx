import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { VideoMark, VideoPlayer } from "../video";
import { askConfirm } from "../confirm";
import { people, type Job } from "../people/api";
import { FacesToggle, PhotoFrames, usePhotoFaces, type PhotoFaces } from "../people/PhotoFaces";
import { fmt, library, photos } from "./api";
import { Desk, emptyPlan, folderEdit, showDate, showGps, timeOf, type EditView, type Key, type Plan, type SaveResult, type Shown } from "./folderEdit";
import { EditorPanel } from "./FolderEditorPanel";
import { facesText, Mark, Marks, type MarkKey } from "./folderMarks";
import { store } from "./folderParts";
import "./folderEdit.css";

const TYPE = "application/x-galadriel-photos";
const plural = (n: number, one: string, many = `${one}s`) => `${fmt(n)} ${n > 1 ? many : one}`;

const QUICK: { label: string; mark?: MarkKey; test: (s: Shown) => boolean }[] = [
  { label: "Tout", test: () => true },
  { label: "Sans date", mark: "date", test: (s) => !s.date },
  { label: "Sans heure", mark: "time", test: (s) => !timeOf(s.date) },
  { label: "Sans GPS", mark: "gps", test: (s) => !s.gps },
  { label: "À analyser", mark: "people", test: (s) => s.todo },
  { label: "Sans tag", mark: "tags", test: (s) => !s.tags.length },
];

/** Retour (Retour arrière dans GalWin, Alt+←, souris) tant que la fenêtre est ouverte : `up`, au lieu de changer la page
 * dessous. Une étape d'historique est posée à l'ouverture ; un retour la quitte, on y revient, puis `up` décide. Rend
 * de quoi la retirer, à appeler avant de fermer. */
function useBack(up: () => void): () => void {
  const act = useRef(up);
  act.current = up;
  const stop = useRef<(() => void) | null>(null);
  useEffect(() => {
    let returning = false;
    const on = () => {
      if (!returning) history.forward();
      else act.current();
      returning = !returning;
    };
    history.pushState(null, "");
    addEventListener("popstate", on);
    stop.current = () => removeEventListener("popstate", on);
    return stop.current;
  }, []);
  return useCallback(() => {
    stop.current?.();
    history.back();
  }, []);
}

/** « Modifier le dossier » (homelab#533) : dater, localiser, taguer, ranger et ordonner les photos, régler la détection
 * des personnes. Tout se prépare ici ; rien n'est écrit avant « Enregistrer ». */
export function FolderEditor(p: { folder: number; onSaved: (r: SaveResult) => void; onClose: (named: boolean) => void }) {
  const [root, setRoot] = useState<EditView | null>(null);
  const [views, setViews] = useState<Record<Key, EditView>>({});
  const [plan, setPlan] = useState<Plan>(emptyPlan);
  const [open, setOpen] = useState<Key>(p.folder);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [formRev, setFormRev] = useState(0); // les champs du panneau repartent de l'état des photos
  const [list, setList] = useState(() => store.get("gal.edit.view") === "list");
  const [big, setBig] = useState<string | null>(null);
  const bigNow = useRef(big);
  bigNow.current = big;
  const [drag, setDrag] = useState(false);
  const [over, setOver] = useState<{ folder?: Key | "new"; at?: number } | null>(null);
  const [review, setReview] = useState(false);
  const [ask, setAsk] = useState<{ names: { name: string; photos: number }[]; uids: string[]; cut: (d: Desk, forget: string[]) => Plan } | null>(null);
  const [picking, setPicking] = useState(false); // fenêtre des tags ouverte
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<string[]>([]);
  const [job, setJob] = useState<Job | null>(null); // analyse des personnes en cours, ou qui vient de finir
  const anchor = useRef<string | null>(null);

  // --- analyse des personnes : en tâche de fond ; à la fin, les visages des photos déjà lues sont relus ---

  const running = !!job?.running;
  const named = useRef(false); // des noms ont été écrits depuis cet écran
  const opened = useRef<number[]>([]);
  opened.current = Object.keys(views).filter((k) => !k.startsWith("new-")).map(Number);
  const reread = useCallback(async () => {
    const fresh = await Promise.all(opened.current.map((id) => folderEdit.view(id)));
    setViews((all) => {
      const out = { ...all };
      for (const v of fresh) if (out[v.id]) out[v.id] = Desk.refreshed(out[v.id], v);
      return out;
    });
  }, []);
  useEffect(() => {
    // Lancée depuis un autre écran : on la suit aussi.
    people.job().then((j) => j.running && !j.atelier && setJob(j)).catch(() => {});
  }, []);
  useEffect(() => {
    if (!running) return;
    let live = true;
    let timer = 0;
    const tick = async () => {
      try {
        const next = await people.job();
        if (!next.running) await reread();
        if (live) setJob(next);
        if (!next.running) return;
      } catch {
        // le moteur est occupé : on redemande
      }
      if (live) timer = window.setTimeout(tick, 700);
    };
    timer = window.setTimeout(tick, 400);
    return () => {
      live = false;
      window.clearTimeout(timer);
    };
  }, [running, reread]);
  const analyze = async (uids: string[]) => {
    setError(null);
    try {
      setJob(await people.analyze({ uids }));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  useEffect(() => {
    folderEdit
      .view(p.folder)
      .then((v) => {
        setRoot(v);
        setViews({ [v.id]: v });
      })
      .catch((e) => setError((e as Error).message));
  }, [p.folder]);

  const desk = useMemo(() => (root ? Desk.of(root, views, plan) : null), [root, views, plan]);
  const loaded = !!desk && (typeof open === "string" || !!views[open]);
  const shown = useMemo(() => (desk && loaded ? desk.list(open).map((u) => desk.show(u)) : []), [desk, loaded, open]);
  const changed = useMemo(() => desk?.changed ?? [], [desk]);
  const dirty = !!desk?.dirty;
  const orderable = !!desk && !(open === desk.root.id && desk.root.rel_path === ""); // la racine n'a pas d'ordre

  // --- visages de la photo en grand : nommés, corrigés ou ignorés comme dans la visionneuse, donc écrits tout de suite ---

  const read = usePhotoFaces(big, running ? 1 : 0, () => {
    named.current = true;
    void reread().catch((e) => setError((e as Error).message));
  });
  const muted = !!big && !!desk?.all.has(big) && desk.show(big).off; // coupée ici, même si ce n'est pas encore enregistré
  const faces: PhotoFaces = muted && read.look ? { ...read, look: { ...read.look, status: "off" } } : read;

  /** Personnes confirmées sur les photos lues ici, la plus présente d'abord. */
  const known = useMemo(() => {
    const seen = new Map<string, number>();
    for (const u of desk?.all.keys() ?? []) for (const name of desk!.show(u).names) seen.set(name, (seen.get(name) ?? 0) + 1);
    return [...seen].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([name]) => name);
  }, [desk]);
  const favour = async () => {
    const uid = big;
    try {
      const { people: all } = await people.overview();
      if (uid === bigNow.current) faces.favour(all.filter((x) => known.includes(x.name)).map((x) => x.id));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  /** `form` : les champs du panneau sont à relire (tout sauf une saisie faite dans ces champs). */
  const change = useCallback(
    (f: (d: Desk) => Plan, form = true) => {
      if (!root) return;
      setPlan((x) => f(Desk.of(root, views, x)));
      setProblems([]);
      setError(null);
      if (form) setFormRev((n) => n + 1);
    },
    [root, views],
  );

  const select = (uids: Iterable<string>) => {
    setSelected(new Set(uids));
    setFormRev((n) => n + 1);
  };

  const show = async (key: Key) => {
    setBig(null);
    select([]);
    anchor.current = null;
    setOpen(key);
    if (typeof key === "string" || views[key]) return;
    try {
      const v = await folderEdit.view(key);
      setViews((all) => ({ ...all, [key]: v }));
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const clear = () => {
    anchor.current = null;
    if (selected.size) select([]);
  };
  /** Un clic remplace la photo choisie. `add` (Ctrl, case à cocher) l'ajoute ou la retire ; dès deux photos, tout clic ajoute ou retire. */
  const pick = (uid: string, shift: boolean, add = false) => {
    const many = add || selected.size > 1;
    if (!many && !shift && selected.has(uid)) return; // déjà seule choisie : la saisie en cours dans le panneau reste
    const next = new Set(many || shift ? selected : []);
    const from = shift && anchor.current ? shown.findIndex((s) => s.photo.uid === anchor.current) : -1;
    if (from >= 0) {
      const to = shown.findIndex((s) => s.photo.uid === uid);
      for (const s of shown.slice(Math.min(from, to), Math.max(from, to) + 1)) next.add(s.photo.uid);
    } else if (!next.delete(uid)) next.add(uid);
    anchor.current = uid;
    select(next);
  };

  // --- glisser : la photo saisie, avec toute la sélection si elle en fait partie ---

  const dragged = useRef<string[]>([]);
  const start = (e: React.DragEvent, uid: string) => {
    dragged.current = selected.has(uid) ? shown.map((s) => s.photo.uid).filter((u) => selected.has(u)) : [uid];
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData(TYPE, uid);
    setDrag(true);
  };
  const stop = () => {
    dragged.current = [];
    setDrag(false);
    setOver(null);
  };
  /** Place visée dans la grille : avant la photo `i`, ou après selon la moitié survolée. */
  const spot = (e: React.DragEvent, i: number) => {
    const r = e.currentTarget.getBoundingClientRect();
    return i + ((list ? e.clientY > r.top + r.height / 2 : e.clientX > r.left + r.width / 2) ? 1 : 0);
  };
  const place = (uids: string[], at: number) => {
    let i = at;
    while (i < shown.length && uids.includes(shown[i].photo.uid)) i++;
    const before = shown[i]?.photo.uid ?? null;
    change((d) => d.move(uids, open, before));
  };
  const cell = (uid: string, i: number) => ({
    draggable: !busy,
    onDragStart: (e: React.DragEvent) => start(e, uid),
    onDragEnd: stop,
    onDragOver: (e: React.DragEvent) => {
      if (!dragged.current.length || !orderable) return;
      e.preventDefault();
      e.stopPropagation();
      const at = spot(e, i);
      if (over?.at !== at) setOver({ at });
    },
    onDrop: (e: React.DragEvent) => {
      if (!dragged.current.length || !orderable) return;
      e.preventDefault();
      e.stopPropagation();
      place(dragged.current, spot(e, i));
      stop();
    },
  });
  const target = (key: Key | "new") => ({
    onDragOver: (e: React.DragEvent) => {
      if (!dragged.current.length || key === open) return;
      e.preventDefault();
      if (over?.folder !== key) setOver({ folder: key });
    },
    onDragLeave: () => setOver(null),
    onDrop: (e: React.DragEvent) => {
      if (!dragged.current.length || key === open) return;
      e.preventDefault();
      put(dragged.current, key);
      stop();
    },
  });
  const put = (uids: string[], key: Key | "new") => {
    change((d) => (key === "new" ? d.create(uids).plan : d.move(uids, key)));
    if (key === open) return;
    if (big && uids.includes(big)) setBig(null);
    select([...selected].filter((u) => !uids.includes(u)));
  };

  /** Prépare la suppression ; en grand, on passe à la photo suivante (la précédente après la dernière), sans rien accepter. */
  const remove = () => {
    if (big) {
      const i = shown.findIndex((s) => s.photo.uid === big);
      setBig((shown[i + 1] ?? shown[i - 1])?.photo.uid ?? null);
    }
    change((d) => d.remove(uids));
    anchor.current = null;
    select([...selected].filter((u) => !uids.includes(u)));
  };

  // --- détection : on demande d'abord ce que deviennent les personnes déjà identifiées ---

  const detect = async (on: { uids: string[] } | { folder: Key }, off: boolean) => {
    if (!desk) return;
    const cut = (d: Desk, forget: string[]) => ("uids" in on ? d.detect(on.uids, off, forget) : d.detectFolder(on.folder, off, forget));
    if (!off) return change((d) => cut(d, []));
    setBusy(true);
    try {
      // Les photos lues ici, et pour un dossier celles des sous-dossiers qui le suivent.
      const here = "uids" in on ? on.uids : [...desk.all.keys()].filter((u) => desk.at(u) === on.folder);
      const asked = await Promise.all([
        here.length ? folderEdit.names({ uids: here }) : null,
        "folder" in on && typeof on.folder === "number" ? folderEdit.names({ folder: on.folder }) : null,
      ]);
      const best = asked.filter((a) => !!a).sort((a, b) => b.uids.length - a.uids.length)[0];
      const uids = [...new Set(asked.flatMap((a) => a?.uids ?? []))];
      if (best && uids.length) setAsk({ names: best.names, uids, cut });
      else change((d) => cut(d, []));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const answer = (forget: boolean) => {
    if (ask) change((d) => ask.cut(d, forget ? ask.uids : []));
    setAsk(null);
  };

  // --- enregistrer, fermer ---

  const save = async () => {
    if (!desk || !dirty || busy || running) return;
    setBusy(true);
    setError(null);
    try {
      const body = desk.body();
      const check = await folderEdit.check(body);
      setProblems(check.problems);
      if (!check.problems.length) {
        const done = await folderEdit.save(body);
        leave();
        p.onSaved(done);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const close = async () => {
    if (busy) return;
    const question = {
      title: "Fermer sans enregistrer ?",
      text: "Les modifications préparées seront perdues.",
      action: "Fermer sans enregistrer",
      cancel: "Continuer",
      danger: true,
    };
    if (dirty && !(await askConfirm(question))) return;
    leave();
    p.onClose(named.current);
  };
  /** Un cran en arrière : Échap, ou retour. */
  const up = () => {
    if (ask) setAsk(null);
    else if (review) setReview(false);
    else if (big && faces.selected !== null) faces.select(null);
    else if (big) setBig(null);
    else void close();
  };
  const leave = useBack(() => {
    if (!picking) up(); // la fenêtre des tags est par-dessus
  });
  const drop = async () => {
    const question = {
      title: "Abandonner toutes les modifications ?",
      text: "Tout ce qui a été préparé sera perdu ; les photos restent comme elles sont.",
      action: "Tout abandonner",
      cancel: "Continuer",
      danger: true,
    };
    if (!(await askConfirm(question))) return;
    setPlan(emptyPlan());
    setReview(false);
    if (typeof open === "string") void show(p.folder);
    else select(selected);
  };

  /** Photo vue : ses noms sûrs sont acceptés, comme « Valider, suivante » dans l'atelier. */
  const accept = () => {
    if (!big || !desk || busy || muted) return;
    const { name } = desk.show(big).photo;
    named.current = true; // sans attendre l'écriture : on peut fermer juste après
    faces.accept((why) => setError(`${name}, noms non acceptés : ${why}`));
  };
  /** `seen` : faux quand la touche reste enfoncée, les photos défilent sans être vues. */
  const step = (by: number, seen = true) => {
    const i = shown.findIndex((s) => s.photo.uid === big);
    const next = shown[i + by]?.photo.uid;
    if (i < 0 || !next) return;
    if (by > 0 && seen) accept();
    setBig(next);
    setFormRev((n) => n + 1);
  };

  const keys = useRef<(e: KeyboardEvent) => void>(() => {});
  keys.current = (e) => {
    if (picking) return; // la fenêtre des tags a ses propres touches
    const typing = (e.target as HTMLElement).closest?.("input, select, textarea");
    if (e.key === "Escape") {
      if (typing && !ask && !review) (typing as HTMLElement).blur();
      else up();
    } else if (big && !ask && !typing && (e.key === "ArrowLeft" || e.key === "ArrowRight")) step(e.key === "ArrowLeft" ? -1 : 1, !e.repeat);
  };
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const on = (e: KeyboardEvent) => keys.current(e);
    addEventListener("keydown", on);
    box.current?.focus();
    const { overflow } = document.body.style;
    document.body.style.overflow = "hidden";
    return () => {
      removeEventListener("keydown", on);
      document.body.style.overflow = overflow;
    };
  }, []);

  const mode = (on: boolean) => {
    setList(on);
    store.set("gal.edit.view", on ? "list" : "grid");
  };

  const uids = big ? [big] : shown.map((s) => s.photo.uid).filter((u) => selected.has(u));
  const cut = !!desk?.folderIsOff(open);
  const apart = shown.filter((s) => s.off !== cut).length;
  const folderLines = desk ? foldersChanged(desk) : [];
  const gone = desk?.plan.gone.size ?? 0;
  const edited = changed.length - gone;
  const summary = [edited ? plural(edited, "photo modifiée", "photos modifiées") : "", gone ? plural(gone, "photo à supprimer", "photos à supprimer") : "", folderLines.length ? plural(folderLines.length, "réglage de dossier", "réglages de dossier") : ""]
    .filter(Boolean)
    .join(", ");

  return (
    <div className="dialog-backdrop fe-back">
      <div className="fe" role="dialog" aria-modal="true" aria-labelledby="fe-title" tabIndex={-1} ref={box}>
        <header className="fe-head">
          <div className="fe-name">
            <h1 id="fe-title">Modifier le dossier</h1>
            {root && <div className="at-meta">{[root.name || "Bibliothèque", photos(root.folders.reduce((n, f) => n + f.count, root.count)).toLowerCase()].join(", ")}</div>}
          </div>
          <div className="seg fe-mode" role="radiogroup" aria-label="Affichage">
            {[false, true].map((v) => (
              <label key={String(v)} className={list === v ? "on" : ""}>
                <input type="radio" name="fe-mode" checked={list === v} onChange={() => mode(v)} />
                {v ? "Liste" : "Grille"}
              </label>
            ))}
          </div>
          <button className="icon-btn" aria-label="Fermer" onClick={close}>×</button>
        </header>

        {desk && (
          <div className="fe-body">
            {/* Un clic dans le vide, autour des photos, vide la sélection. */}
            <div className="fe-main" onClick={(e) => { if (!big && (e.target === e.currentTarget || (e.target as HTMLElement).classList.contains("fe-grid"))) clear(); }}>
              <div className="fe-bar">
                <nav className="fe-folders" aria-label="Dossier et sous-dossiers">
                  {desk.folders.map((f) => (
                    <div key={f.key} className={`fe-folder${f.key === open ? " on" : ""}${over?.folder === f.key ? " over" : ""}`} {...target(f.key)}>
                      {f.fresh && (
                        <input
                          aria-label="Nom du nouveau sous-dossier"
                          value={f.name}
                          maxLength={300}
                          autoFocus
                          onFocus={(e) => e.target.select()}
                          onChange={(e) => change((d) => d.rename(f.key, e.target.value), false)}
                        />
                      )}
                      <button aria-pressed={f.key === open} onClick={() => void show(f.key)}>
                        {f.fresh ? "Ouvrir" : f.name || "Bibliothèque"} <span>{fmt(desk.count(f.key))}</span>
                        {desk.folderIsOff(f.key) && <span className="fe-cut">détection coupée</span>}
                      </button>
                      {f.fresh && (
                        <button
                          aria-label={`Renoncer au sous-dossier ${f.name}`}
                          title="Renoncer à ce sous-dossier : ses photos reprennent leur place"
                          onClick={() => {
                            change((d) => d.discard(f.key as string));
                            if (open === f.key) void show(desk.root.id);
                          }}
                        >
                          ×
                        </button>
                      )}
                    </div>
                  ))}
                  <button className={`fe-new${over?.folder === "new" ? " over" : ""}`} onClick={() => put(uids, "new")} disabled={busy} {...target("new")}>
                    Nouveau sous-dossier{drag ? " : déposer ici" : ""}
                  </button>
                </nav>
                {!big && (
                  <>
                    <div className="fe-line">
                      <span>Détection des personnes dans ce dossier</span>
                      <OnOff off={cut} mixed={false} disabled={busy} onChange={(off) => void detect({ folder: open }, off)} />
                      <span className="at-meta">
                        {[apart ? `${plural(apart, "photo réglée", "photos réglées")} autrement` : "", desk.folders.length > 1 && open === desk.root.id ? "les sous-dossiers suivent, sauf réglage contraire" : ""]
                          .filter(Boolean)
                          .join(" ; ")}
                      </span>
                    </div>
                    <div className="fe-line">
                      <button className="mini" disabled={!selected.size} onClick={clear}>Désélectionner</button>
                      <span className="at-meta">Sélectionner</span>
                      {QUICK.map((q) => {
                        const hit = shown.filter(q.test);
                        return (
                          <button key={q.label} className="mini" disabled={!hit.length} onClick={() => select(hit.map((s) => s.photo.uid))}>
                            {q.mark && <Mark of={q.mark} />}
                            {q.label} ({fmt(hit.length)})
                          </button>
                        );
                      })}
                      {orderable && (
                        <button className="mini fe-right" disabled={shown.length < 2} onClick={() => change((d) => d.sortByDate(open))}>
                          Trier par date
                        </button>
                      )}
                    </div>
                  </>
                )}
              </div>

              {!loaded && !error && <p className="fe-empty">Lecture du dossier…</p>}
              {loaded && !shown.length && <p className="fe-empty">Aucune photo dans ce dossier{desk.folders.length > 1 ? " : ouvrez-en un autre ci-dessus" : ""}.</p>}
              {loaded && big && desk.all.has(big) ? (
                <Big
                  shown={shown}
                  uid={big}
                  list={list}
                  faces={faces}
                  busy={busy}
                  onStep={step}
                  onDone={() => {
                    accept();
                    setBig(null);
                    setFormRev((n) => n + 1);
                  }}
                  onOpen={(u) => {
                    setBig(u);
                    setFormRev((n) => n + 1);
                  }}
                  onBack={() => {
                    setBig(null);
                    setFormRev((n) => n + 1);
                  }}
                />
              ) : list ? (
                shown.length > 0 && (
                  <table className="fe-table">
                    <thead>
                      <tr>
                        <th className="c-box"><span className="sr-only">Sélection</span></th>
                        <th className="c-img"><span className="sr-only">Image</span></th>
                        <th>Photo</th><th className="c-marks">Renseigné</th><th>Date</th><th>Lieu</th><th>Tags</th><th>Personnes</th>
                      </tr>
                    </thead>
                    <tbody>
                      {shown.map((s, i) => {
                        const { uid, name } = s.photo;
                        const on = selected.has(uid);
                        const mark = over?.at === i ? " before" : over?.at === shown.length && i === shown.length - 1 ? " after" : "";
                        return (
                          <tr key={uid} className={`${on ? "on" : ""}${mark}`} {...cell(uid, i)} onClick={(e) => pick(uid, e.shiftKey, e.ctrlKey || e.metaKey)}>
                            <td className="c-box" onClick={(e) => { e.stopPropagation(); pick(uid, e.shiftKey, true); }}>
                              <input type="checkbox" checked={on} readOnly aria-label={`Ajouter ${name} à la sélection`} />
                            </td>
                            <td className="c-img">
                              <button aria-label={`Voir ${name} en grand`} title="Voir en grand" onClick={(e) => { e.stopPropagation(); setBig(uid); setFormRev((n) => n + 1); }}>
                                <img src={library.thumb(uid)} alt="" loading="lazy" decoding="async" draggable={false} />
                                {s.photo.video && <VideoMark />}
                              </button>
                            </td>
                            <th scope="row" title={name}>{s.changed && <span className="fe-dot" title="Modifiée" />}{name}</th>
                            <td className="c-marks"><Marks of={s} /></td>
                            <td className={s.date ? "" : "none"}>{showDate(s.date)}</td>
                            <td className={s.place || s.gps ? "" : "none"} title={s.place ?? undefined}>{s.place || showGps(s.gps) || "Sans lieu"}</td>
                            <td className={s.tags.length ? "" : "none"} title={s.tags.map((t) => t.name).join(", ")}>{s.tags.map((t) => t.name).join(", ") || "Sans tag"}</td>
                            <td className={s.names.length ? "" : "none"} title={facesText(s)}>{facesText(s)}</td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                )
              ) : (
                <div className="fe-grid">
                  {shown.map((s, i) => {
                    const { uid, name } = s.photo;
                    const on = selected.has(uid);
                    const mark = over?.at === i ? " before" : over?.at === shown.length && i === shown.length - 1 ? " after" : "";
                    return (
                      <div key={uid} className={`fe-cell${on ? " on" : ""}${mark}`} {...cell(uid, i)}>
                        <div className="fe-img">
                          <img src={library.thumb(uid)} alt="" loading="lazy" decoding="async" draggable={false} />
                          {s.photo.video && <VideoMark />}
                          <button className="fe-pick" aria-pressed={on} aria-label={`Sélectionner ${name}`} onClick={(e) => pick(uid, e.shiftKey, e.ctrlKey || e.metaKey)} onDoubleClick={() => { setBig(uid); setFormRev((n) => n + 1); }} />
                          <button className="fe-check" aria-pressed={on} aria-label={`Ajouter ${name} à la sélection`} title={on ? "Retirer de la sélection" : "Ajouter à la sélection"} onClick={(e) => pick(uid, e.shiftKey, true)}>{on ? "✓" : ""}</button>
                          <button className="fe-zoom" aria-label={`Voir ${name} en grand`} title="Voir en grand" onClick={() => { setBig(uid); setFormRev((n) => n + 1); }}>
                            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                              <path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7" />
                            </svg>
                          </button>
                          {!s.photo.video && (s.names.length > 0 || (!s.off && !s.todo && s.photo.detection.faces > 0)) && <span className="fe-faces">{facesText(s)}</span>}
                        </div>
                        <div className="fe-cap">
                          <span className={s.date ? "" : "none"}>{showDate(s.date)}</span>
                          {s.changed && <span className="fe-mod">modifiée</span>}
                        </div>
                        <Marks of={s} />
                        {(s.place || s.tags.length > 0) && <div className="fe-sub">{[s.place, s.tags.map((t) => t.name).join(", ")].filter(Boolean).join(" · ")}</div>}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>

            <aside className="fe-side" aria-label="Modifications">
              {uids.length ? (
                <EditorPanel
                  key={formRev}
                  desk={desk}
                  uids={uids}
                  single={!!big}
                  open={open}
                  orderable={orderable}
                  busy={busy}
                  faces={big ? faces : null}
                  known={known}
                  onFavour={() => void favour()}
                  accepted={shown.at(-1)?.photo.uid === big ? "Accepté par « Terminer »" : "Accepté en passant à la suivante"}
                  analyzing={running}
                  onAnalyze={(on) => void analyze(on)}
                  onChange={change}
                  onDetect={(off) => void detect({ uids }, off)}
                  onPut={(key) => put(uids, key)}
                  onRemove={remove}
                  onPicking={setPicking}
                />
              ) : (
                <div className="fe-hint">
                  <h2>Aucune photo sélectionnée</h2>
                  <p>
                    Cliquez sur une photo pour la dater, la localiser, la taguer ou régler la détection des personnes. Pour en choisir plusieurs, cochez la case
                    des suivantes ; Majuscule + clic prend toute une suite. Glissez-les entre deux photos pour changer l'ordre, ou sur un sous-dossier pour les ranger.
                  </p>
                  <button className="btn" disabled={!shown.length} onClick={() => select(shown.map((s) => s.photo.uid))}>
                    Sélectionner tout le dossier
                  </button>
                </div>
              )}
            </aside>
          </div>
        )}

        {(error || problems.length > 0) && (
          <div className="fe-problems" role="alert">
            {error && <p className="error">{error}</p>}
            {problems.length > 0 && (
              <>
                <p className="error">À corriger avant d'enregistrer (rien n'a été écrit) :</p>
                <ul>{problems.map((x) => <li key={x}>{x}</li>)}</ul>
              </>
            )}
          </div>
        )}

        {job && (
          <div className="fe-job" role="status">
            {running && <progress max={job.total || 1} value={job.done} aria-label="Avancement de l'analyse" />}
            <span className={job.error ? "error" : ""}>{jobText(job)}</span>
            {running ? (
              <button className="mini" onClick={() => void people.stop().catch(() => {})}>Arrêter</button>
            ) : (
              <button className="mini" onClick={() => setJob(null)}>Masquer</button>
            )}
          </div>
        )}

        <footer className="fe-foot">
          <span className="fe-sum" role="status">{busy ? "Travail en cours…" : summary || (dirty ? "Modifications préparées" : "Aucune modification")}</span>
          <button className="btn" disabled={!dirty} aria-expanded={review} onClick={() => setReview(!review)}>
            {review ? "Masquer le détail" : "Voir le détail"}
          </button>
          <button className="btn" disabled={!dirty || busy} onClick={drop}>Tout abandonner</button>
          <button className="btn primary" disabled={!dirty || busy || running} title={running ? "Possible dès la fin de l'analyse" : undefined} onClick={() => void save()}>Enregistrer</button>
        </footer>

        {review && desk && dirty && (
          <section className="fe-review" aria-label="Détail des modifications">
            {folderLines.map((l) => (
              <div key={l.id} className="fe-item">
                <div className="fe-what"><strong>{l.title}</strong><div>{l.text}</div></div>
                <button className="mini" onClick={() => { change(l.revert); if (l.fresh && open === l.fresh) void show(desk.root.id); }}>Rétablir</button>
              </div>
            ))}
            {changed.map((u) => {
              const lines = desk.describe(u);
              const { photo } = desk.show(u);
              return (
                <div key={u} className="fe-item">
                  <img src={library.thumb(u)} alt="" loading="lazy" />
                  <div className="fe-what">
                    <strong>{photo.name}</strong>
                    {lines.map((l) => <div key={l.what}>{l.what} : <s>{l.before}</s> → {l.after}</div>)}
                  </div>
                  <button className="mini" onClick={() => change((d) => d.revert(u))}>Rétablir</button>
                </div>
              );
            })}
          </section>
        )}

        {ask && (
          <div className="fe-ask">
            <div className="dialog" role="alertdialog" aria-modal="true" aria-labelledby="fe-ask">
              <h2 id="fe-ask">Couper la détection</h2>
              <p className="dialog-sub">Des personnes sont déjà identifiées. Faut-il aussi supprimer ces identifications ?</p>
              <ul className="fe-names">
                {ask.names.map((n) => <li key={n.name}><strong>{n.name}</strong> <span>{photos(n.photos).toLowerCase()}</span></li>)}
              </ul>
              <p className="dialog-sub">
                Garder : les noms et leurs tags restent, et ne seront plus réévalués. Supprimer : les tags écrits par GalWin sont retirés, jamais ceux posés
                à la main. Dans les deux cas, les visages non identifiés disparaissent.
              </p>
              <div className="dialog-actions">
                <button className="btn" onClick={() => setAsk(null)}>Annuler</button>
                <button className="btn" onClick={() => answer(true)}>Supprimer</button>
                <button className="btn primary" autoFocus onClick={() => answer(false)}>Garder</button>
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}

function jobText(j: Job): string {
  if (j.running && j.phase === "models") return "Préparation de la reconnaissance…";
  if (j.running) return `Analyse des personnes : ${fmt(j.done)} / ${photos(j.total).toLowerCase()}, ${plural(j.faces, "visage")}`;
  if (j.error) return `Analyse interrompue : ${j.error}`;
  const read = j.done - j.skipped - j.off - j.failed;
  const bad = j.failed ? ` ${photos(j.failed)} illisible${j.failed > 1 ? "s" : ""} : ${j.failed_examples.join(" ; ")}.` : "";
  return `Analyse ${j.stopped ? "arrêtée" : "terminée"} : ${j.faces ? plural(j.faces, "visage") : "aucun visage"} dans ${photos(read).toLowerCase()}.${bad}`;
}

/** Ce qui change sur les dossiers eux-mêmes. */
function foldersChanged(d: Desk): { id: string; title: string; text: string; revert: (d: Desk) => Plan; fresh?: string }[] {
  return [
    ...d.plan.created.map((c) => ({ id: `new ${c.key}`, title: c.name, text: `Sous-dossier à créer, ${photos(d.count(c.key)).toLowerCase()}`, revert: (x: Desk) => x.discard(c.key), fresh: c.key })),
    ...d.folders
      .filter((f) => f.key in d.plan.folderOff)
      .map((f) => ({
        id: `off ${f.key}`,
        title: f.name || "Bibliothèque",
        text: `Détection des personnes ${d.plan.folderOff[f.key] ? "coupée" : "activée"} pour le dossier`,
        revert: (x: Desk) => {
          const { [f.key]: _gone, ...folderOff } = x.plan.folderOff;
          return { ...x.plan, folderOff, forget: new Set([...x.plan.forget].filter((u) => x.all.has(u) && (x.plan.drafts[u]?.off ?? false))) };
        },
      })),
    ...d.reordered.map((k) => ({
      id: `order ${k}`,
      title: d.name(k),
      text: "Ordre des photos changé : les fichiers seront renumérotés",
      revert: (x: Desk) => {
        const { [k]: _gone, ...orders } = x.plan.orders;
        return { ...x.plan, orders };
      },
    })),
  ];
}

export function OnOff(p: { off: boolean; mixed: boolean; disabled: boolean; onChange: (off: boolean) => void }) {
  return (
    <span className="fe-onoff" role="group" aria-label="Détection des personnes">
      {[false, true].map((v) => {
        const on = !p.mixed && p.off === v;
        return (
          <button key={String(v)} type="button" aria-pressed={on} disabled={p.disabled} onClick={() => !on && p.onChange(v)}>
            {v ? "Coupée" : "Activée"}
          </button>
        );
      })}
    </span>
  );
}

/** Une photo en grand ; le panneau de droite ne porte que sur elle. */
function Big(p: { shown: Shown[]; uid: string; list: boolean; faces: PhotoFaces; busy: boolean; onStep: (by: number) => void; onDone: () => void; onOpen: (uid: string) => void; onBack: () => void }) {
  const i = p.shown.findIndex((s) => s.photo.uid === p.uid);
  const s = p.shown[i];
  const img = useRef<HTMLImageElement>(null);
  const [ready, setReady] = useState<string | null>(null);
  const strip = useRef<HTMLDivElement>(null);
  useEffect(() => {
    strip.current?.querySelector(".on")?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [p.uid]);
  if (!s) return null;
  return (
    <div className="fe-big">
      <div className="fe-line fe-big-head">
        <button className="mini" onClick={p.onBack}>Retour à la {p.list ? "liste" : "grille"}</button>
        <strong>{s.photo.name}</strong>
        <span className="at-meta">{fmt(i + 1)} / {fmt(p.shown.length)}</span>
        <Marks of={s} />
        <span className="fe-right">{!s.photo.video && <FacesToggle faces={p.faces} />}</span>
        {i === p.shown.length - 1 && (
          <button className="btn small primary" disabled={p.busy} title="Accepte les noms sûrs de cette photo, la dernière" onClick={p.onDone}>Terminer</button>
        )}
      </div>
      <div className="fe-stage">
        <button className="icon-btn" aria-label="Photo précédente" disabled={i === 0} onClick={() => p.onStep(-1)}>‹</button>
        <div className="fe-photo">
          {s.photo.video ? (
            <VideoPlayer key={p.uid} src={library.video(p.uid)} poster={library.image(p.uid)} label={s.photo.name} download={library.original(p.uid)} />
          ) : (
            <>
              <img ref={img} key={p.uid} src={library.thumb(p.uid, 1280)} alt={s.photo.name} onLoad={() => setReady(p.uid)} />
              <PhotoFrames img={img} ready={ready === p.uid} faces={p.faces} disabled={p.busy} />
            </>
          )}
        </div>
        <button className="icon-btn" aria-label="Photo suivante" disabled={i === p.shown.length - 1} onClick={() => p.onStep(1)}>›</button>
      </div>
      <div className="fe-strip" ref={strip}>
        {p.shown.map((x) => (
          <button key={x.photo.uid} className={x.photo.uid === p.uid ? "on" : ""} aria-label={`Voir ${x.photo.name}`} onClick={() => p.onOpen(x.photo.uid)}>
            <img src={library.thumb(x.photo.uid)} alt="" loading="lazy" decoding="async" />
            {x.photo.video && <VideoMark />}
          </button>
        ))}
      </div>
    </div>
  );
}
