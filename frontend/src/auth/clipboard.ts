/** Copie un texte ; lève si le navigateur refuse. */
export async function copyText(text: string): Promise<void> {
  // navigator.clipboard n'existe qu'en contexte sécurisé (https, localhost) : repli sur execCommand en http.
  if (navigator.clipboard && window.isSecureContext) {
    await navigator.clipboard.writeText(text);
    return;
  }
  const area = document.createElement("textarea");
  area.value = text;
  area.style.position = "fixed";
  area.style.opacity = "0";
  document.body.appendChild(area);
  area.select();
  const ok = document.execCommand("copy");
  area.remove();
  if (!ok) throw new Error("copy refused");
}
