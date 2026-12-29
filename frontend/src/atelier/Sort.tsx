import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { TwinBadge, TwinDialog, useTwins } from "../duplicates/Twins";
import { fmt, photos as nPhotos } from "../library/api";
import { href } from "../router";
import { atelier, formatGroupDate, type AtelierPhoto, type Group, type LotDetail } from "./api";
import "./atelier.css";
import { useDrag } from "./drag";
import { ExifDialog } from "./ExifDialog";
import { JobBar, useJobs } from "./jobs";
import { Lightbox, Loupe, rememberLot, TileImage, TileSize, useTileSize, WaitingNote } from "./Mosaic";
import { ResetDialog } from "./ResetDialog";
import { useSaver } from "./saver";
import { Steps } from "./Steps";

const LEFT = 270; // quart de tour vers la gauche (rotation horaire de 270°)
const RIGHT = 90;
const NEW = "new"; // zone « Nouveau groupe »
const ASIDE = "aside"; // zone « Mises de côté »

/** Groupe qui contient aussi des photos d'autres lots : montré, mais pas modifiable ici. */
const shared = (g: Group) => g.lots > 1;
/** Ne se modifie pas ici : plusieurs lots, ou retouche commencée (homelab#487). */
const fixed = (g: Group) => shared(g) || g.started;

/** Atelier, étape 2 : le lot groupe par groupe (homelab#486). Clic : sélectionner ; clic droit et flèches : tourner ;
 * glisser (ou les boutons du bas) : changer l'ordre, de groupe, créer un groupe, mettre de côté. Un groupe se nomme dans
 * l'en-tête ou dans sa carte, où le champ s'ouvre dès sa création. */
export function Sort({ id, group }: { id: string; group?: string }) {
  const [data, setData] = useState<LotDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(group ?? null); // groupe affiché
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const { drag, over, grab, zone } = useDrag(); // zones : NEW, ASIDE, identifiant de groupe ou de photo, "end"
  const [zoom, setZoom] = useState<number | null>(null);
  const [exif, setExif] = useState<AtelierPhoto | null>(null);
  const twins = useTwins(); // peut-être déjà dans la bibliothèque (homelab#515)
  const [compare, setCompare] = useState<AtelierPhoto | null>(null);
  const [resetting, setResetting] = useState(false); // annuler la retouche du groupe affiché ?
  const [naming, setNaming] = useState<{ gid: string; at: "head" | "card" } | null>(null); // groupe en train d'être nommé
  const [version, setVersion] = useState(0);
  const [size, setSize] = useTileSize();
  const thumbs = useJobs().find((j) => j.atelier_lots.includes(id) && j.running); // miniatures en préparation (#475)

  const put = useCallback((pid: string, patch: Partial<AtelierPhoto>) => {
    setData((d) => d && { ...d, photos: d.photos.map((p) => (p.id === pid ? { ...p, ...patch } : p)) });
  }, []);
  const saver = useSaver(
    useCallback((p: AtelierPhoto, still) => put(p.id, { v: p.v, rotate: p.rotate, flip: p.flip, ...still }), [put]),
    300,
  );

  // Les déplacements s'affichent tout de suite et partent l'un après l'autre ; l'état du serveur est relu après le
  // dernier. `seq` change à chaque action : une lecture commencée avant elle est refaite, jamais affichée.
  const seq = useRef(0);
  const pending = useRef(0);
  const chain = useRef<Promise<void>>(Promise.resolve());
  const real = useRef(new Map<string, string>()); // groupe créé à l'écran → identifiant donné par le serveur
  const rid = (gid: string) => real.current.get(gid) ?? gid;
  /** Clé stable d'un groupe : la même avant et après la réponse du serveur, pour ne pas perdre un nom en cours de saisie. */
  const keyOf = (gid: string) => [...real.current].find(([, v]) => v === gid)?.[0] ?? gid;

  const { flush } = saver;
  const sync = useCallback(async () => {
    for (;;) {
      const n = seq.current;
      await flush();
      const r = await atelier.lot(id);
      if (pending.current > 0) return; // la dernière action relira
      if (n !== seq.current) continue;
      setData(r);
      if (r.plan_error) setError(`plan.json illisible, à corriger à la main : ${r.plan_error}`);
      setVersion((v) => v + 1);
      return;
    }
  }, [id, flush]);
  useEffect(() => {
    rememberLot(id);
    sync().catch((e) => setError((e as Error).message));
  }, [id, sync]);

  const run = (op: () => Promise<unknown>) => {
    seq.current++;
    pending.current++;
    setError(null);
    chain.current = chain.current.then(async () => {
      try {
        await saver.flush();
        await op();
      } catch (e) {
        setError((e as Error).message);
      }
      pending.current--;
      if (pending.current === 0) await sync().catch((e) => setError((e as Error).message));
    });
  };

  const byId = useMemo(() => new Map(data?.photos.map((p) => [p.id, p])), [data]);
  const groups = data?.groups ?? [];
  const cur = groups.find((g) => g.id === open) ?? groups.find((g) => open && g.id === rid(open)) ?? groups.find((g) => !fixed(g)) ?? groups[0];
  const locked = !!cur && fixed(cur);
  const shown = (cur?.photos ?? []).map((x) => byId.get(x)).filter((p): p is AtelierPhoto => !!p); // celles du lot
  const aside = data?.photos.filter((p) => p.state === "discarded") ?? [];
  const waiting = data?.photos.filter((p) => p.waiting).length ?? 0;
  const picked = shown.filter((p) => selected.has(p.id)).map((p) => p.id); // dans l'ordre du groupe
  const usable = (ids: string[]) => ids.filter((x) => !byId.get(x)?.error);

  // --- sens ---
  const turn = (ids: string[], by: number) => {
    for (const pid of usable(ids)) {
      const p = byId.get(pid)!;
      if (p.video) continue; // gardée telle quelle
      // Photo retournée (miroir) : tourner à gauche à l'écran = tourner à droite avant le miroir.
      const rotate = (p.rotate + (p.flip ? 360 - by : by)) % 360;
      seq.current++;
      put(pid, { rotate });
      saver.queue(pid, { rotate });
    }
  };
  /** Miroir horizontal ; vertical = miroir + demi-tour. */
  const mirror = (p: AtelierPhoto, vertical: boolean) => {
    if (p.error || p.video) return;
    const patch = { flip: !p.flip, rotate: vertical ? (p.rotate + 180) % 360 : p.rotate };
    seq.current++;
    put(p.id, patch);
    saver.queue(p.id, patch);
  };

  // --- déplacements ---
  /** Met des photos dans un groupe (avant `before`, sinon à la fin), dans un nouveau groupe ou de côté. */
  const place = (wanted: string[], target: string, before: string | null = null) => {
    const ids = usable(wanted);
    const to = groups.find((g) => g.id === target);
    if (!data || !ids.length || (to && fixed(to)) || (before && ids.includes(before))) return;
    const moving = new Set(ids);
    const rest = to ? to.photos.filter((x) => !moving.has(x)) : [];
    const at = before ? rest.indexOf(before) : -1;
    const next = at < 0 ? [...rest, ...ids] : [...rest.slice(0, at), ...ids, ...rest.slice(at)];
    if (to && next.join() === to.photos.join()) return; // déjà à cette place

    const fresh = `${NEW}-${seq.current}`;
    let list = groups.map((g) => (g === to ? { ...g, photos: next } : { ...g, photos: g.photos.filter((x) => !moving.has(x)) }));
    if (target === NEW) {
      list.push({ ...BLANK, id: fresh, photos: ids });
      setNaming({ gid: fresh, at: "card" });
    }
    list = list.filter((g) => g.photos.length > 0);
    const state = (p: AtelierPhoto) => (target === ASIDE ? "discarded" : p.state === "discarded" ? "todo" : p.state);
    setData({ ...data, groups: list, photos: data.photos.map((p) => (moving.has(p.id) ? { ...p, state: state(p) } : p)) });
    setSelected(new Set());
    setAnchor(null);

    if (target === ASIDE) run(() => atelier.discard(ids));
    else if (target === NEW) run(async () => real.current.set(fresh, (await atelier.createGroup({ photos: ids })).id));
    else if (to) {
      const coming = ids.filter((x) => !to.photos.includes(x));
      const appended = [...to.photos, ...coming]; // ce que fait l'ajout seul
      run(async () => {
        if (coming.length) await atelier.addToGroup(rid(target), coming);
        if (next.join() !== appended.join()) await atelier.reorder(rid(target), next);
      });
    }
  };
  /** Nomme un groupe ; nom vide : nom provisoire. */
  const rename = (g: Group, text: string) => {
    setNaming(null);
    const label = text.trim().replace(/\s+/g, " ") || null;
    if (label === g.label) return;
    const name = label ? (g.date ? `${g.date} - ${label}` : label) : g.name; // le serveur donne le nom provisoire
    setData((d) => d && { ...d, groups: d.groups.map((x) => (x.id === g.id ? { ...x, label, name } : x)) });
    run(async () => {
      const gid = rid(g.id);
      if (!gid.startsWith(NEW)) await atelier.editGroup(gid, { label }); // sinon, sa création a échoué
    });
  };
  const isNaming = (g: Group, at: "head" | "card") => naming?.at === at && keyOf(naming.gid) === keyOf(g.id);
  /** Reprend une photo mise de côté dans le groupe affiché ; s'il ne se modifie pas ici, au groupe de départ du lot, ou
   * dans un nouveau groupe si sa retouche a commencé. */
  const takeBack = (pid: string) => {
    if (cur) return place([pid], locked ? (groups.find((g) => g.start && !fixed(g))?.id ?? NEW) : cur.id);
    if (byId.get(pid)?.error) return;
    put(pid, { state: "todo" });
    run(() => atelier.patch(pid, { state: "todo" }));
  };
  const refocus = useRef<string | null>(null); // une photo déplacée au clavier garde le focus
  const step = (ids: string[], by: -1 | 1) => {
    if (!cur || !ids.length) return;
    const moving = new Set(ids);
    const rest = cur.photos.filter((x) => !moving.has(x));
    const i = cur.photos.slice(0, cur.photos.findIndex((x) => moving.has(x))).length + by;
    if (i < 0 || i > rest.length) return;
    const keep = new Set(selected);
    refocus.current = (document.activeElement as HTMLElement | null)?.dataset.photo ?? null;
    place(ids, cur.id, rest[i] ?? null);
    setSelected(keep);
  };
  useEffect(() => {
    if (refocus.current) document.querySelector<HTMLElement>(`[data-photo="${refocus.current}"]`)?.focus();
    refocus.current = null;
  }, [data]);

  // --- sélection ---
  const show = (gid: string) => {
    setOpen(gid);
    setSelected(new Set());
    setAnchor(null);
  };
  const pick = (p: AtelierPhoto, range: boolean) => {
    if (locked || p.error) return;
    const next = new Set(selected);
    const a = shown.findIndex((x) => x.id === anchor);
    const b = shown.findIndex((x) => x.id === p.id);
    if (range && a >= 0) for (const x of shown.slice(Math.min(a, b), Math.max(a, b) + 1)) !x.error && next.add(x.id);
    else if (next.has(p.id)) next.delete(p.id);
    else next.add(p.id);
    setSelected(next);
    setAnchor(p.id);
  };

  /** Les flèches et X valent pour toute la sélection, ou pour la photo qui a le focus si elle n'en fait pas partie. */
  const onKey = (e: KeyboardEvent) => {
    const el = e.target as HTMLElement;
    if (zoom !== null || exif || compare || resetting || el.closest("input, textarea, select")) return;
    const k = e.key;
    if (e.ctrlKey || e.metaKey) {
      if (k.toLowerCase() !== "a" || e.altKey || e.shiftKey || locked) return;
      setSelected(new Set(usable(shown.map((p) => p.id))));
      return e.preventDefault();
    }
    const pid = el.closest<HTMLElement>("[data-photo]")?.dataset.photo;
    const on = pid ? byId.get(pid) : undefined;
    const ids = on && !selected.has(on.id) ? [on.id] : picked;
    const arrow = k === "ArrowLeft" ? -1 : k === "ArrowRight" ? 1 : 0;
    if (k === "Escape") setSelected(new Set());
    else if (on && el.dataset.photo && k === "Enter") setZoom(shown.indexOf(on));
    else if (on && el.dataset.photo && k === " ") pick(on, e.shiftKey);
    else if (locked || !ids.length) return;
    else if (arrow && e.altKey) step(ids, arrow);
    else if (arrow) turn(ids, arrow < 0 ? LEFT : RIGHT);
    else if (k === "x" || k === "X" || k === "Delete") place(ids, ASIDE);
    else return;
    e.preventDefault();
  };
  const keys = useRef(onKey);
  keys.current = onKey;
  useEffect(() => {
    const on = (e: KeyboardEvent) => keys.current(e);
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  }, []);

  /** Plusieurs groupes : Retoucher s'ouvre sur leur liste ; un seul : directement sur lui. */
  const retouch = () => href({ name: "atelier-edit", id, group: groups.length === 1 && cur ? rid(cur.id) : undefined });
  /** Retoucher s'ouvre une fois tout enregistré : le groupe y est relu. */
  const goRetouch = async (e: React.MouseEvent) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    await chain.current;
    await saver.flush();
    location.hash = retouch();
  };

  if (!data) return <><Steps current="sort" lotId={id} />{error && <main className="page"><p className="error">{error}</p></main>}</>;

  const tile = (p: AtelierPhoto, i: number) => {
    const on = selected.has(p.id);
    const free = !locked && !p.error;
    return (
      <div
        key={p.id}
        data-photo={p.id}
        role="button"
        tabIndex={0}
        aria-pressed={on}
        className={`at-tile${on ? " on" : ""}${drag.includes(p.id) ? " dragging" : ""}${over === p.id ? " drop" : ""}${p.error ? " bad" : ""}${locked ? " locked" : ""}`}
        aria-label={`${p.name}, photo ${i + 1}${p.rotate ? `, tournée de ${p.rotate}°` : ""}${p.state === "checked" ? ", validée" : ""}`}
        title={p.error ? `JSON illisible : ${p.error}` : p.name}
        onClick={(e) => pick(p, e.shiftKey)}
        onContextMenu={(e) => {
          e.preventDefault();
          if (free) turn([p.id], RIGHT);
        }}
        {...grab(free ? usable(on ? picked : [p.id]) : [])}
        {...zone(p.id, (ids) => place(ids, cur.id, p.id), !locked)}
      >
        <TileImage photo={p} />
        <span className="at-num">{i + 1}</span>
        <span className="at-tile-tools" onClick={(e) => e.stopPropagation()}>
          <button className="at-tool full" aria-label={`Agrandir ${p.name}`} title="Agrandir" onClick={() => setZoom(i)}>
            <Loupe />
          </button>
          <button className="at-tool info" aria-label={`Données EXIF de ${p.name}`} title="Données EXIF" onClick={() => setExif(p)}>
            i
          </button>
          {free && (
            <button className="at-tool aside" aria-label={`Mettre ${p.name} de côté`} title="Mettre de côté" onClick={() => place([p.id], ASIDE)}>
              ✕
            </button>
          )}
        </span>
        <TwinBadge photo={p} twins={twins.of(p.id)} onOpen={() => setCompare(p)} />
        {p.state === "checked" && <span className="at-tile-ok" title="Validée à l'étape Retoucher">✓</span>}
      </div>
    );
  };

  const total = groups.reduce((n, g) => n + g.photos.filter((x) => byId.has(x)).length, 0);
  const others = groups.filter((g) => g !== cur && !fixed(g));
  return (
    <>
      <Steps current="sort" lotId={id} version={version} />
      <div className="at-split at-sort" style={{ "--tile": `${size}px` } as React.CSSProperties}>
        <main className="at-sort-main">
          <header className="at-mhead">
            <a className="btn small" href={href({ name: "atelier" })}>← Lots</a>
            <div className="at-vtitle">
              <span className="at-sort-name">
                {cur && isNaming(cur, "head") ? (
                  <NameField key={keyOf(cur.id)} group={cur} onSave={(v) => rename(cur, v)} onCancel={() => setNaming(null)} />
                ) : (
                  <>
                    {cur ? cur.name : data.lot.name}
                    {cur && !cur.label && <span className="at-temp">nom provisoire</span>}
                    {cur && !locked && <button className="btn small" onClick={() => setNaming({ gid: cur.id, at: "head" })}>{cur.label ? "Renommer" : "Nommer"}</button>}
                  </>
                )}
              </span>
              <span className="at-meta">
                {cur
                  ? `Lot ${data.lot.name} · ${nPhotos(shown.length)}${shared(cur) ? ` de ce lot sur ${fmt(cur.photos.length)}` : ""} · ${dateOf(cur)}`
                  : waiting ? "Plus aucun groupe dans ce lot" : "Toutes les photos sont mises de côté"}
              </span>
            </div>
            {saver.label && <span className={`at-save${saver.status === "error" ? " error" : ""}`} role="status">{saver.label}</span>}
            {thumbs && <JobBar job={thumbs} />}
            <TileSize size={size} onChange={setSize} />
            {cur && <a className="btn primary" href={retouch()} onClick={goRetouch}>Suite : retoucher →</a>}
          </header>
          {error && <p className="error at-sort-note">{error}</p>}
          {waiting > 0 && <p className="at-meta at-sort-note"><WaitingNote n={waiting} /></p>}
          {twins.missing && (
            <p className="at-meta at-sort-note">Pour savoir si une photo est déjà dans la bibliothèque, lancez une première fois « Mettre à jour l'index », dans Explorer.</p>
          )}
          {cur && locked && (
            <p className="at-inbox at-sort-note">
              <span className="at-grow">
                {cur.started ? "La retouche de ce groupe a commencé" : "Ce groupe contient aussi des photos d'autres lots"} : il ne se modifie plus ici.
                {shared(cur) && ` Annuler sa retouche en fait un groupe par lot (il en réunit ${cur.lots}).`}
              </span>
              <button className="btn small" onClick={() => setResetting(true)}>Annuler la retouche…</button>
            </p>
          )}

          <section
            className={`at-mosaic at-sort-photos${over === "end" ? " drop-end" : ""}`}
            aria-label="Photos du groupe, dans l'ordre"
            {...zone("end", (ids) => (cur ? place(ids, cur.id) : ids.forEach(takeBack)), !locked)}
          >
            {shown.map(tile)}
            {!cur && aside.length > 0 && <div className="at-empty">Glissez ou cliquez une photo mise de côté pour la reprendre.</div>}
          </section>

          <footer className="at-mfoot">
            {picked.length > 0 && (
              <div className="at-row">
                <strong>{picked.length > 1 ? `${fmt(picked.length)} sélectionnées` : "1 sélectionnée"}</strong>
                <button className="btn small primary" onClick={() => place(picked, NEW)}>Nouveau groupe</button>
                {others.length > 0 && (
                  <select className="at-input at-sort-move" aria-label="Déplacer la sélection vers un groupe" value="" onChange={(e) => place(picked, e.target.value)}>
                    <option value="">Déplacer vers…</option>
                    {others.map((g) => <option key={g.id} value={g.id}>{g.name}</option>)}
                  </select>
                )}
                <button className="btn small" onClick={() => place(picked, ASIDE)}>Mettre de côté</button>
                <button className="btn small" onClick={() => setSelected(new Set())}>Désélectionner</button>
              </div>
            )}
            <span className="at-meta">
              <strong>Clic</strong> sélectionner · <kbd>Maj</kbd> + clic une plage · <strong>clic droit</strong> tourner à droite · <kbd>←</kbd> <kbd>→</kbd>{" "}
              tourner · <kbd>Alt</kbd> + <kbd>←</kbd> <kbd>→</kbd> déplacer · <kbd>X</kbd> mettre de côté · <kbd>Entrée</kbd> agrandir
            </span>
          </footer>
        </main>

        <aside className="at-right at-sort-side" aria-label="Groupes du lot">
          <button
            className={`at-newzone${over === NEW ? " drop" : ""}`}
            disabled={!picked.length && !drag.length}
            onClick={() => place(picked, NEW)}
            {...zone(NEW, (ids) => place(ids, NEW))}
          >
            <span className="at-newzone-title">+ Nouveau groupe</span>
            <span className="at-meta">
              {drag.length
                ? `Déposer ici ${drag.length > 1 ? `les ${drag.length} photos` : "la photo"}`
                : picked.length
                  ? `Déposer ici, ou cliquer pour grouper ${picked.length > 1 ? `les ${picked.length}` : "la photo"}`
                  : "Déposer ici une photo ou la sélection"}
            </span>
          </button>
          <div className="at-sort-scroll">
          <div className="at-section-head">
            <h2>Groupes du lot</h2>
            <span>{fmt(groups.length)} · {nPhotos(total)}</span>
          </div>
          {groups.map((g) => {
            const mine = g.photos.map((x) => byId.get(x)).filter((p): p is AtelierPhoto => !!p);
            const done = mine.filter((p) => p.state === "checked").length;
            const editing = isNaming(g, "card");
            const minis = <span className="at-gcard-thumbs">{mine.slice(0, 4).map((p) => <span key={p.id}><TileImage photo={p} /></span>)}</span>;
            const infos = (
              <>
                <span className="at-meta">{nPhotos(mine.length)}{g.started && " · en retouche"}{done > 0 && ` · ${fmt(done)} validée(s)`}{shared(g) && ` · ${g.lots} lots`}</span>
                <span className="at-meta">{g.date ? formatGroupDate(g.date) : "sans date"}</span>
              </>
            );
            return (
              <div key={keyOf(g.id)} className="at-gcard-box" {...zone(g.id, (ids) => place(ids, g.id), !fixed(g))}>
                {editing ? (
                  <div className={`at-gcard${g === cur ? " on" : ""}${over === g.id ? " drop" : ""}`}>
                    {minis}
                    <span className="at-gcard-text">
                      <NameField group={g} onSave={(v) => rename(g, v)} onCancel={() => setNaming(null)} />
                      {infos}
                    </span>
                  </div>
                ) : (
                  <button
                    className={`at-gcard${g === cur ? " on" : ""}${over === g.id ? " drop" : ""}${fixed(g) ? "" : " named"}`}
                    aria-pressed={g === cur}
                    title={shared(g) ? "Contient aussi des photos d'autres lots : ne se modifie pas ici" : g.started ? "Retouche commencée : ne se modifie plus ici" : undefined}
                    onClick={() => show(g.id)}
                  >
                    {minis}
                    <span className="at-gcard-text">
                      <span className="at-name" title={g.name}>{g.name}</span>
                      {infos}
                    </span>
                  </button>
                )}
                {!editing && !fixed(g) && (
                  <button className="at-gcard-edit" aria-label={`${g.label ? "Renommer" : "Nommer"} le groupe ${g.name}`} title={g.label ? "Renommer" : "Nommer"} onClick={() => setNaming({ gid: g.id, at: "card" })}>
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M4 20l1-4L16.5 4.5l3 3L8 19z" />
                    </svg>
                  </button>
                )}
              </div>
            );
          })}
          <section className={`at-sort-aside${over === ASIDE ? " drop" : ""}`} aria-label="Photos mises de côté" {...zone(ASIDE, (ids) => place(ids, ASIDE))}>
            <div className="at-section-head">
              <h2>Mises de côté</h2>
              <span>{nPhotos(aside.length)}</span>
            </div>
            {aside.length > 0 && (
              <div className="at-sort-asides">
                {aside.map((p) => (
                  <div
                    key={p.id}
                    role="button"
                    tabIndex={0}
                    className={`at-tile out${drag.includes(p.id) ? " dragging" : ""}`}
                    aria-label={`Reprendre ${p.name}`}
                    title={`Reprendre ${p.name}`}
                    onClick={() => takeBack(p.id)}
                    onKeyDown={(e) => {
                      if (e.key !== "Enter" && e.key !== " ") return;
                      e.preventDefault();
                      takeBack(p.id);
                    }}
                    {...grab(usable([p.id]))}
                  >
                    <TileImage photo={p} />
                  </div>
                ))}
              </div>
            )}
            <span className="at-meta">{aside.length ? "Non exportées. Cliquer ou glisser pour reprendre une photo." : "Glisser une photo ici pour l'écarter."}</span>
          </section>
          </div>
        </aside>
      </div>

      {resetting && cur && (
        <ResetDialog
          name={cur.name}
          lots={cur.lots}
          checked={shown.filter((p) => p.state === "checked").length}
          onClose={() => setResetting(false)}
          onConfirm={() => {
            setResetting(false);
            run(() => atelier.resetGroup(rid(cur.id)));
          }}
        />
      )}
      {exif && <ExifDialog photo={exif} onClose={() => setExif(null)} />}
      {compare && (
        <TwinDialog
          photo={compare}
          twins={twins.of(compare.id)}
          onClose={() => setCompare(null)}
          onAside={locked || compare.error ? undefined : () => {
            place([compare.id], ASIDE);
            setCompare(null);
          }}
        />
      )}
      {zoom !== null && shown.length > 0 && (
        <Lightbox
          list={shown}
          index={Math.min(zoom, shown.length - 1)}
          onIndex={setZoom}
          onClose={() => setZoom(null)}
          onKey={(e, p) => {
            if (locked) return false;
            if (e.key === "r" || e.key === "R") turn([p.id], e.shiftKey ? LEFT : RIGHT);
            else if (e.key === "x" || e.key === "X") place([p.id], ASIDE);
            else return false;
            return true;
          }}
          actions={locked ? undefined : (p) => (
            <>
              {!p.video && (
                <>
                  <button className="btn" onClick={() => turn([p.id], LEFT)}>↺ Gauche</button>
                  <button className="btn" onClick={() => turn([p.id], RIGHT)}>↻ Droite</button>
                  <button className="btn" onClick={() => mirror(p, false)} title="Miroir horizontal">⇆ Inverser</button>
                  <button className="btn" onClick={() => mirror(p, true)} title="Miroir vertical">⇅ Inverser</button>
                </>
              )}
              <button className="btn" onClick={() => place([p.id], ASIDE)}>✕ Mettre de côté</button>
            </>
          )}
        />
      )}
    </>
  );
}

/** Nom d'un groupe : Entrée ou clic ailleurs enregistre, Échap annule. */
function NameField(p: { group: Group; onSave: (text: string) => void; onCancel: () => void }) {
  const [text, setText] = useState(p.group.label ?? "");
  const closed = useRef(false); // Entrée puis la perte du focus : une seule fois
  const close = (fn: () => void) => {
    if (closed.current) return;
    closed.current = true;
    fn();
  };
  return (
    <input
      className="at-input strong at-sort-naming"
      aria-label="Nom du groupe"
      placeholder={p.group.label ? "Nom du groupe" : `${p.group.name} (provisoire)`}
      maxLength={80}
      autoFocus
      value={text}
      onFocus={(e) => e.target.select()}
      onChange={(e) => setText(e.target.value)}
      onBlur={() => close(() => p.onSave(text))}
      onKeyDown={(e) => {
        if (e.key === "Enter" && !e.nativeEvent.isComposing) close(() => p.onSave(text));
        else if (e.key === "Escape") close(p.onCancel);
        else return;
        e.preventDefault();
      }}
    />
  );
}

/** Groupe tout juste créé, en attendant la réponse du serveur. */
const BLANK: Group = {
  id: NEW, name: "Nouveau groupe", path: null, start: false, date: null, date_origin: null, label: null, options: null, place: null, geo: null,
  tags: [], photos: [], missing: [], started: false, unchecked: 0, lots: 1, raw: 0, exists: false, first: 1, blocked: [],
};

const dateOf = (g: Group) =>
  !g.date ? "sans date" : g.date_origin === "group" ? formatGroupDate(g.date) : `${formatGroupDate(g.date)}, date de la 1re photo`;
