import "./styles.css";

import { Application } from "@hotwired/stimulus";
import htmx from "htmx.org";

import FormFeedbackController from "./controllers/form_feedback_controller";

const application = Application.start();
application.debug = import.meta.env.DEV;
application.register("form-feedback", FormFeedbackController);

const csrfMeta = document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]');
const body = document.body;
if (csrfMeta && body) {
  body.addEventListener("htmx:configRequest", (event: Event) => {
    const detail = (event as CustomEvent<{ headers?: Record<string, string> }>).detail;
    if (!detail?.headers) return;
    if (!detail.headers["X-CSRFToken"]) {
      detail.headers["X-CSRFToken"] = csrfMeta.content;
    }
  });
}

// HTMX and Stimulus are loaded as one Vite entry point for FND-04 templates.
(globalThis as typeof globalThis & { htmx?: typeof htmx }).htmx = htmx;
