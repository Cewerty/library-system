import { Controller } from "@hotwired/stimulus";

export default class FormFeedbackController extends Controller<HTMLElement> {
  static targets = ["summary", "submit", "status"];
  static values = {
    hasErrors: Boolean,
    loadingLabel: { type: String, default: "Отправляем…" },
  };

  declare readonly summaryTarget: HTMLElement;
  declare readonly hasSummaryTarget: boolean;
  declare readonly submitTarget: HTMLButtonElement;
  declare readonly hasSubmitTarget: boolean;
  declare readonly statusTarget: HTMLElement;
  declare readonly hasStatusTarget: boolean;
  declare hasErrorsValue: boolean;
  declare loadingLabelValue: string;

  private submitting = false;
  private originalLabel: string | null = null;
  private liveTimer: number | null = null;
  private abortController: AbortController | null = null;

  connect(): void {
    this.abortController = new AbortController();
    window.addEventListener("pageshow", this.handlePageShow, {
      signal: this.abortController.signal,
    });
    this.element.dataset.formFeedbackConnected = "true";
    queueMicrotask(() => {
      this.focusFeedback();
    });
  }

  disconnect(): void {
    this.abortController?.abort();
    this.abortController = null;
    this.clearLiveTimer();
    this.submitting = false;
    delete this.element.dataset.formFeedbackConnected;
  }

  guardSubmit(event: Event): void {
    if (this.submitting) {
      event.preventDefault();
      event.stopImmediatePropagation();
      return;
    }
    this.submitting = true;
    this.setBusy(true);
    this.announce("Отправляем форму…");
  }

  handleBeforeRequest(event: Event): void {
    if (!this.isOwnEvent(event)) return;
    this.submitting = true;
    this.setBusy(true);
    this.announce("Отправляем форму…");
  }

  handleAfterRequest(event: Event): void {
    if (!this.isOwnEvent(event)) return;
    this.submitting = false;
    this.setBusy(false);
  }

  handleAfterSwap(event: Event): void {
    if (!this.isOwnEvent(event)) return;
    this.submitting = false;
    this.setBusy(false);
    queueMicrotask(() => {
      this.focusFeedback();
    });
  }

  private isOwnEvent(event: Event): boolean {
    const target = event.target;
    if (!(target instanceof Node)) return false;
    return (
      target === this.element ||
      this.element.contains(target) ||
      target.contains(this.element)
    );
  }

  private setBusy(busy: boolean): void {
    this.element.setAttribute("aria-busy", busy ? "true" : "false");
    if (!this.hasSubmitTarget) return;
    if (busy) {
      this.originalLabel ??= this.submitTarget.textContent;
      this.submitTarget.setAttribute("aria-disabled", "true");
      this.submitTarget.textContent = this.loadingLabelValue;
    } else {
      this.submitTarget.removeAttribute("aria-disabled");
      if (this.originalLabel !== null) {
        this.submitTarget.textContent = this.originalLabel;
        this.originalLabel = null;
      }
    }
  }

  private focusFeedback(): void {
    if (this.hasErrorsValue && this.hasSummaryTarget) {
      this.focusAndAnnounce(this.summaryTarget);
      return;
    }
    if (this.hasStatusTarget && this.statusTarget.dataset.autofocus === "true") {
      this.focusAndAnnounce(this.statusTarget);
    }
  }

  private focusAndAnnounce(element: HTMLElement): void {
    if (!element.isConnected) return;
    element.focus({ preventScroll: false });
    const message = element.dataset.feedbackMessage ?? element.textContent?.trim() ?? "";
    if (message) this.announce(message);
  }

  private announce(message: string): void {
    const live = document.getElementById("ui-live-region");
    if (!live) return;
    this.clearLiveTimer();
    live.textContent = "";
    this.liveTimer = window.setTimeout(() => {
      live.textContent = message;
      this.liveTimer = null;
    }, 30);
  }

  private clearLiveTimer(): void {
    if (this.liveTimer !== null) {
      window.clearTimeout(this.liveTimer);
      this.liveTimer = null;
    }
  }

  private handlePageShow = (): void => {
    this.submitting = false;
    this.setBusy(false);
  };
}
