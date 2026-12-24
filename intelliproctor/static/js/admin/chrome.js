// Every admin page: the pill under the current section of the top nav, and under the
// current link of any other group of page links marked data-pill (the email previews).
import { initPill } from "../ui/tabs.js";

const nav = document.querySelector(".admin-nav");
if (nav) initPill(nav);
for (const group of document.querySelectorAll(".pill-group[data-pill]")) initPill(group);
