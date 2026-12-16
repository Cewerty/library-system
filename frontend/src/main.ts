import "./styles.css";

import { Application } from "@hotwired/stimulus";
import htmx from "htmx.org";

const application = Application.start();
application.debug = import.meta.env.DEV;

// HTMX and Stimulus are loaded as one Vite entry point for FND-04 templates.
(globalThis as typeof globalThis & { htmx?: typeof htmx }).htmx = htmx;
