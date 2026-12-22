// Every admin page: the pill under the current section of the top nav.
import { initPill } from "../ui/tabs.js";

const nav = document.querySelector(".admin-nav");
if (nav) initPill(nav);
