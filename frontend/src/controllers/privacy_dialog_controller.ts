import { Controller } from "@hotwired/stimulus";

export default class PrivacyDialogController extends Controller<HTMLElement> {
  static targets = ["dialog"];

  declare readonly dialogTarget: HTMLDialogElement;
  declare readonly hasDialogTarget: boolean;

  open(event: MouseEvent): void {
    if (!this.hasDialogTarget) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
      return;
    }
    if (typeof this.dialogTarget.showModal !== "function") return;
    event.preventDefault();
    if (!this.dialogTarget.open) {
      this.dialogTarget.showModal();
    }
  }

  close(): void {
    if (this.hasDialogTarget && this.dialogTarget.open) {
      this.dialogTarget.close();
    }
  }

  backdropClick(event: MouseEvent): void {
    if (this.hasDialogTarget && event.target === this.dialogTarget) {
      this.dialogTarget.close();
    }
  }
}
