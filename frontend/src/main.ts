import "./styles.css";

import { Application } from "@hotwired/stimulus";
import htmx from "htmx.org";

import DirectoryFilterController from "./controllers/directory_filter_controller";
import FormFeedbackController from "./controllers/form_feedback_controller";
import PrivacyDialogController from "./controllers/privacy_dialog_controller";

const application = Application.start();
application.debug = import.meta.env.DEV;
application.register("directory-filter", DirectoryFilterController);
application.register("form-feedback", FormFeedbackController);
application.register("privacy-dialog", PrivacyDialogController);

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

if (body) {
  // 503 responses carry an inline fail-closed partial that must replace the form.
  body.addEventListener("htmx:beforeSwap", (event: Event) => {
    const detail = (event as CustomEvent<{ xhr?: XMLHttpRequest; shouldSwap?: boolean }>).detail;
    if (detail?.xhr?.status === 503) {
      detail.shouldSwap = true;
    }
  });
}

// HTMX and Stimulus are loaded as one Vite entry point for FND-04 templates.
(globalThis as typeof globalThis & { htmx?: typeof htmx }).htmx = htmx;
