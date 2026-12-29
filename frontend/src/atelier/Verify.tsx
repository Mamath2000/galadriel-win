import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { askConfirm, type Question } from "../confirm";
import { TwinDialog, TwinNote, useTwins } from "../duplicates/Twins";
import type { TagRef } from "../library/api";
import "../library/editor.css";
import { mirrorH, mirrorV, turn, type Orient, type Turn } from "../library/orient";
import { useKnownTags, withUsedTags } from "../library/tags";
import { href, type Route } from "../router";
import { atelier, optionsText, PRESETS, sharedMeta, shortDay, STATE_LABEL, type AtelierPhoto, type CropRatio, type PhotoPatch, type Point, type RawWb } from "./api";
import "./atelier.css";
import { CropTool } from "./CropTool";
import { fixedFrame, framePortrait, hasRatio, INSET, startFrame, startNeedsSize, straighten, tilt } from "./crop";
import { ExifDialog } from "./ExifDialog";
import { AtelierVideo, Result, TileImage, useGroup } from "./Mosaic";
import { Properties, type Draft } from "./Properties";
import { ResetDialog } from "./ResetDialog";
import { useSaver } from "./saver";
import { Steps } from "./Steps";
import { TagZone } from "./TagZone";
import { FaceFrames, FacePanel, useAtelierFaces } from "../people/AtelierFaces";

const FRAMES: { value: CropRatio | null; label: string; title: string }[] = [
  { value: "orig", label: "Origine", title: "Proportion de la photo : le cadre se réduit sans la déformer" },
  { value: "3:2", label: "3:2", title: "Tirage 10×15" },
  { value: "4:3", label: "4:3", title: "Classique" },
  { value: "1:1", label: "1:1", title: "Carré" },
  { value: "16:9", label: "16:9", title: "Panoramique" },
  { value: null, label: "Dynamique", title: "Quatre coins libres" },
];
const WBS: { value: RawWb; label: string; title: string }[] = [
  { value: "camera", label: "Appareil", title: "Balance des blancs de la prise de vue" },
  { value: "auto", label: "Auto", title: "Moyenne grise : les couleurs se compensent" },
  { value: "daylight", label: "Jour", title: "Lumière du jour, sans correction" },
];
/** Export sans ré-encodage : EXIF gardé, JPEG, ni recadré ni en noir et blanc. */
const copiesAsIs = (p: AtelierPhoto) => p.kind === "phone" && (p.source ?? (p.has_jpeg ? "jpeg" : "raw")) === "jpeg" && !p.corners && !p.bw;
const fmtEv = (ev: number) => (ev === 0 ? "0 EV" : `${ev > 0 ? "+" : "−"}${Math.abs(ev).toString().replace(".", ",")} EV`);

/** Atelier, étape 3 : un groupe photo par photo, dans son ordre — cadre, couleurs, propriétés, tags. Rien n'est envoyé
 * pendant la retouche d'une photo : on enregistre en la quittant (homelab#498). « Valider, suivante » rend la photo vérifiée : seules les vérifiées s'exportent. Une photo jamais recadrée part du cadre
 * que donnent les options du groupe (homelab#488) ; un cadre existant n'est jamais recalculé. */
export function Verify({ id, group: gid, n }: { id: string; group: string; n?: number }) {
  // avec les photos mises de côté pendant la retouche : grisées dans la bande, on peut les reprendre
  const { group, list, error, setError, put, reload } = useGroup(gid, true);
  const [idx, setIdx] = useState<number | null>(null); // rang dans le groupe
  const [resetting, setResetting] = useState<{ busy: boolean; error: string | null } | null>(null); // annuler la retouche ?
  const [natural, setNatural] = useState<{ id: string; size: [number, number] } | null>(null);
  const detected = useRef(new Map<string, Point[] | null>()); // bords détectés (cette session)
  const edges = useRef(new Map<string, Promise<Point[] | null>>()); // détections lancées, aussi pour la photo suivante
  const [framed, setFramed] = useState<ReadonlySet<string>>(new Set()); // cadre de départ déjà posé (cette session)
  const lastBw = useRef(false); // noir et blanc de la photo précédente, repris pour des numérisations
  const draft = useRef<Draft | null>(null); // saisie en cours dans « Modifier »
  const tagInput = useRef<HTMLInputElement>(null);
  const [preview, setPreview] = useState<number | null>(null); // ouverte : jeton d'actualisation de l'image
  const [exif, setExif] = useState(false); // toutes les données EXIF (homelab#489)
  const twins = useTwins(); // peut-être déjà dans la bibliothèque (homelab#515)
  const [compare, setCompare] = useState(false);
  const loaded = useKnownTags(true);
  const known = useMemo(() => withUsedTags(loaded, list?.flatMap((p) => p.tags) ?? []), [loaded, list]);
  const saver = useSaver(useCallback((p: AtelierPhoto, still: PhotoPatch | undefined) => put(p.id, { ...p, ...still }), [put]), null);
  const [copying, setCopying] = useState(false);

  const keptIdx = list?.map((p, i) => (p.state !== "discarded" ? i : -1)).filter((i) => i >= 0) ?? [];
  // Photo de départ : le rang demandé (ou la suivante gardée), sinon la première à valider.
  useEffect(() => {
    if (!list || idx !== null) return;
    const want = n ?? list.findIndex((p) => p.state === "todo");
    setIdx(keptIdx.find((i) => i >= Math.max(0, want)) ?? keptIdx[0] ?? 0);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [list]);

  const photo = idx !== null ? list?.[idx] : undefined;
  const aside = photo?.state === "discarded"; // mise de côté : montrée grisée, seulement à reprendre
  const editable = !!photo && !photo.error && !aside;
  const faces = useAtelierFaces(photo?.video ? undefined : photo, saver.flush); // personnes (GalWin)
  const size = natural && photo && natural.id === photo.id ? natural.size : null;
  const pos = idx !== null ? keptIdx.indexOf(idx) : -1;
  const prev = pos > 0 ? list?.[keptIdx[pos - 1]] : undefined;

  const options = group?.options ?? PRESETS.phone;
  // Cadre de départ à poser : photo à valider, jamais recadrée. D'ici là, elle ne se valide pas.
  const unframed = (p: AtelierPhoto) => p.state === "todo" && !p.error && !p.video && !p.corners && !p.crop_ratio && !framed.has(p.id);
  const toFrame = !!photo && unframed(photo);

  const edit = useCallback(
    (patch: PhotoPatch) => {
      if (!photo || photo.error) return;
      if ("corners" in patch || "crop_ratio" in patch) setFramed((f) => (f.has(photo.id) ? f : new Set(f).add(photo.id)));
      put(photo.id, patch);
      saver.queue(photo.id, patch);
    },
    [photo, put, saver],
  );

  /** Enregistre la saisie en cours dans « Modifier » ; faux si elle est invalide : on reste sur la photo. */
  const commitDraft = useCallback((): boolean => {
    const patch = draft.current?.();
    if (patch === null) return false;
    if (patch && Object.keys(patch).length) edit(patch);
    return true;
  }, [edit]);

  const go = useCallback(
    (i: number | undefined) => {
      if (i === undefined || !list?.[i] || !commitDraft()) return;
      if (photo && !photo.video) lastBw.current = photo.bw;
      saver.flush();
      setIdx(i);
      history.replaceState(null, "", href({ name: "atelier-edit", id, group: gid, n: i }));
    },
    [list, photo, saver, id, gid, commitDraft],
  );
  // ‹ › : photo gardée voisine, y compris depuis une photo mise de côté (hors de `keptIdx`)
  const neighbour = (d: -1 | 1) =>
    d > 0 ? keptIdx.find((i) => i > (idx ?? -1)) : [...keptIdx].reverse().find((i) => i < (idx ?? 0));
  const step = (d: -1 | 1) => go(neighbour(d));

  // Aperçu rapide : les deux photos suivantes se chargent pendant qu'on retouche celle-ci (un RAW se développe en 1 à 2 s).
  const ahead = [list?.[keptIdx[pos + 1]], list?.[keptIdx[pos + 2]]].filter((p): p is AtelierPhoto => !!p && !p.error);
  const aheadKey = ahead.map((p) => atelier.image(p.id, p.raw)).join(" ");
  useEffect(() => {
    const imgs = aheadKey ? aheadKey.split(" ").map((src) => Object.assign(new Image(), { src })) : [];
    return () => {
      for (const i of imgs) i.src = ""; // photo quittée avant la fin : on n'attend plus
    };
  }, [aheadKey]);

  const edgesOf = useCallback((pid: string) => {
    const hit = edges.current.get(pid);
    if (hit) return hit;
    const p = atelier.detect(pid, "auto").then((r) => r.corners);
    p.catch(() => edges.current.delete(pid)); // à retenter
    edges.current.set(pid, p);
    return p;
  }, []);
  // Détection de la photo suivante d'avance : son cadre est prêt à son affichage.
  const nextId = options.detect && ahead[0] && unframed(ahead[0]) ? ahead[0].id : null;
  useEffect(() => {
    if (nextId && !toFrame) edgesOf(nextId).catch(() => {});
  }, [nextId, toFrame, edgesOf]);

  // Cadre de départ, selon les options du groupe : chaque photo a le sien, rien n'est repris de la précédente. Quitter la
  // photo avant la fin de la détection ne change rien : elle sera cadrée à son retour à l'écran.
  useEffect(() => {
    if (!photo || !toFrame || (startNeedsSize(options) && !size)) return;
    let live = true;
    const place = (found: Point[] | null) => {
      if (!live) return;
      detected.current.set(photo.id, found);
      const start = startFrame(options, found, photo.rotate, size);
      const patch: PhotoPatch = { ...start };
      // Numérisations : le noir et blanc de la précédente est repris.
      if (photo.kind === "scans" && lastBw.current && !photo.bw) patch.bw = true;
      setFramed((f) => new Set(f).add(photo.id));
      if (!start.crop_ratio && !start.corners && !patch.bw) return; // coins libres, image entière : rien à enregistrer
      put(photo.id, patch);
      saver.queue(photo.id, patch);
    };
    if (!options.detect) place(null);
    else
      edgesOf(photo.id).then(place, (e) => {
        if (!live) return;
        setError(`Détection des bords impossible (${(e as Error).message}) : placez le cadre à la main.`);
        place(null);
      });
    return () => {
      live = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [photo?.id, photo?.rotate, toFrame, size, options]);

  // Cadre fixe qui n'a pas (ou plus) sa proportion : refait dans les bords détectés ou le cadre actuel.
  useEffect(() => {
    if (!photo?.crop_ratio || !photo.corners || !size || photo.error || photo.state !== "todo") return;
    if (hasRatio(photo.corners, photo.rotate, photo.crop_ratio, size)) return;
    const d = detected.current.get(photo.id);
    edit({ corners: fixedFrame(d ?? photo.corners, photo.rotate, photo.crop_ratio, size, undefined, d ? INSET : 0) });
  }, [photo, size, edit]);

  const chooseFrame = (ratio: CropRatio | null) => {
    if (!photo) return;
    if (!ratio || !size) return edit({ crop_ratio: ratio });
    // Bords détectés, ou coins libres posés sur les bords du tirage : le cadre se place dedans, avec la marge.
    const d = detected.current.get(photo.id);
    const edges = d ?? (!photo.crop_ratio ? photo.corners : null);
    edit({ crop_ratio: ratio, corners: fixedFrame(edges ?? photo.corners, photo.rotate, ratio, size, undefined, edges ? INSET : 0) });
  };
  const turnFrame = () => {
    if (!photo?.crop_ratio || !size) return;
    const d = detected.current.get(photo.id) ?? null;
    edit({ corners: fixedFrame(d, photo.rotate, photo.crop_ratio, size, !framePortrait(photo.corners, photo.rotate, size), d ? INSET : 0) });
  };
  const detect = async () => {
    if (!photo || photo.error) return;
    try {
      const { corners } = await atelier.detect(photo.id, "auto");
      detected.current.set(photo.id, corners);
      const framed = photo.crop_ratio && size && corners ? fixedFrame(corners, photo.rotate, photo.crop_ratio, size, undefined, INSET) : corners;
      if (corners) edit({ corners: framed });
      if (!corners) setError("Aucun bord net trouvé : placez le cadre à la main.");
      else setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const setTags = (tags: TagRef[]) => edit({ tags });
  const addPrevTags = (): PhotoPatch => {
    if (!photo || !prev) return {};
    const add = newTags(prev, photo);
    return add.length ? { tags: [...photo.tags, ...add] } : {};
  };
  const samePrev = () => {
    const patch = addPrevTags();
    if (patch.tags) edit(patch);
  };

  /** `patch` : à enregistrer avec la validation (tags de la précédente). */
  const validate = (patch: PhotoPatch = {}) => {
    if (!photo || photo.error || toFrame || !commitDraft()) return;
    faces.accept();
    if (photo.state !== "checked") patch = { ...patch, state: "checked" };
    if (Object.keys(patch).length) edit(patch);
    // La prochaine à valider : après celle-ci, sinon depuis le début du groupe.
    const todo = keptIdx.filter((i) => i !== idx && list?.[i].state === "todo");
    const next = todo.find((i) => i > (idx ?? 0)) ?? todo[0];
    if (next !== undefined) go(next);
    else saver.flush();
  };
  /** Le bouton principal et Entrée : valider, puis fermer quand tout l'est. */
  const primary = (patch: PhotoPatch = {}) => {
    if (aside) return takeBack();
    const done = keptIdx.every((i) => list?.[i].state === "checked");
    if (done && !Object.keys(patch).length) void open({ name: "atelier-edit", id });
    else validate(patch);
  };
  /** Loupe : enregistre d'abord, pour que l'aperçu montre exactement l'état courant. */
  const openPreview = async () => {
    if (!photo || photo.error) return;
    await saver.flush();
    setPreview(Date.now());
  };
  /** Reprend la photo mise de côté : elle revient à sa place dans le groupe, à retoucher et valider. */
  const takeBack = () => {
    if (!photo || photo.error || !aside) return;
    edit({ state: "todo" });
    saver.flush();
  };
  const putAside = () => {
    if (!photo || photo.error || aside || !commitDraft()) return;
    edit({ state: "discarded" });
    go(keptIdx[pos + 1] ?? keptIdx[pos - 1]);
    saver.flush(); // dernière photo du groupe : aucune autre où aller
  };
  /** Double la photo et ouvre la copie, à recadrer (homelab#495). */
  const duplicate = async () => {
    if (!photo || photo.error || photo.video || toFrame || copying || !commitDraft()) return;
    setCopying(true);
    try {
      await saver.flush();
      const copy = await atelier.duplicate(photo.id);
      const i = (await reload()).findIndex((p) => p.id === copy.id);
      if (i >= 0) {
        setIdx(i);
        history.replaceState(null, "", href({ name: "atelier-edit", id, group: gid, n: i }));
      }
      setError(null);
    } catch (e) {
      setError((e as Error).message);
    }
    setCopying(false);
  };

  // Raccourcis : ignorés dans un champ de saisie et avec Ctrl / Alt / Cmd.
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (resetting || exif || compare) return;
      const t = e.target as HTMLElement;
      if (e.ctrlKey || e.metaKey || e.altKey || t.closest("input, textarea, select, button, [contenteditable]")) return;
      const k = e.key;
      if (k === "ArrowLeft") step(-1);
      else if (k === "ArrowRight") step(1);
      else if (k === "Enter") !e.repeat && primary(e.shiftKey ? addPrevTags() : {});
      else if (k === "x" || k === "X") putAside();
      else if ((k === "b" || k === "B") && photo && !photo.video) edit({ bw: !photo.bw });
      else if (k === "t" || k === "T") tagInput.current?.focus();
      else if (k === "p" || k === "P") samePrev();
      else if ((k === "i" || k === "I") && photo) setExif(true);
      else return;
      e.preventDefault();
    };
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  });

  /** Change d'écran une fois tout enregistré : l'écran suivant relit l'atelier. */
  const open = async (route: Route) => {
    if (!commitDraft()) return;
    await saver.flush();
    location.hash = href(route);
  };
  /** « Valider tout le groupe » : les photos restantes, sans les ouvrir, puis retour aux groupes du lot. */
  const checkAll = async (left: number) => {
    if (!commitDraft() || !(await askConfirm(checkAllQuestion(left)))) return;
    await saver.flush();
    try {
      const { failed } = await atelier.checkGroup(gid);
      if (failed.length) setError(`${failed.length} photo(s) non validée(s) : ${failed[0].error}`);
      else location.hash = href({ name: "atelier-edit", id });
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const leave = (route: Route) => async (e: React.MouseEvent) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    await open(route);
  };
  const reset = async () => {
    setResetting({ busy: true, error: null });
    try {
      await saver.flush();
      await atelier.resetGroup(gid);
      location.hash = href({ name: "atelier-lot", id, group: gid });
    } catch (e) {
      setResetting({ busy: false, error: (e as Error).message });
    }
  };

  if (error && !list) return <><Steps current="edit" lotId={id} /><main className="page"><p className="error">{error}</p></main></>;
  if (!list || !group) return <Steps current="edit" lotId={id} />;
  if (!photo)
    return (
      <>
        <Steps current="edit" lotId={id} />
        <main className="page">
          <div className="notice">
            Plus aucune photo à retoucher dans ce groupe. <a href={href({ name: "atelier-edit", id })}>Groupes du lot</a>
          </div>
        </main>
      </>
    );

  const source = photo.source ?? (photo.has_jpeg ? "jpeg" : "raw"); // fichier effectivement utilisé
  const kept = keptIdx.map((i) => list[i]);
  const checked = kept.filter((p) => p.state === "checked").length;
  const allDone = checked === kept.length;
  const others = kept.some((p) => p.id !== photo.id && p.state === "todo"); // d'autres restent à valider
  const prevNew = prev ? newTags(prev, photo) : [];

  // Rotation et miroirs : même logique que l'éditeur de la bibliothèque (le miroir est appliqué après la rotation).
  const orient: Orient = { r: ((photo.rotate % 360) + 360) % 360 as Turn, f: photo.flip };
  const reorient = (o: Orient) => edit({ rotate: o.r, flip: o.f });
  const ico = { width: 20, height: 20, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor", strokeWidth: 2, strokeLinecap: "round", strokeLinejoin: "round", "aria-hidden": true } as const;
  const tiltDeg = size && photo.corners ? tilt(photo.corners, photo.rotate, size) : 0;

  return (
    <>
      <Steps current="edit" lotId={id} version={checked} />
      <div className="at-verify">
        <header className="at-mhead">
          <a className="btn small" href={href({ name: "atelier-edit", id })} onClick={leave({ name: "atelier-edit", id })}>← Groupes du lot</a>
          <div className="at-vtitle">
            <span>{group.name}</span>
            <span className="at-meta">
              {aside ? "Mise de côté" : `Photo ${pos + 1} sur ${kept.length}`} · {checked > 1 ? `${checked} validées` : `${checked} validée`}
              {group.options && ` · ${optionsText(group.options)}`}
            </span>
          </div>
          <div className="at-grow" />
          {saver.status === "error" && <span className="at-save error" role="alert">{saver.label}</span>}
          {!allDone && group.options && (
            <button className="btn small" title="Pour les photos qu'on ne retouche pas" onClick={() => void checkAll(kept.length - checked)}>
              Valider tout le groupe
            </button>
          )}
        </header>

        <div className="at-vbody">
          <section className="at-vmain" aria-label={photo.video ? "Vidéo" : "Recadrage"}>
            {photo.video ? (
              <div className="pe-toolbar at-toolbar"><span className="pe-note">Vidéo gardée telle quelle : ni recadrée, ni tournée, ni convertie.</span></div>
            ) : (
            <div className="pe-toolbar at-toolbar" role="toolbar" aria-label="Outils d'image">
              <button className="pe-tool" aria-label="Quart de tour à gauche" disabled={!editable} onClick={() => reorient(turn(orient, -90))}>
                <svg {...ico}><path d="M4 4v6h6" /><path d="M4.5 10A8 8 0 1112 20" /></svg>
              </button>
              <button className="pe-tool" aria-label="Quart de tour à droite" disabled={!editable} onClick={() => reorient(turn(orient, 90))}>
                <svg {...ico}><path d="M20 4v6h-6" /><path d="M19.5 10A8 8 0 1012 20" /></svg>
              </button>
              <button className="pe-tool txt" aria-label="Demi-tour" disabled={!editable} onClick={() => reorient(turn(orient, 180))}>180°</button>
              <span className="pe-sep" />
              <button className="pe-tool" aria-label="Miroir horizontal (gauche ↔ droite)" disabled={!editable} onClick={() => reorient(mirrorH(orient))}>
                <svg {...ico}><path d="M12 3v18" strokeDasharray="2 3" /><path d="M8 7L3 17h5zM16 7l5 10h-5z" /></svg>
              </button>
              <button className="pe-tool" aria-label="Miroir vertical (haut ↔ bas)" disabled={!editable} onClick={() => reorient(mirrorV(orient))}>
                <svg {...ico}><path d="M3 12h18" strokeDasharray="2 3" /><path d="M7 8L17 3v5zM7 16l10 5v-5z" /></svg>
              </button>
              <span className="pe-sep" />
              <button className="pe-tool" aria-label="Voir le résultat recadré" title="Voir le résultat recadré" disabled={!editable} onClick={openPreview}>
                <svg {...ico}><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></svg>
              </button>
              <span className="pe-sep" />
              <span className="pe-lbl">Cadre</span>
              <div className="pe-chips" role="radiogroup" aria-label="Forme du cadre">
                {FRAMES.map((f) => {
                  const on = (photo.crop_ratio ?? null) === f.value;
                  return (
                    <label key={f.label} className={`pe-chip${on ? " on" : ""}`} title={f.title}>
                      <input type="radio" name="frame" checked={on} disabled={!editable} onChange={() => chooseFrame(f.value)} />
                      {f.label}
                    </label>
                  );
                })}
              </div>
              {photo.crop_ratio && (
                <button className="pe-chip" disabled={!editable || !size} onClick={turnFrame} title="Passer le cadre en portrait ou en paysage">⟲ Pivoter</button>
              )}
              <button className="pe-chip" disabled={!editable} onClick={() => detect()} title="Détecter les bords de la photo">Détecter</button>
              <button className="pe-chip" disabled={!editable || !photo.corners} onClick={() => edit({ corners: null })} title="Annuler le recadrage : image entière">Entière</button>
              <span className="pe-sep" />
              <button className={`pe-chip${photo.bw ? " on" : ""}`} role="switch" aria-checked={photo.bw} disabled={!editable} onClick={() => edit({ bw: !photo.bw })}>
                Noir et blanc
              </button>
            </div>
            )}

            <div className={`at-vimage${aside ? " aside" : ""}`}>
              {photo.video ? <AtelierVideo photo={photo} /> : (
              <CropTool
                src={atelier.image(photo.id, photo.raw)}
                rotate={photo.rotate}
                flip={photo.flip}
                bw={photo.bw}
                corners={photo.corners}
                locked={!!photo.crop_ratio}
                onChange={editable ? (corners) => edit({ corners }) : undefined}
                onSize={(s) => setNatural({ id: photo.id, size: s })}
              >
                <FaceFrames photo={photo} faces={faces} disabled={!editable} />
              </CropTool>
              )}
              <button className="at-nav prev" aria-label="Photo précédente" onClick={() => step(-1)} disabled={neighbour(-1) === undefined}>‹</button>
              <button className="at-nav next" aria-label="Photo suivante sans la valider" onClick={() => step(1)} disabled={neighbour(1) === undefined}>›</button>
            </div>
            <div className="at-keys" aria-label="Aide du cadre et raccourcis clavier">
              <span className="at-keys-hint">
                {photo.video
                  ? "Date, lieu et tags se saisissent à droite."
                  : photo.crop_ratio
                  ? "Glisser le cadre pour le déplacer ; un coin ou la molette pour l'agrandir ou le réduire ; Maj + molette pour le faire tourner."
                  : photo.corners
                    ? "Déplacez les coins sur les bords de la photo (ou au clavier) ; Maj + molette pour faire tourner le cadre."
                    : "Image entière : déplacez un coin pour recadrer."}
                {Math.abs(tiltDeg) >= 0.05 && (
                  <>
                    {" "}Inclinaison : {tiltDeg.toFixed(1).replace(".", ",")}°{" "}
                    <button className="btn small" disabled={!editable} onClick={() => edit({ corners: straighten(photo.corners!, photo.rotate, size!) })}>
                      Redresser
                    </button>
                  </>
                )}
              </span>
              <span><kbd>Entrée</kbd> valider, suivante</span>
              <span><kbd>X</kbd> mettre de côté</span>
              <span><kbd>← →</kbd> naviguer</span>
              {!photo.video && <span><kbd>B</kbd> noir et blanc</span>}
              <span><kbd>T</kbd> tag</span>
              <span><kbd>I</kbd> EXIF</span>
              <span><kbd>P</kbd> tags de la précédente</span>
              <span><kbd>Maj+Entrée</kbd> les reprendre et valider</span>
            </div>
            <Strip current={photo.id}>
              {list.map((p, k) => (
                <Fragment key={p.id}>
                  {photo.kind === "phone" && (k === 0 || list[k - 1].taken?.slice(0, 10) !== p.taken?.slice(0, 10)) && (
                    <span className="at-strip-day">{shortDay(p.taken)}</span>
                  )}
                  <button
                    className={`at-thumb${p.id === photo.id ? " on" : ""}${p.state === "discarded" ? " aside" : ""}`}
                    onClick={() => go(k)}
                    title={p.state === "discarded" ? "Mise de côté : cliquer pour la voir et la reprendre" : undefined}
                    aria-label={p.state === "discarded" ? "Photo mise de côté" : `Photo ${keptIdx.indexOf(k) + 1}, ${STATE_LABEL[p.state].toLowerCase()}`}
                    aria-current={p.id === photo.id ? "true" : undefined}
                  >
                    <TileImage photo={p} />
                    {p.state === "checked" && <span className="badge ok" aria-hidden="true">✓</span>}
                  </button>
                </Fragment>
              ))}
            </Strip>
          </section>

          <aside className="at-vside" aria-label="Informations et réglages de la photo">
            {photo.error && <p className="error">JSON illisible, à corriger à la main : {photo.error}</p>}
            {error && <p className="error">{error}</p>}

            <TwinNote twins={twins.of(photo.id)} onOpen={() => setCompare(true)} />

            <Properties
              key={photo.id}
              photo={photo}
              asIs={copiesAsIs(photo)}
              disabled={!editable}
              draft={draft}
              onSave={(patch) => {
                edit(patch);
                saver.flush(); // les valeurs affichées viennent de la réponse du serveur
              }}
              onExif={() => setExif(true)}
            />

            {!photo.video && <FacePanel photo={photo} faces={faces} disabled={!editable} accepted="Accepté à la validation" />}

            <div className="at-block">
              <h2>Tags</h2>
              <TagZone id="photo" value={photo.tags} onChange={setTags} known={known} inherited={sharedMeta(photo).tags} disabled={!editable} input={tagInput} />
              <button
                className="btn small at-prev-tags"
                disabled={!editable || !prevNew.length}
                onClick={samePrev}
                title={prevNew.length ? `${prevNew.map((t) => t.name).join(", ")} (P ; Maj+Entrée : reprendre et valider)` : "Aucun tag à reprendre de la photo précédente"}
              >
                Tags de la précédente{prevNew.length > 0 && ` : ${prevNew.map((t) => t.name).join(", ")}`}
              </button>
              {photo.group && sharedMeta(photo).tags.length > 0 && (
                <span className="at-meta">
                  {photo.inherited?.tags.length ? "Tags grisés : gardés de son ancien groupe." : `Tags grisés : ceux du groupe « ${photo.group.name} », appliqués à toutes ses photos.`}
                </span>
              )}
            </div>

            {photo.has_raw && (
              <div className="at-block">
                <h2>Fichier et développement</h2>
                {photo.has_jpeg && (
                  <div className="seg" role="radiogroup" aria-label="Fichier utilisé">
                    {(["jpeg", "raw"] as const).map((v) => (
                      <label key={v} className={source === v ? "on" : ""} title={v === "jpeg" ? "Le JPEG de l'appareil" : "Le RAW, développé ici"}>
                        <input type="radio" name="source" checked={source === v} disabled={!editable} onChange={() => {
                          edit({ source: v });
                          saver.flush(); // l'aperçu est calculé par le serveur sur le fichier choisi
                        }} />
                        {v === "jpeg" ? "JPEG" : "RAW"}
                      </label>
                    ))}
                  </div>
                )}
                {source === "raw" ? (
                  <>
                    <div className="seg" role="radiogroup" aria-label="Balance des blancs">
                      {WBS.map((w) => (
                        <label key={w.value} className={(photo.raw.wb ?? "camera") === w.value ? "on" : ""} title={w.title}>
                          <input type="radio" name="wb" checked={(photo.raw.wb ?? "camera") === w.value} disabled={!editable} onChange={() => edit({ raw: { ...photo.raw, wb: w.value === "camera" ? undefined : w.value } })} />
                          {w.label}
                        </label>
                      ))}
                    </div>
                    <label className="at-slider">
                      <span>Exposition <output>{fmtEv(photo.raw.exposure ?? 0)}</output></span>
                      <input
                        type="range"
                        min={-3}
                        max={3}
                        step={0.25}
                        value={photo.raw.exposure ?? 0}
                        disabled={!editable}
                        aria-label="Exposition (EV)"
                        onChange={(e) => edit({ raw: { ...photo.raw, exposure: Number(e.target.value) || undefined } })}
                      />
                    </label>
                    {(photo.raw.wb || photo.raw.exposure) && (
                      <button className="btn small" disabled={!editable} onClick={() => edit({ raw: {} })}>
                        Réglages d'origine
                      </button>
                    )}
                  </>
                ) : (
                  <span className="at-meta">Le RAW ({photo.files.find((f) => /\.(dng|cr2|cr3|nef|arw|orf|rw2)$/i.test(f))}) reste dans l'archive.</span>
                )}
              </div>
            )}

            <div className="at-grow" />
            <div className="pe-actions">
              <button className="btn primary at-next" disabled={!aside && !allDone && (!editable || toFrame)} onClick={() => primary()}>
                {aside ? photo.video ? "Reprendre cette vidéo" : "Reprendre cette photo" : allDone ? "Fermer" : toFrame && options.detect ? "Détection des bords…" : others ? "Valider, suivante →" : "Valider"}
              </button>
              <div className="pe-buttons">
                {!photo.video && (
                  <button className="btn" disabled={!editable || toFrame || copying} onClick={duplicate} title="Copie de la photo, pour recadrer une partie en gardant celle-ci">
                    {copying ? "Duplication…" : "Dupliquer"}
                  </button>
                )}
                <button className="btn" disabled={!editable} onClick={putAside} title="Raccourci : X">Mettre de côté</button>
              </div>
              <button className="btn small at-reset-btn" onClick={() => setResetting({ busy: false, error: null })}>Annuler la retouche du groupe…</button>
            </div>
          </aside>
        </div>
      </div>
      {resetting && (
        <ResetDialog name={group.name} checked={checked} lots={group.lots} busy={resetting.busy} error={resetting.error} onClose={() => setResetting(null)} onConfirm={reset} />
      )}
      {exif && <ExifDialog photo={photo} onClose={() => setExif(false)} />}
      {compare && (
        <TwinDialog
          photo={photo}
          twins={twins.of(photo.id)}
          onClose={() => setCompare(false)}
          onAside={!editable || aside ? undefined : () => {
            setCompare(false);
            putAside();
          }}
        />
      )}
      {preview !== null && <Result src={atelier.rendered(photo.id, preview)} name={photo.name} onClose={() => setPreview(null)} />}
    </>
  );
}

/** Confirmation de « Valider tout le groupe ». */
export const checkAllQuestion = (n: number): Question => ({
  title: `Valider ${n > 1 ? `les ${n} photos restantes` : "la photo restante"} sans ${n > 1 ? "les " : "l'"}ouvrir ?`,
  text: "Une photo jamais recadrée reste entière.",
  action: n > 1 ? `Valider les ${n} photos` : "Valider la photo",
});

/** Tags de `from` que `to` n'a pas encore, ni par elle-même ni par son groupe. */
function newTags(from: AtelierPhoto, to: AtelierPhoto): TagRef[] {
  const has = new Set([...to.tags, ...sharedMeta(to).tags].map((t) => t.name.toLowerCase()));
  return from.tags.filter((t) => !has.has(t.name.toLowerCase()));
}

/** Toutes les vignettes du groupe, défilantes : boutons, molette ; la photo courante reste en vue (homelab#504). */
function Strip({ current, children }: { current: string; children: React.ReactNode }) {
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = box.current;
    const on = el?.querySelector<HTMLElement>('[aria-current="true"]');
    if (el && on) el.scrollLeft += on.getBoundingClientRect().left - el.getBoundingClientRect().left - (el.clientWidth - on.offsetWidth) / 2;
  }, [current]);
  useEffect(() => {
    const el = box.current!;
    const wheel = (e: WheelEvent) => {
      if (Math.abs(e.deltaY) <= Math.abs(e.deltaX)) return;
      e.preventDefault();
      el.scrollLeft += e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY;
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => el.removeEventListener("wheel", wheel);
  }, []);
  const page = (d: -1 | 1) => box.current?.scrollBy({ left: d * box.current.clientWidth * 0.8, behavior: "smooth" });
  return (
    <div className="at-thumbs">
      <button className="at-thumbs-nav" aria-label="Vignettes précédentes" onClick={() => page(-1)}>‹</button>
      <div className="at-thumbs-track" ref={box}>{children}</div>
      <button className="at-thumbs-nav" aria-label="Vignettes suivantes" onClick={() => page(1)}>›</button>
    </div>
  );
}
