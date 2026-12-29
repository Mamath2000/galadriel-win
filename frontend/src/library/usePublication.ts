import { useCallback, useEffect, useRef, useState } from "react";
import { LIBRARY_WRITTEN } from "../auth/http";
import { library, type PublishPreview } from "./api";
import { hostPublisher, type PublishStatus } from "./hostWindow";

export interface Publication {
  preview: PublishPreview | null; // null : pas encore calculé
  status: PublishStatus | null;
  error: string | null;
  reload: () => Promise<void>;
  start: () => void;
}

/** Photos qui partiront à la prochaine publication ; 0 alors que `pending` : favoris ou dossiers seulement. */
export const toPublish = (p: PublishPreview) => p.added + p.modified + p.deleted + p.moved;

/** Ce qui reste à publier et la publication en cours, pour le menu et l'écran Publier. L'aperçu relit tous les fichiers de
 * la bibliothèque : il n'est calculé qu'au lancement, après une modification et à la fin d'une publication. */
export function usePublication(on: boolean, version: number): Publication {
  const [preview, setPreview] = useState<PublishPreview | null>(null);
  const [status, setStatus] = useState<PublishStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const job = useRef<Promise<void> | null>(null);
  const again = useRef(false);

  // jamais deux calculs à la fois : une demande pendant un calcul en relance un seul, à la suite
  const reload = useCallback(() => {
    if (job.current) {
      again.current = true;
      return job.current;
    }
    const run = async () => {
      do {
        again.current = false;
        try {
          setPreview(await library.publishPreview());
          setError(null);
        } catch (e) {
          setError((e as Error).message);
        }
      } while (again.current);
    };
    job.current = run().finally(() => (job.current = null));
    return job.current;
  }, []);

  useEffect(() => {
    if (on) void reload();
    else setPreview(null);
  }, [on, version, reload]);

  // une série de modifications (photo par photo) ne compte qu'une fois
  useEffect(() => {
    if (!on) return;
    let t = 0;
    const later = () => {
      window.clearTimeout(t);
      t = window.setTimeout(() => void reload(), 2000);
    };
    addEventListener(LIBRARY_WRITTEN, later);
    return () => {
      removeEventListener(LIBRARY_WRITTEN, later);
      window.clearTimeout(t);
    };
  }, [on, reload]);

  // suivi de la publication : une lecture au départ (page rechargée pendant un envoi), puis tant qu'elle dure
  const running = status?.running ?? false;
  useEffect(() => {
    const publisher = hostPublisher();
    if (!on || !publisher) return;
    let live = true;
    let t = 0;
    const read = async () => {
      const next = await publisher.status().catch(() => null);
      if (!live) return;
      if (next) setStatus(next);
      if (running && !next?.running && next) void reload(); // finie : le compte repart de la publication
      else if (running) t = window.setTimeout(() => void read(), 1500);
    };
    void read();
    return () => {
      live = false;
      window.clearTimeout(t);
    };
  }, [on, running, reload]);

  const start = useCallback(() => {
    setError(null);
    hostPublisher()?.start().then(setStatus).catch((e) => setError(String(e)));
  }, []);

  return { preview, status, error, reload, start };
}
