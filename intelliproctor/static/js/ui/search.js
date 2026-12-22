// 08 Search expand. A search button that unrolls into a field. Its neighbours in the toolbar
// slide aside (FLIP: they jump to their new place, then glide there from the old one with
// transforms), the field is revealed with clip-path, and Ctrl+K (⌘K on a Mac) opens it from
// anywhere. Escape closes an empty field. markMatch() highlights what matched.
//
//   <div class="search-x" data-open="false">
//     <button class="search-x__button" type="button" aria-label="Search" aria-expanded="false"
//             aria-controls="q">…icon…</button>
//     <input class="search-x__field input" id="q" type="search" …>
//     <kbd class="search-x__kbd">Ctrl K</kbd>
//   </div>
import { reducedMotion } from "./motion.js";

const isMac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);

export function initSearchExpand(root, { onInput, siblings = () => [] } = {}) {
  const button = root.querySelector(".search-x__button");
  const field = root.querySelector(".search-x__field");
  const kbd = root.querySelector(".search-x__kbd");
  if (kbd) kbd.textContent = isMac ? "⌘ K" : "Ctrl K";

  function setOpen(next, { focus = true } = {}) {
    if ((root.dataset.open === "true") === next) {
      if (next && focus) field.focus();
      return;
    }
    const moving = siblings();
    const before = moving.map((el) => el.getBoundingClientRect());
    root.dataset.open = String(next);
    button.setAttribute("aria-expanded", String(next));
    field.tabIndex = next ? 0 : -1;
    if (!reducedMotion() && field.animate) {
      moving.forEach((el, i) => {
        const after = el.getBoundingClientRect();
        const dx = before[i].left - after.left;
        const dy = before[i].top - after.top;
        if (dx || dy) {
          el.animate([{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "translate(0, 0)" }],
                     { duration: 320, easing: "cubic-bezier(0.25, 0.8, 0.25, 1)" });
        }
      });
      const rect = field.getBoundingClientRect();
      const closedInset = `inset(0 ${Math.max(0, rect.width - 44)}px 0 0 round 6px)`;
      field.animate(next
        ? [{ clipPath: closedInset }, { clipPath: "inset(0 0 0 0 round 6px)" }]
        : [{ clipPath: "inset(0 0 0 0 round 6px)" }, { clipPath: closedInset }],
      { duration: 320, easing: "cubic-bezier(0.25, 0.8, 0.25, 1)" });
    }
    if (next && focus) field.focus();
    if (!next && focus) button.focus();
  }

  button.addEventListener("click", () => setOpen(root.dataset.open !== "true"));
  field.addEventListener("input", () => onInput?.(field.value.trim()));
  field.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      if (field.value) {
        field.value = "";
        onInput?.("");
      } else {
        setOpen(false);
      }
    }
  });
  field.addEventListener("blur", () => {
    if (!field.value) setTimeout(() => { if (document.activeElement !== field) setOpen(false, { focus: false }); }, 120);
  });
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      setOpen(true);
      field.select();
    }
  });
  field.tabIndex = root.dataset.open === "true" ? 0 : -1;
  return { open: () => setOpen(true), close: () => setOpen(false), field };
}

/**
 * ``text`` as a fragment with the first case-insensitive match of ``query`` in a <mark>.
 * Text only: nothing is parsed as HTML.
 */
export function markMatch(text, query, doc = document) {
  const fragment = doc.createDocumentFragment();
  const value = String(text ?? "");
  const at = query ? value.toLocaleLowerCase().indexOf(query.toLocaleLowerCase()) : -1;
  if (at < 0) {
    fragment.append(value);
    return fragment;
  }
  const mark = doc.createElement("mark");
  mark.textContent = value.slice(at, at + query.length);
  fragment.append(value.slice(0, at), mark, value.slice(at + query.length));
  return fragment;
}
