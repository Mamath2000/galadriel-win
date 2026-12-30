import { useEffect, useMemo, useRef, useState } from "react";
import { PlaceInput } from "../atelier/PlaceInput";
import { MONTHS, photos } from "./api";
import {
  batch,
  dateText,
  emptyParts,
  parseDate,
  type BatchResult,
  type BatchTarget,
  type DateParts,
  type Precision,
} from "./batch";
import "../atelier/atelier.css";
import "./ops.css";

const PRECISIONS: { value: Precision; label: string }[] = [
  { value: "year", label: "Année" },
  { value: "month", label: "Mois" },
  { value: "day", label: "Jour" },
  { value: "time", label: "Heure" },
];

/**
 * Date et lieu de plusieurs photos (sélection) ou de tout un dossier, écrits dans les fichiers. Les dates et les lieux
 * déjà renseignés peuvent être conservés ; une piste (photos datées voisines) préremplit la date.
 */
export function BatchDialog(p: {
  title: string;
  /** Qui est concerné : « 12 photos sélectionnées », « tout le dossier … ». */
  scope: string;
  count: number;
  target: BatchTarget;
  /** Date proposée (AAAA, AAAA-MM…) d'après les photos voisines, avec son explication. */
  hint?: { proposal: string; text: string } | null;
  onDone: (r: BatchResult) => void;
  onClose: () => void;
}) {
  const [setDate, setSetDate] = useState(true);
  const [setPlace, setSetPlace] = useState(false);
  const [precision, setPrecision] = useState<Precision>("year");
  const [parts, setParts] = useState<DateParts>(emptyParts());
  const [place, setPlaceText] = useState("");
  const [keepDates, setKeepDates] = useState(true);
  const [keepPlaces, setKeepPlaces] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const first = useRef<HTMLInputElement>(null);

  useEffect(() => first.current?.focus(), []);
  const close = useRef(p.onClose);
  close.current = p.onClose;
  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && !busy && close.current();
    addEventListener("keydown", esc);
    return () => removeEventListener("keydown", esc);
  }, [busy]);

  const date = useMemo(() => dateText(precision, parts), [precision, parts]);
  const dateOk = !setDate || date !== null;
  const placeOk = !setPlace || place.trim() !== "";
  const valid = (setDate || setPlace) && dateOk && placeOk;
  const set = (k: keyof DateParts) => (e: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) =>
    setParts((d) => ({ ...d, [k]: e.target.value }));

  const useHint = () => {
    if (!p.hint) return;
    const r = parseDate(p.hint.proposal);
    setSetDate(true);
    setPrecision(r.precision);
    setParts(r.parts);
  };

  const run = async () => {
    if (!valid) return;
    setBusy(true);
    setError(null);
    try {
      p.onDone(
        await batch.edit(p.target, {
          ...(setDate && date ? { date } : {}),
          ...(setPlace ? { place: place.trim() } : {}),
          keep_dates: keepDates,
          keep_places: keepPlaces,
        }),
      );
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  return (
    <div className="dialog-backdrop" onClick={() => !busy && p.onClose()}>
      <form
        className="dialog op-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="batch-title"
        onClick={(e) => e.stopPropagation()}
        onSubmit={(e) => {
          e.preventDefault();
          void run();
        }}
      >
        <h2 id="batch-title">{p.title}</h2>
        <p className="dialog-sub">
          {p.scope} ({photos(p.count).toLowerCase()}). Écrit dans les fichiers (XMP, EXIF), annulable depuis l'historique.
        </p>

        <fieldset className="batch-sec">
          <label className="batch-toggle">
            <input type="checkbox" checked={setDate} onChange={(e) => setSetDate(e.target.checked)} /> Date de prise de vue
          </label>
          {setDate && (
            <>
              {p.hint && (
                <p className="batch-hint">
                  {p.hint.text}{" "}
                  <button type="button" className="mini" onClick={useHint}>
                    Utiliser {p.hint.proposal}
                  </button>
                </p>
              )}
              <div className="batch-prec" role="radiogroup" aria-label="Précision de la date">
                {PRECISIONS.map((o) => (
                  <label key={o.value} className={precision === o.value ? "on" : ""}>
                    <input type="radio" name="precision" checked={precision === o.value} onChange={() => setPrecision(o.value)} />
                    {o.label}
                  </label>
                ))}
              </div>
              <div className="batch-date">
                <label>
                  Année
                  <input ref={first} inputMode="numeric" maxLength={4} value={parts.year} onChange={set("year")} placeholder="1985" />
                </label>
                {precision !== "year" && (
                  <label>
                    Mois
                    <select value={parts.month} onChange={set("month")}>
                      <option value="">—</option>
                      {MONTHS.map((m, i) => (
                        <option key={m} value={i + 1}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
                {(precision === "day" || precision === "time") && (
                  <label>
                    Jour
                    <input inputMode="numeric" maxLength={2} value={parts.day} onChange={set("day")} placeholder="14" />
                  </label>
                )}
                {precision === "time" && (
                  <>
                    <label>
                      Heure
                      <input inputMode="numeric" maxLength={2} value={parts.hour} onChange={set("hour")} placeholder="15" />
                    </label>
                    <label>
                      Min.
                      <input inputMode="numeric" maxLength={2} value={parts.minute} onChange={set("minute")} placeholder="30" />
                    </label>
                  </>
                )}
              </div>
              <label className="batch-keep">
                <input type="checkbox" checked={keepDates} onChange={(e) => setKeepDates(e.target.checked)} /> Conserver les dates déjà renseignées
              </label>
            </>
          )}
        </fieldset>

        <fieldset className="batch-sec">
          <label className="batch-toggle">
            <input type="checkbox" checked={setPlace} onChange={(e) => setSetPlace(e.target.checked)} /> Lieu
          </label>
          {setPlace && (
            <>
              <PlaceInput value={{ place, geo: null }} onChange={(v) => setPlaceText(v.place)} />
              <label className="batch-keep">
                <input type="checkbox" checked={keepPlaces} onChange={(e) => setKeepPlaces(e.target.checked)} /> Conserver les lieux déjà renseignés
                (sinon ils sont remplacés)
              </label>
            </>
          )}
        </fieldset>

        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="dialog-actions">
          <button type="button" className="btn" onClick={p.onClose} disabled={busy}>
            Annuler
          </button>
          <button type="submit" className="btn primary" disabled={!valid || busy}>
            {busy ? "En cours…" : `Appliquer à ${photos(p.count).toLowerCase()}`}
          </button>
        </div>
      </form>
    </div>
  );
}
