import { Controller } from "@hotwired/stimulus";

interface GroupEntry {
  name: string;
  division: string;
}

export default class DirectoryFilterController extends Controller<HTMLElement> {
  static targets = ["datalist"];

  declare readonly datalistTarget: HTMLDataListElement;
  declare readonly hasDatalistTarget: boolean;

  private allEntries: GroupEntry[] = [];
  private knownDivisions = new Set<string>();

  connect(): void {
    const dataEl = this.element.querySelector<HTMLScriptElement>("#college-groups-data");
    if (!dataEl?.textContent) return;
    try {
      const parsed: unknown = JSON.parse(dataEl.textContent);
      if (!Array.isArray(parsed)) return;
      this.allEntries = parsed.filter(
        (item): item is GroupEntry =>
          typeof item === "object" &&
          item !== null &&
          typeof (item as GroupEntry).name === "string" &&
          typeof (item as GroupEntry).division === "string",
      );
      this.knownDivisions = new Set(
        this.allEntries.map((entry) => entry.division.trim()).filter(Boolean),
      );
      this.filter();
    } catch {
      this.allEntries = [];
    }
  }

  filter(): void {
    if (!this.hasDatalistTarget || this.allEntries.length === 0) return;
    const divisionInput = this.element.querySelector<HTMLInputElement>("#id_faculty");
    const selected = divisionInput?.value.trim() ?? "";
    const filtered =
      selected && this.knownDivisions.has(selected)
        ? this.allEntries.filter((entry) => entry.division.trim() === selected)
        : this.allEntries;

    const fragment = document.createDocumentFragment();
    for (const entry of filtered) {
      const option = document.createElement("option");
      option.value = entry.name;
      fragment.appendChild(option);
    }
    this.datalistTarget.replaceChildren(fragment);
  }
}
