// Snapshot viewer: a native <dialog> (focus trap and Escape come free) with previous and next.
import { $, setText } from "../lib/dom.js";
import { formatClockSeconds, formatDuration, lasted, SEVERITY_LABEL } from "../lib/format.js";

export function createLightbox() {
  const dialog = $("#lightbox");
  const img = $("#lightbox-img");
  let items = [];
  let index = 0;

  function show(i) {
    index = i;
    const e = items[index];
    setText($("#lightbox-title"), e.label);
    setText($("#lightbox-meta"), `${SEVERITY_LABEL[e.severity]} severity. Began ${formatDuration(e.at)} into the exam (${
      formatClockSeconds(e.started_at)}), ${lasted(e)}.${e.detail ? ` ${e.detail}` : ""}`);
    setText($("#lightbox-count"), `${index + 1} of ${items.length}`);
    $("#lightbox-error").hidden = true;
    img.hidden = false;
    img.alt = `Camera snapshot taken when “${e.label}” was recorded`;
    if (img.getAttribute("src") !== e.snapshot_url) img.src = e.snapshot_url;
    $("#lightbox-prev").disabled = index === 0;
    $("#lightbox-next").disabled = index === items.length - 1;
  }

  const step = (d) => { if (items[index + d]) show(index + d); };
  img.addEventListener("error", () => {
    img.hidden = true;
    $("#lightbox-error").hidden = false;
  });
  $("#lightbox-prev").addEventListener("click", () => step(-1));
  $("#lightbox-next").addEventListener("click", () => step(1));
  $("#lightbox-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => { if (event.target === dialog) dialog.close(); });
  dialog.addEventListener("keydown", (event) => {
    if (event.key === "ArrowLeft") step(-1);
    if (event.key === "ArrowRight") step(1);
  });

  return {
    open(event, events) {
      items = events.filter((e) => e.snapshot_url);
      const i = items.findIndex((e) => e.id === event.id);
      if (i < 0) return;
      show(i);
      dialog.showModal();
    },
  };
}
