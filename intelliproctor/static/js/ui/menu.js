// 07 Origin-aware menu. A "⋯" button opens a menu that grows out of the button: its
// transform-origin is the corner nearest the button, and it flips to open upward or leftward
// near the edges of the window. Arrow keys, Home and End move, Escape and Tab close it, and
// focus goes back to the button. Dangerous items are signal-coloured and are held to confirm.
//
// openMenu(trigger, [{ label, onSelect, href, danger, hold, hint, disabled }])
import { initHold } from "./hold.js";
import { reducedMotion, settled } from "./motion.js";

let open = null; // the one open menu: { el, trigger, close }

function itemElement(item, close) {
  if (item.separator) {
    const sep = document.createElement("li");
    sep.className = "menu__sep";
    sep.setAttribute("role", "separator");
    return sep;
  }
  const li = document.createElement("li");
  li.setAttribute("role", "none");
  const el = document.createElement(item.href ? "a" : "button");
  el.className = `menu__item${item.danger ? " menu__item--danger" : ""}${item.hold ? " hold" : ""}`;
  el.setAttribute("role", "menuitem");
  el.tabIndex = -1;
  if (item.href) {
    el.href = item.href;
    if (item.download) el.setAttribute("download", "");
  } else {
    el.type = "button";
  }
  if (item.disabled) el.setAttribute("aria-disabled", "true");
  if (item.hold) {
    const fill = document.createElement("span");
    fill.className = "hold__fill";
    fill.setAttribute("aria-hidden", "true");
    el.append(fill);
  }
  const label = document.createElement("span");
  label.className = item.hold ? "hold__label" : "menu__label";
  label.textContent = item.label;
  el.append(label);
  if (item.hint) {
    const hint = document.createElement("span");
    hint.className = "menu__hint";
    hint.textContent = item.hint;
    el.append(hint);
  }
  if (item.hold) {
    const desc = document.createElement("span");
    desc.className = "visually-hidden";
    desc.id = `menu-hold-${Math.random().toString(36).slice(2, 8)}`;
    desc.textContent = `Press and hold for ${(item.holdMs ?? 1000) / 1000} second${item.holdMs > 1000 ? "s" : ""}.`;
    li.append(desc);
    el.setAttribute("aria-describedby", desc.id);
    initHold(el, { duration: item.holdMs ?? 1000, onConfirm: () => { close(); item.onSelect?.(); } });
  } else if (!item.disabled) {
    el.addEventListener("click", () => { close(); item.onSelect?.(); });
  }
  li.append(el);
  return li;
}

export function openMenu(trigger, items, { label = "Actions" } = {}) {
  if (open?.trigger === trigger) {
    open.close();
    return null;
  }
  open?.close({ focus: false });
  const el = document.createElement("ul");
  el.className = "menu";
  el.setAttribute("role", "menu");
  el.setAttribute("aria-label", label);
  let closed = false;
  const close = ({ focus = true } = {}) => {
    if (closed) return;
    closed = true;
    trigger.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    window.removeEventListener("resize", onResize);
    const done = () => el.remove();
    if (reducedMotion() || !el.animate) done();
    else settled(el.animate([{ opacity: 1, transform: "scale(1)" }, { opacity: 0, transform: "scale(0.92)" }],
                    { duration: 120, easing: "ease-in" }), 120).then(done);
    if (focus) trigger.focus();
    if (open?.el === el) open = null;
  };
  el.append(...items.map((item) => itemElement(item, close)));
  document.body.append(el);

  // Place it below-right of the trigger, flipping when it would leave the window.
  const t = trigger.getBoundingClientRect();
  const m = el.getBoundingClientRect();
  const gap = 6;
  const below = t.bottom + gap + m.height <= innerHeight - 8 || t.top - gap - m.height < 8;
  const alignRight = t.right - m.width >= 8 && (t.left + m.width > innerWidth - 8 || t.left > innerWidth / 2);
  const top = below ? t.bottom + gap : t.top - gap - m.height;
  const left = alignRight ? t.right - m.width : t.left;
  el.style.top = `${Math.round(top)}px`;
  el.style.left = `${Math.round(left)}px`;
  // Grow from the trigger's centre, wherever that is relative to the menu.
  const ox = t.left + t.width / 2 - left;
  const oy = below ? -gap : m.height + gap;
  el.style.transformOrigin = `${Math.round(ox)}px ${Math.round(oy)}px`;
  if (!reducedMotion() && el.animate) {
    el.animate([
      { opacity: 0, transform: "scale(0.35)" },
      { opacity: 1, transform: "scale(1.03)", offset: 0.7 },
      { opacity: 1, transform: "scale(1)" },
    ], { duration: 260, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
  }

  const entries = () => [...el.querySelectorAll("[role=menuitem]:not([aria-disabled=true])")];
  const move = (by) => {
    const list = entries();
    const at = list.indexOf(document.activeElement);
    list[(at + by + list.length) % list.length]?.focus();
  };
  el.addEventListener("keydown", (event) => {
    const list = entries();
    if (event.key === "ArrowDown") { event.preventDefault(); move(1); }
    else if (event.key === "ArrowUp") { event.preventDefault(); move(-1); }
    else if (event.key === "Home") { event.preventDefault(); list[0]?.focus(); }
    else if (event.key === "End") { event.preventDefault(); list.at(-1)?.focus(); }
    else if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "Tab") { close({ focus: false }); }
  });
  const outside = (event) => {
    if (!el.contains(event.target) && !trigger.contains(event.target)) close({ focus: false });
  };
  const onResize = () => close({ focus: false });
  document.addEventListener("pointerdown", outside, true);
  window.addEventListener("resize", onResize);
  trigger.setAttribute("aria-expanded", "true");
  entries()[0]?.focus();
  open = { el, trigger, close };
  return { close };
}

/** Make ``trigger`` open the menu built by ``items()`` (called fresh each time). */
export function initMenuButton(trigger, items, options) {
  trigger.setAttribute("aria-haspopup", "menu");
  trigger.setAttribute("aria-expanded", "false");
  trigger.addEventListener("click", () => openMenu(trigger, items(), options));
  trigger.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      openMenu(trigger, items(), options);
    }
  });
}
