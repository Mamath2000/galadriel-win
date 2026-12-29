import { showDate, dayOf, showGps, timeOf, type Shown } from "./folderEdit";

/** Pictos de « Modifier le dossier » : ce qui est renseigné sur une photo, et ce qui ne l'est pas. */

export type MarkKey = "date" | "time" | "gps" | "people" | "tags";

const PATHS: Record<MarkKey, React.ReactNode> = {
  date: <path d="M5 5h14a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM4 10h16M8 3v4M16 3v4" />,
  time: <path d="M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 0 0 0-17zM12 7.5V12l3 2" />,
  gps: <path d="M12 21s-7-6.2-7-11.2a7 7 0 0 1 14 0C19 14.8 12 21 12 21zM12 7.3a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z" />,
  people: <path d="M12 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM4.5 20.5c.7-4 3.5-6 7.5-6s6.8 2 7.5 6" />,
  tags: <path d="M4 4h8l8.5 8.5-8 8L4 12zM8.5 7.4a1.1 1.1 0 1 0 0 2.2 1.1 1.1 0 0 0 0-2.2z" />,
};

/** `on` : renseigné ; `no` : absent ; `cut` : détection des personnes coupée. */
export type MarkState = "on" | "no" | "cut";

export function Mark({ of, state, text }: { of: MarkKey; state?: MarkState; text?: string }) {
  return (
    <span className={`fe-mark ${state ?? ""}`} title={text} {...(text ? { role: "img", "aria-label": text } : { "aria-hidden": true })}>
      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        {PATHS[of]}
        {state === "cut" && <path d="M4 3l17 18" />}
      </svg>
    </span>
  );
}

export function facesText(s: Shown): string {
  const names = s.names.join(", ");
  if (s.photo.video) return "Vidéo : aucun visage cherché";
  if (s.off) return names ? `${names} (détection coupée)` : "Détection coupée";
  if (s.todo) return names ? `${names} (à analyser)` : "À analyser";
  const more = s.photo.detection.faces - s.names.length;
  if (!s.photo.detection.faces) return "Aucun visage";
  return [names, more > 0 ? `${more} à identifier` : ""].filter(Boolean).join(", ");
}

export function Marks({ of: s }: { of: Shown }) {
  const time = timeOf(s.date);
  return (
    <span className="fe-marks">
      <Mark of="date" state={s.date ? "on" : "no"} text={s.date ? `Date : ${showDate(dayOf(s.date))}` : "Sans date"} />
      <Mark of="time" state={time ? "on" : "no"} text={time ? `Heure : ${time}` : "Sans heure"} />
      <Mark of="gps" state={s.gps ? "on" : "no"} text={s.gps ? `Position GPS : ${showGps(s.gps)}` : "Sans position GPS"} />
      <Mark of="people" state={s.off ? "cut" : s.todo ? "no" : "on"} text={`Personnes : ${facesText(s)}`} />
      <Mark of="tags" state={s.tags.length ? "on" : "no"} text={s.tags.length ? `Tags : ${s.tags.map((t) => t.name).join(", ")}` : "Sans tag"} />
    </span>
  );
}
