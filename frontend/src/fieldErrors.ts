type Field = HTMLInputElement | HTMLSelectElement | HTMLTextAreaElement;

const shown = new Map<Field, HTMLElement>();
let count = 0;
let focused = false;

/** Remplace, dans tous les formulaires, la bulle du navigateur (« Veuillez renseigner ce champ ») par un message sous le
 * champ. Rien à faire dans un formulaire : `required`, `type`, `pattern` (son `title` est le message), `min` et `max`
 * suffisent. À appeler une fois, au démarrage de l'interface. */
export function ownFieldErrors() {
  addEventListener(
    "invalid",
    (e) => {
      e.preventDefault(); // pas de bulle ; le navigateur ne va plus non plus au premier champ en erreur
      const field = e.target as Field;
      show(field);
      if (focused) return;
      focused = true;
      field.focus();
      window.setTimeout(() => (focused = false)); // après les autres champs du même envoi
    },
    true,
  );
  // Après React, qui peut remplir un champ d'après un autre (identifiant tiré du nom).
  const later = () => void (shown.size && window.setTimeout(refresh));
  addEventListener("input", later, true);
  addEventListener("change", later, true);
  addEventListener("submit", later, true);
}

function show(field: Field) {
  let message = shown.get(field);
  if (!message?.isConnected) {
    message = document.createElement("span");
    message.className = "field-error";
    message.id = `field-error-${++count}`;
    field.after(message);
    shown.set(field, message);
    field.setAttribute("aria-invalid", "true");
    field.setAttribute("aria-describedby", message.id);
  }
  message.textContent = text(field);
}

/** Pendant la saisie : le message suit l'erreur, et part dès que le champ est bon. */
function refresh() {
  for (const [field, message] of shown) {
    if (field.isConnected && field.willValidate && !field.validity.valid) {
      message.textContent = text(field);
      continue;
    }
    message.remove();
    shown.delete(field);
    field.removeAttribute("aria-invalid");
    field.removeAttribute("aria-describedby");
  }
}

function text(field: Field): string {
  const v = field.validity;
  const { type, min, max } = field as HTMLInputElement;
  if (v.badInput) return type === "number" ? "Un nombre est attendu." : "Cette date est incomplète.";
  if (v.valueMissing) return "Ce champ est obligatoire.";
  if (v.typeMismatch && type === "email") return "Cette adresse e-mail n'est pas valable. Exemple : nom@exemple.fr";
  if (v.typeMismatch && type === "url") return "Cette adresse n'est pas valable : elle doit commencer par https:// ou http://.";
  if (v.patternMismatch && field.title) return `${field.title}.`;
  if (v.rangeUnderflow || v.rangeOverflow) {
    if (min && max) return `Entre ${min} et ${max}.`;
    return v.rangeUnderflow ? `${min} au moins.` : `${max} au plus.`;
  }
  if (v.stepMismatch) return "Un nombre entier est attendu.";
  return field.validationMessage;
}
