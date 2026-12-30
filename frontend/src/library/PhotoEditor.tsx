import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { PlaceInput, type PlaceValue } from "../atelier/PlaceInput";
import { askConfirm } from "../confirm";
import { library, MONTHS, type PhotoDetail, type TagCategory, type TagRef } from "./api";
import { css, IDENTITY, isIdentity, mirrorH, mirrorV, sideways, turn, type Orient } from "./orient";
import { MiniMap } from "./MiniMap";
import { MapIcon, pickPosition } from "./PositionPicker";
import { TagPicker } from "./TagPicker";
import "./editor.css";

type Precision = "year" | "month" | "day" | "time";
const PRECISIONS: { value: Precision; label: string }[] = [
  { value: "year", label: "Année" },
  { value: "month", label: "Mois" },
  { value: "day", label: "Jour" },
  { value: "time", label: "Heure" },
];

interface DateFields {
  precision: Precision;
  year: string;
  month: string; // 1 à 12, ou ""
  day: string;
  time: string; // HH:MM
}

/** Champs de date d'une photo, d'après son index (la précision dit jusqu'où la date est connue). */
function fieldsOf(d: PhotoDetail): DateFields {
  if (!d.taken_at || !d.precision) return { precision: "year", year: "", month: "", day: "", time: "" };
  const [day, time] = d.taken_at.split("T");
  const [y, m, j] = day.split("-");
  return {
    precision: d.precision,
    year: y,
    month: d.precision === "year" ? "" : String(Number(m)),
    day: d.precision === "day" || d.precision === "time" ? String(Number(j)) : "",
    time: d.precision === "time" ? time.slice(0, 5) : "",
  };
}

/** `AAAA`, `AAAA-MM`, `AAAA-MM-JJ` ou `AAAA-MM-JJ HH:MM` ; `null` : champ vide (date effacée) ; `Error` : incohérent. */
function dateOf(f: DateFields): string | null | Error {
  if (!f.year.trim()) return null;
  if (!/^\d{4}$/.test(f.year.trim()) || Number(f.year) < 1800 || Number(f.year) > 2100) return new Error("année : 4 chiffres, de 1800 à 2100");
  const year = f.year.trim();
  if (f.precision === "year") return year;
  const m = Number(f.month);
  if (!(m >= 1 && m <= 12)) return new Error("choisissez le mois");
  const month = `${year}-${String(m).padStart(2, "0")}`;
  if (f.precision === "month") return month;
  const j = Number(f.day);
  const last = new Date(Number(year), m, 0).getDate();
  if (!Number.isInteger(j) || j < 1 || j > last) return new Error(`jour : 1 à ${last}`);
  const iso = `${month}-${String(j).padStart(2, "0")}`;
  if (f.precision === "day") return iso;
  if (!/^([01]\d|2[0-3]):[0-5]\d$/.test(f.time)) return new Error("heure : HH:MM");
  return `${iso} ${f.time}`;
}

function coord(v: string, lo: number, hi: number, what: string): number | null | Error {
  const t = v.trim().replace(",", ".");
  if (!t) return null;
  const n = Number(t);
  if (!Number.isFinite(n) || n < lo || n > hi) return new Error(`${what} : entre ${lo} et ${hi}`);
  return n;
}

const ROTATABLE = /\.(jpe?g|tiff?)$/i;

/** Éditeur de photo de la bibliothèque (maquette 13) : rotation et miroir (orientation EXIF, pixels intacts), date à sa
 * précision, lieu et position, description, tags. Rien n'est écrit avant « Enregistrer » ; l'historique permet ensuite
 * d'annuler. Pas de recadrage ici : la bibliothèque ne modifie jamais les pixels (le recadrage se fait à l'Atelier). */
export function PhotoEditor(p: { detail: PhotoDetail; src: string; onClose: () => void; onSaved: (d: PhotoDetail) => void }) {
  const d = p.detail;
  const first = useMemo(() => fieldsOf(d), [d]);
  const [orient, setOrient] = useState<Orient>(IDENTITY);
  const [steps, setSteps] = useState<Orient[]>([]); // pour « annuler la dernière modification » (Ctrl+Z)
  const [date, setDate] = useState<DateFields>(first);
  const [place, setPlace] = useState<PlaceValue>({ place: d.place ?? "", geo: null });
  const [lat, setLat] = useState(d.lat === null ? "" : String(d.lat));
  const [lon, setLon] = useState(d.lon === null ? "" : String(d.lon));
  const [description, setDescription] = useState(d.description ?? "");
  const [added, setAdded] = useState<TagRef[]>([]);
  const [removed, setRemoved] = useState<number[]>([]);
  const [tagging, setTagging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const canRotate = !d.video && ROTATABLE.test(d.file_name) && !d.raw_path;
  const parsedDate = dateOf(date);
  const parsedLat = coord(lat, -90, 90, "latitude");
  const parsedLon = coord(lon, -180, 180, "longitude");
  const problem = [parsedDate, parsedLat, parsedLon].find((v): v is Error => v instanceof Error)?.message ??
    ((parsedLat === null) !== (parsedLon === null) ? "latitude et longitude vont ensemble" : null);

  const initialDate = useMemo(() => {
    const v = dateOf(first);
    return v instanceof Error ? null : v;
  }, [first]);
  const dateChanged = !(parsedDate instanceof Error) && parsedDate !== initialDate;
  const placeChanged = place.place.trim() !== (d.place ?? "");
  const gpsChanged = !(parsedLat instanceof Error) && !(parsedLon instanceof Error) && (parsedLat !== d.lat || parsedLon !== d.lon);
  const descChanged = description.trim() !== (d.description ?? "");
  const tagsChanged = added.length > 0 || removed.length > 0;
  const dirty = !isIdentity(orient) || dateChanged || placeChanged || gpsChanged || descChanged || tagsChanged;

  const change = useCallback((next: Orient) => {
    setSteps((s) => [...s, orient]);
    setOrient(next);
  }, [orient]);
  const undo = useCallback(() => {
    setSteps((s) => {
      if (!s.length) return s;
      setOrient(s[s.length - 1]);
      return s.slice(0, -1);
    });
  }, []);
  const reset = () => {
    setOrient(IDENTITY);
    setSteps([]);
    setDate(first);
    setPlace({ place: d.place ?? "", geo: null });
    setLat(d.lat === null ? "" : String(d.lat));
    setLon(d.lon === null ? "" : String(d.lon));
    setDescription(d.description ?? "");
    setAdded([]);
    setRemoved([]);
    setError(null);
  };

  const close = useCallback(async () => {
    const question = {
      title: "Abandonner les modifications ?",
      text: "Elles ne sont pas enregistrées.",
      action: "Abandonner",
      cancel: "Continuer",
      danger: true,
    };
    if (dirty && !(await askConfirm(question))) return;
    p.onClose();
  }, [dirty, p]);

  const save = async () => {
    if (problem || busy) return;
    setBusy(true);
    setError(null);
    try {
      const fields: Parameters<typeof library.editPhoto>[1] = {};
      if (dateChanged) fields.date = parsedDate as string | null;
      if (placeChanged) fields.place = place.place.trim() || null;
      if (gpsChanged) {
        fields.lat = parsedLat as number | null;
        fields.lon = parsedLon as number | null;
      }
      if (descChanged) fields.description = description.trim() || null;
      if (!isIdentity(orient)) {
        fields.rotate = orient.r;
        fields.flip = orient.f;
      }
      let detail = d;
      if (Object.keys(fields).length) detail = await library.editPhoto(d.uid, fields);
      if (tagsChanged) {
        const r = await library.applyTags(
          { uids: [d.uid] },
          added,
          d.tags.filter((t) => removed.includes(t.id)).map((t) => ({ name: t.name, category: t.category })),
        );
        if (r.failed.length) throw new Error(r.failed[0].error);
        detail = await library.photo(d.uid);
      }
      p.onSaved(detail);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const pick = async () => {
    const at = typeof parsedLat === "number" && typeof parsedLon === "number" ? { lat: parsedLat, lon: parsedLon } : null;
    const v = await pickPosition({ at });
    if (!v) return;
    setLat(String(v.geo.lat));
    setLon(String(v.geo.lon));
  };

  const closeRef = useRef(close);
  closeRef.current = close;
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (tagging) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z" && !(e.target instanceof HTMLTextAreaElement || e.target instanceof HTMLInputElement)) {
        undo();
        e.preventDefault();
      } else if (e.key === "Escape") {
        void closeRef.current();
        e.preventDefault();
      }
    };
    addEventListener("keydown", key);
    return () => removeEventListener("keydown", key);
  }, [tagging, undo]);

  const tags = [
    ...d.tags.filter((t) => !removed.includes(t.id)).map((t) => ({ key: `t${t.id}`, name: t.name, drop: () => setRemoved([...removed, t.id]) })),
    ...added.map((t) => ({ key: `n${t.category}${t.name}`, name: t.name, drop: () => setAdded(added.filter((a) => a !== t)) })),
  ];
  const addTags = (list: { name: string; category: TagCategory }[]) => {
    setTagging(false);
    let nextRemoved = removed;
    const nextAdded = [...added];
    for (const t of list) {
      const old = d.tags.find((x) => x.name === t.name && x.category === t.category);
      if (old && nextRemoved.includes(old.id)) nextRemoved = nextRemoved.filter((id) => id !== old.id);
      else if (!old && !nextAdded.some((a) => a.name === t.name && a.category === t.category)) nextAdded.push(t);
    }
    setRemoved(nextRemoved);
    setAdded(nextAdded);
  };

  const w = d.width ?? 4;
  const h = d.height ?? 3;
  const turned = sideways(orient);
  const ratio = turned ? h / w : w / h;
  const set = (patch: Partial<DateFields>) => setDate({ ...date, ...patch });

  return (
    <div className="pe" role="dialog" aria-modal="true" aria-label="Éditeur de photo">
      <section className="pe-stage">
        <header className="pe-head">
          <button className="btn" onClick={close}>
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M15 6l-6 6 6 6" />
            </svg>
            Fermer sans enregistrer
          </button>
          <div className="pe-title">
            <span className="t">{d.file_name}</span>
            <span className="s">{d.folder.name || "Bibliothèque"} · modifiée dans la bibliothèque</span>
          </div>
          <button className="icon-btn pe-tool" aria-label="Annuler la dernière modification (Ctrl+Z)" onClick={undo} disabled={!steps.length}>
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M9 14L4 9l5-5M4 9h10a6 6 0 010 12h-3" />
            </svg>
          </button>
          <button className="btn" onClick={reset} disabled={!dirty}>
            Tout réinitialiser
          </button>
        </header>

        <div className="pe-toolbar" role="toolbar" aria-label="Outils d'image">
          <button className="pe-tool" aria-label="Quart de tour à gauche" disabled={!canRotate} onClick={() => change(turn(orient, -90))}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M4 4v6h6" />
              <path d="M4.5 10A8 8 0 1112 20" />
            </svg>
          </button>
          <button className="pe-tool" aria-label="Quart de tour à droite" disabled={!canRotate} onClick={() => change(turn(orient, 90))}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M20 4v6h-6" />
              <path d="M19.5 10A8 8 0 1012 20" />
            </svg>
          </button>
          <button className="pe-tool txt" aria-label="Demi-tour" disabled={!canRotate} onClick={() => change(turn(orient, 180))}>
            180°
          </button>
          <span className="pe-sep" />
          <button className="pe-tool" aria-label="Miroir horizontal" disabled={!canRotate} onClick={() => change(mirrorH(orient))}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M12 3v18" strokeDasharray="2 3" />
              <path d="M8 7L3 17h5zM16 7l5 10h-5z" />
            </svg>
          </button>
          <button className="pe-tool" aria-label="Miroir vertical" disabled={!canRotate} onClick={() => change(mirrorV(orient))}>
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M3 12h18" strokeDasharray="2 3" />
              <path d="M7 8L17 3v5zM7 16l10 5v-5z" />
            </svg>
          </button>
          {!canRotate && (
            <span className="pe-note">
              {d.video ? "Une vidéo n'est ni tournée ni retournée : son fichier n'est jamais modifié." : "Rotation et miroir : JPEG ou TIFF sans RAW ni XMP annexe seulement."}
            </span>
          )}
        </div>

        <div className="pe-canvas">
          <div className="pe-frame" style={{ "--r": ratio } as React.CSSProperties}>
            <img
              src={p.src}
              alt={d.description ?? d.file_name}
              style={{
                width: turned ? `${(100 * w) / h}%` : "100%",
                height: turned ? `${(100 * h) / w}%` : "100%",
                transform: `translate(-50%, -50%) ${css(orient)}`,
              }}
            />
          </div>
        </div>

        <div className="pe-foot">
          <span className="pe-keep">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#7fd1a0" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M5 12.5l4.5 4.5L19 7.5" />
            </svg>
            {d.video ? "Le fichier de la vidéo n'est jamais modifié" : "Les pixels ne sont jamais modifiés dans la bibliothèque"}
          </span>
          <span>{d.video ? "Date, lieu et tags : écrits dans un fichier .xmp à côté." : "Rotation et miroir : écrits dans l'orientation du fichier (EXIF)."}</span>
        </div>
      </section>

      <aside className="pe-side" aria-label="Informations et réglages">
        <h2>Date de prise de vue</h2>
        <div className="pe-block">
          <div className="pe-seg" role="radiogroup" aria-label="Précision de la date">
            {PRECISIONS.map((o) => (
              <label key={o.value} className={date.precision === o.value ? "on" : ""}>
                <input type="radio" name="precision" checked={date.precision === o.value} onChange={() => set({ precision: o.value })} />
                {o.label}
              </label>
            ))}
          </div>
          <div className="pe-row">
            <label className="pe-f">
              Année
              <input className="pe-field" inputMode="numeric" value={date.year} onChange={(e) => set({ year: e.target.value })} style={{ width: 78 }} />
            </label>
            {date.precision !== "year" && (
              <label className="pe-f">
                Mois
                <select className="pe-field" value={date.month} onChange={(e) => set({ month: e.target.value })} style={{ width: 122 }}>
                  <option value="">—</option>
                  {MONTHS.map((m, i) => (
                    <option key={m} value={i + 1}>{m}</option>
                  ))}
                </select>
              </label>
            )}
            {(date.precision === "day" || date.precision === "time") && (
              <label className="pe-f">
                Jour
                <input className="pe-field" inputMode="numeric" value={date.day} onChange={(e) => set({ day: e.target.value })} style={{ width: 56 }} />
              </label>
            )}
            {date.precision === "time" && (
              <label className="pe-f">
                Heure
                <input className="pe-field" type="time" value={date.time} onChange={(e) => set({ time: e.target.value })} style={{ width: 96 }} />
              </label>
            )}
          </div>
          <span className="pe-hint">{d.video ? "Écrit dans le fichier .xmp à côté de la vidéo" : "Écrit dans le fichier (XMP, EXIF)"} puis relu ; l'index est mis à jour. Année vide : la date est effacée.</span>
        </div>

        <h2>Lieu et position</h2>
        <div className="pe-block">
          <PlaceInput
            label="Lieu"
            value={place}
            onChange={(v) => {
              setPlace(v);
              if (v.geo && !lat.trim() && !lon.trim()) {
                setLat(String(v.geo.lat));
                setLon(String(v.geo.lon));
              }
            }}
            disabled={busy}
          />
          <MiniMap lat={parsedLat instanceof Error ? null : parsedLat} lon={parsedLon instanceof Error ? null : parsedLon} />
          <div className="pe-row">
            <label className="pe-f grow">
              Latitude
              <input className="pe-field" inputMode="decimal" value={lat} onChange={(e) => setLat(e.target.value)} />
            </label>
            <label className="pe-f grow">
              Longitude
              <input className="pe-field" inputMode="decimal" value={lon} onChange={(e) => setLon(e.target.value)} />
            </label>
            <button type="button" className="pos-btn pe-pick" aria-label="Choisir la position sur la carte" title="Choisir la position sur la carte" disabled={busy} onClick={() => void pick()}>
              <MapIcon />
            </button>
          </div>
          <span className="pe-hint">Les coordonnées viennent du lieu choisi (GeoNames), sauf si la photo a déjà son GPS, ou du point choisi sur la carte.</span>
        </div>

        <label className="pe-f">
          Description
          <textarea className="pe-text" rows={2} value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />
        </label>

        <div className="pe-f">
          Tags
          <div className="pe-tags">
            {tags.map((t) => (
              <span key={t.key} className="pe-tag">
                {t.name}
                <button aria-label={`Retirer le tag ${t.name}`} onClick={t.drop}>×</button>
              </span>
            ))}
            <button className="pe-add" onClick={() => setTagging(true)}>+ tag</button>
          </div>
        </div>

        <div className="pe-grow" />
        <div className="pe-actions">
          {(error || problem) && <p className="error" role="alert">{error ?? problem}</p>}
          <span className="pe-hint">
            Les modifications sont inscrites à l'<a href="#/historique">historique</a> et peuvent être annulées.
          </span>
          <div className="pe-buttons">
            <button className="btn" onClick={close}>Annuler</button>
            <button className="btn primary" onClick={save} disabled={!dirty || !!problem || busy}>
              {busy ? "Enregistrement…" : "Enregistrer"}
            </button>
          </div>
        </div>
      </aside>

      {tagging && <TagPicker busy={busy} target="Pour cette photo" note="Ajouté à l'enregistrement." onClose={() => setTagging(false)} onSubmit={(add) => addTags(add)} />}
    </div>
  );
}
