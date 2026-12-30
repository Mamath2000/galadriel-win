import { useEffect, useState } from "react";
import { MONTHS } from "../library/api";
import { MiniMap } from "../library/MiniMap";
import { dateFields, formatGroupDate, groupDate, type AtelierPhoto, type Geo, type PhotoPatch, type ValueSource } from "./api";
import { PlaceField } from "./PlaceField";
import type { PlaceValue } from "./PlaceInput";

/** Saisie en cours : ce qu'il faut enregistrer (vide si rien n'a changé), ou null si elle est invalide. */
export type Draft = () => PhotoPatch | null;

const FROM: Record<ValueSource, { label: string; title: string }> = {
  photo: { label: "Photo", title: "Saisi pour cette photo" },
  kept: { label: "Ancien groupe", title: "Gardé du groupe que la photo a quitté" },
  group: { label: "Groupe", title: "Vient du groupe" },
  exif: { label: "EXIF", title: "Vient de l'EXIF d'origine, gardé" },
};

const fmtTaken = (iso: string) => {
  const d = new Date(iso);
  return `${d.toLocaleDateString("fr-FR", { day: "numeric", month: "long", year: "numeric" })}, ${d.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" })}`;
};
const coord = (v: number) => v.toLocaleString("fr-FR", { maximumFractionDigits: 5 });

/** Propriétés d'une photo, étape Retoucher (homelab#488) : date, lieu, GPS et description tels qu'ils seront exportés, en
 * lecture, avec leur origine. « Modifier » ouvre la saisie, propre à cette photo. `draft` : la saisie en cours, que
 * l'écran enregistre lui-même en changeant de photo. */
export function Properties(p: {
  photo: AtelierPhoto;
  asIs: boolean;
  disabled: boolean;
  draft: React.MutableRefObject<Draft | null>;
  onSave: (patch: PhotoPatch) => void;
  onExif: () => void;
}) {
  const { photo } = p;
  const [editing, setEditing] = useState(false);
  const v = photo.values;
  const x = photo.exif;
  const rows: { name: string; text: string | null; from: ValueSource | null }[] = [
    { name: "Date", text: v.date_from === "exif" && photo.taken ? fmtTaken(photo.taken) : v.date && formatGroupDate(v.date), from: v.date_from },
    { name: "Lieu", text: v.place, from: v.place_from },
    { name: "GPS", text: v.geo && `${coord(v.geo.lat)}, ${coord(v.geo.lon)}`, from: v.geo_from },
    { name: "Description", text: photo.description, from: photo.description ? "photo" : null },
  ];

  return (
    <div className="at-block at-props">
      <div className="at-props-head">
        <div>
          <div className="at-props-file" title={photo.files.join(" + ")}>{photo.files.join(" + ")}</div>
          {x && (
            <span className="at-meta">{[x.width && x.height ? `${x.width} × ${x.height} px` : null, x.camera].filter(Boolean).join(" · ")}</span>
          )}
        </div>
        <button className="at-info" aria-label="Toutes les données EXIF" title="Toutes les données EXIF (I)" onClick={p.onExif}>i</button>
      </div>
      <div className="at-row">
        <h2>Propriétés</h2>
        <div className="at-grow" />
        {!editing && <button className="btn small" disabled={p.disabled} onClick={() => setEditing(true)}>Modifier</button>}
      </div>
      {editing ? (
        <Editor photo={photo} disabled={p.disabled} draft={p.draft} onSave={p.onSave} onClose={() => setEditing(false)} />
      ) : (
        <>
          <dl className="at-props-list">
            {rows.map((r) => (
              <div key={r.name}>
                <dt>{r.name}</dt>
                <dd className={r.text ? "" : "none"}>{r.text || (r.name === "Description" || r.name === "Date" ? "Aucune" : "Aucun")}</dd>
                {r.text && r.from && <span className={`at-temp${r.from === "photo" ? " on" : ""}`} title={FROM[r.from].title}>{FROM[r.from].label}</span>}
              </div>
            ))}
          </dl>
          {v.geo && <MiniMap lat={v.geo.lat} lon={v.geo.lon} />}
        </>
      )}
      <span className="at-meta">
        {photo.video
          ? "La vidéo est gardée telle quelle ; ces valeurs et les tags seront écrits dans un fichier .xmp à côté."
          : photo.kind === "scans"
          ? "L'EXIF d'origine sera effacé : seules ces valeurs et les tags seront écrits."
          : p.asIs
            ? "L'EXIF d'origine est gardé ; le fichier sera copié tel quel, sans ré-encodage."
            : "L'EXIF d'origine est gardé ; l'image sera ré-encodée."}
      </span>
    </div>
  );
}

const num = (v: string): number | null => {
  const t = v.trim().replace(",", ".");
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? n : NaN;
};

/** Saisie de la date (l'année au moins), du lieu, de la position et de la description. Seul ce qui a changé devient propre
 * à la photo : corriger le lieu ne fige ni la date, ni l'heure de l'EXIF. Vider un champ rend la valeur héritée. */
function Editor(p: { photo: AtelierPhoto; disabled: boolean; draft: React.MutableRefObject<Draft | null>; onSave: (patch: PhotoPatch) => void; onClose: () => void }) {
  const [was] = useState(() => ({ ...p.photo.values, description: p.photo.description })); // valeurs à l'ouverture
  const [[year, month, day], setDate] = useState(() => dateFields(was.date));
  const [place, setPlace] = useState<PlaceValue>({ place: was.place ?? "", geo: was.geo });
  const [lat, setLat] = useState(was.geo ? String(was.geo.lat) : "");
  const [lon, setLon] = useState(was.geo ? String(was.geo.lon) : "");
  const [text, setText] = useState(was.description ?? "");
  const own = !!(p.photo.date || p.photo.place);

  const iso = groupDate(year, month, day);
  const dateBad = !iso && [year, month, day].some((s) => s.trim());
  const la = num(lat);
  const lo = num(lon);
  const geoBad = Number.isNaN(la) || Number.isNaN(lo) || (la !== null && Math.abs(la) > 90) || (lo !== null && Math.abs(lo) > 180) || (la === null) !== (lo === null);
  const geo: Geo | null = !geoBad && la !== null && lo !== null ? { lat: la, lon: lo, id: place.geo?.id ?? null, label: place.geo?.label ?? null } : null;
  const where = place.place.trim() || null;
  const geoChanged = geo?.lat !== was.geo?.lat || geo?.lon !== was.geo?.lon;
  const noPlace = !geoBad && !where && !!geo && geoChanged; // des coordonnées ne s'enregistrent qu'avec un lieu
  const error = dateBad
    ? "Date incomplète ou inconnue : l'année au moins."
    : geoBad
      ? "Latitude et longitude : deux nombres valides, ou aucun."
      : noPlace
        ? "Donnez aussi un nom de lieu : des coordonnées seules ne sont pas enregistrées."
        : null;

  const patch: PhotoPatch = {};
  if (iso !== was.date) patch.date = iso;
  if (where !== was.place || geoChanged) {
    patch.place = where;
    patch.geo = where ? geo : null;
  }
  if ((text.trim() || null) !== was.description) patch.description = text.trim() || null;
  const changed = Object.keys(patch).length > 0;

  const { draft } = p;
  useEffect(() => {
    draft.current = () => (error ? null : patch);
  });
  useEffect(
    () => () => {
      draft.current = null;
    },
    [draft],
  );

  const save = () => {
    if (error || p.disabled) return;
    if (changed) p.onSave(patch);
    p.onClose();
  };
  const field = (i: 0 | 1 | 2) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setDate([year, month, day].map((s, k) => (k === i ? e.target.value : s)) as [string, string, string]);

  return (
    <form
      className="at-props-edit"
      onSubmit={(e) => {
        e.preventDefault();
        save();
      }}
    >
      <div className="pe-row">
        <label className="pe-f">
          Jour
          <input className="pe-field" inputMode="numeric" autoFocus value={day} disabled={p.disabled} onChange={field(2)} style={{ width: 56 }} />
        </label>
        <label className="pe-f grow">
          Mois
          <select className="pe-field" value={month} disabled={p.disabled} onChange={field(1)}>
            <option value="">—</option>
            {MONTHS.map((m, i) => <option key={m} value={String(i + 1).padStart(2, "0")}>{m}</option>)}
          </select>
        </label>
        <label className="pe-f">
          Année
          <input className="pe-field" inputMode="numeric" value={year} disabled={p.disabled} onChange={field(0)} style={{ width: 78 }} />
        </label>
      </div>
      <PlaceField
        label="Lieu"
        value={{ place: place.place, geo }}
        disabled={p.disabled}
        onChange={(v) => {
          setPlace(v);
          setLat(v.geo ? String(v.geo.lat) : "");
          setLon(v.geo ? String(v.geo.lon) : "");
        }}
      />
      <div className="pe-row">
        <label className="pe-f grow">
          Latitude
          <input className="pe-field" inputMode="decimal" value={lat} disabled={p.disabled} onChange={(e) => setLat(e.target.value)} />
        </label>
        <label className="pe-f grow">
          Longitude
          <input className="pe-field" inputMode="decimal" value={lon} disabled={p.disabled} onChange={(e) => setLon(e.target.value)} />
        </label>
      </div>
      <label className="pe-f">
        Description
        <textarea className="pe-text" rows={2} placeholder="Facultatif" value={text} disabled={p.disabled} onChange={(e) => setText(e.target.value)} />
      </label>
      {error && <span className="error">{error}</span>}
      <div className="pe-row at-props-actions">
        {own && (
          <button type="button" className="btn small" disabled={p.disabled} title="Retire la date et le lieu propres à cette photo" onClick={() => { p.onSave({ date: null, place: null, geo: null }); p.onClose(); }}>
            Valeurs héritées
          </button>
        )}
        <div className="at-grow" />
        <button type="button" className="btn small" onClick={p.onClose}>Annuler</button>
        <button className="btn small primary" disabled={!changed || !!error || p.disabled}>Enregistrer</button>
      </div>
    </form>
  );
}
