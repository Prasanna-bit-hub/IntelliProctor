// A download button that shows its progress (06 Button to progress): the face folds into a
// bar while the file comes in, then the file is saved and the button offers to save it again
// without fetching it twice. Used for the session PDF and the results CSV.
import { h } from "../lib/dom.js";
import { fetchWithProgress, progressButton } from "../ui/progress.js";

/** ``url`` is a string or a function giving it at click time; ``fallbackName`` is used
 * when the server names no file. */
export function initDownload(button, { url, fallbackName, again = "Save again" }) {
  const progress = progressButton(button);
  let saved = null; // { href, name } of the last download

  function save({ href, name }) {
    const a = h("a", { href, download: name, hidden: true });
    document.body.append(a);
    a.click();
    a.remove();
  }

  button.addEventListener("click", async () => {
    if (button.dataset.state === "progress") return;
    if (button.dataset.state === "done" && saved) {
      save(saved);
      return;
    }
    await progress.start();
    try {
      const file = await fetchWithProgress(typeof url === "function" ? url() : url, (f) => progress.report(f));
      if (saved) URL.revokeObjectURL(saved.href);
      saved = { href: URL.createObjectURL(file), name: file.name || (typeof fallbackName === "function" ? fallbackName() : fallbackName) };
      save(saved);
      await progress.finish(again);
    } catch (err) {
      await progress.fail(err.message);
    }
  });
  return progress;
}
