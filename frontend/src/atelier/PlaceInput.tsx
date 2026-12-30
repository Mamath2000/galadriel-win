import { useEffect, useRef, useState } from "react";
import { count } from "../format";
import { atelier, type Geo, type PlaceChoice } from "./api";

export interface PlaceValue {
  place: string;
  geo: Geo | null;
}

/** Ce qui distingue une suggestion, sous son nom. */
function about(c: PlaceChoice) {
  const photos = c.count ? `${count(c.count)} photo${c.count > 1 ? "s" : ""}` : "";
  return [c.label !== c.place && c.label, photos, !c.geo && "sans position"].filter(Boolean).join(" · ") || "récent";
}

/** Champ Lieu avec suggestions : dès le clic, tous les lieux déjà nommés, même si le champ est rempli ; à la frappe, ceux
 * qui répondent, puis GeoNames. Choisir une suggestion donne les coordonnées (GPS à l'export) ; modifier le texte ensuite les retire. Le texte libre
 * reste possible (« Chez Mamie » : un lieu sans coordonnées). */
export function PlaceInput(p: {
  value: PlaceValue;
  onChange: (v: PlaceValue) => void;
  onEnter?: () => void;
  disabled?: boolean;
  autoFocus?: boolean;
  label?: string;
  located?: boolean; // seulement les lieux qui ont une position
}) {
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState(false); // sans frappe, le texte déjà là ne filtre pas la liste
  const [items, setItems] = useState<PlaceChoice[]>([]);
  const [available, setAvailable] = useState(true);
  const [importing, setImporting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [round, setRound] = useState(0); // redemande les suggestions sans attendre une frappe
  const [active, setActive] = useState(-1);
  const seq = useRef(0);
  const box = useRef<HTMLDivElement>(null);
  const q = typed ? p.value.place : "";
  const { located } = p;

  // Suggestions de la saisie en cours (200 ms après la dernière frappe ; seule la dernière réponse compte).
  useEffect(() => {
    if (!open) return;
    const n = ++seq.current;
    const t = window.setTimeout(() => {
      atelier
        .places(q)
        .then((r) => {
          if (n !== seq.current) return;
          setItems(located ? r.places.filter((c) => c.geo) : r.places);
          setAvailable(r.available);
          setImporting(r.importing);
          setError(r.error);
          setActive(-1);
        })
        .catch(() => {});
    }, q ? 200 : 0);
    return () => window.clearTimeout(t);
  }, [open, q, located, round]);

  // Import en cours : les lieux apparaissent d'eux-mêmes à la fin.
  useEffect(() => {
    if (!open || !importing) return;
    const t = window.setInterval(() => setRound((r) => r + 1), 1500);
    return () => window.clearInterval(t);
  }, [open, importing]);

  const importPlaces = () => {
    setImporting(true);
    setError(null);
    atelier
      .importPlaces()
      .then(() => setRound((r) => r + 1))
      .catch((e: Error) => {
        setImporting(false);
        setError(e.message);
      });
  };

  const choose = (c: PlaceChoice) => {
    p.onChange({ place: c.place, geo: c.geo });
    setTyped(false);
    setOpen(false);
  };

  return (
    <div
      className="at-place"
      ref={box}
      onBlur={(e) => {
        if (!box.current?.contains(e.relatedTarget as Node)) setOpen(false);
      }}
    >
      <div className="at-place-input">
        <input
          className="at-input"
          aria-label={p.label ?? "Lieu"}
          role="combobox"
          aria-expanded={open && items.length > 0}
          aria-autocomplete="list"
          value={p.value.place}
          maxLength={200}
          autoComplete="off"
          autoFocus={p.autoFocus}
          disabled={p.disabled}
          placeholder="Commune, lieu-dit, ville…"
          onFocus={() => {
            setTyped(false);
            setOpen(true);
          }}
          onClick={() => setOpen(true)}
          onChange={(e) => {
            p.onChange({ place: e.target.value, geo: null });
            setTyped(true);
            setOpen(true);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown" && items.length) {
              e.preventDefault();
              setOpen(true);
              setActive((a) => (a + 1) % items.length);
            } else if (e.key === "ArrowUp" && items.length) {
              e.preventDefault();
              setActive((a) => (a <= 0 ? items.length - 1 : a - 1));
            } else if (e.key === "Enter") {
              if (open && active >= 0 && items[active]) {
                e.preventDefault();
                choose(items[active]);
              } else p.onEnter?.();
            } else if (e.key === "Escape") setOpen(false);
          }}
        />
        {p.value.geo && (
          <span className="at-place-pin" title={`${p.value.geo.label ?? ""} (${p.value.geo.lat.toFixed(4)}, ${p.value.geo.lon.toFixed(4)})`}>
            GPS
          </span>
        )}
      </div>
      {open && (items.length > 0 || !available) && (
        <ul className="at-place-list" role="listbox">
          {items.map((c, i) => (
            <li key={`${c.place}-${c.geo?.lat}-${c.geo?.lon}`} role="option" aria-selected={i === active}>
              <button type="button" className={i === active ? "on" : ""} onMouseDown={(e) => e.preventDefault()} onClick={() => choose(c)}>
                <span>{c.used ? c.place : c.label}</span>
                {c.used && <span className="at-meta">{about(c)}</span>}
              </button>
            </li>
          ))}
          {!available && (
            <li className="at-place-note">
              {importing ? (
                <span className="at-meta" role="status">Téléchargement des lieux… Vous pouvez continuer.</span>
              ) : (
                <>
                  <span className="at-meta">
                    {error ? `Échec : ${error}.` : "Les communes et leurs coordonnées GPS ne sont pas encore installées."}
                  </span>
                  <button type="button" onMouseDown={(e) => e.preventDefault()} onClick={importPlaces}>
                    {error ? "Réessayer" : "Télécharger les lieux (24 Mo)"}
                  </button>
                </>
              )}
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
