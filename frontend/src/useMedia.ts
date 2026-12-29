import { useEffect, useState } from "react";

/** Fenêtre étroite ou téléphone : le menu et le panneau de l'écran deviennent des tiroirs (même seuil dans menu.css). */
export const NARROW = "(max-width: 900px)";
/** Fenêtre moyenne : le menu est en icônes, sauf demande contraire. */
export const MEDIUM = "(max-width: 1279px)";

export function useMedia(query: string): boolean {
  const [on, setOn] = useState(() => matchMedia(query).matches);
  useEffect(() => {
    const m = matchMedia(query);
    const read = () => setOn(m.matches);
    read();
    m.addEventListener("change", read);
    return () => m.removeEventListener("change", read);
  }, [query]);
  return on;
}
