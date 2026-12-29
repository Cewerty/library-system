from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import cast

from django import forms, template
from django.conf import settings
from django.forms import BoundField
from django.templatetags.static import static
from django.utils.html import format_html
from django.utils.safestring import SafeString, mark_safe

register = template.Library()
logger = logging.getLogger(__name__)

INPUT_CLASSES = (
    "input min-h-11 w-full bg-white border border-gray-300 rounded-lg py-2 px-4 "
    "block appearance-none leading-normal text-gray-700 focus:outline-none"
)
SELECT_CLASSES = (
    "select min-h-11 w-full bg-white border border-gray-300 rounded-lg py-2 px-4 "
    "block leading-normal text-gray-700 focus:outline-none"
)
TEXTAREA_CLASSES = (
    "textarea min-h-24 w-full bg-white border border-gray-300 rounded-lg py-2 px-4 "
    "block leading-normal text-gray-700 focus:outline-none"
)
CHECKBOX_CLASSES = "checkbox checkbox-sm"


def _vite_manifest() -> dict[str, object] | None:
    manifest_path = Path(settings.BASE_DIR) / "static" / "dist" / ".vite" / "manifest.json"
    if not manifest_path.exists():
        logger.warning("Vite manifest is missing at %s; run npm run build", manifest_path)
        return None
    try:
        raw: object = json.loads(manifest_path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        logger.exception("Unable to read Vite manifest at %s", manifest_path)
        return None
    if not isinstance(raw, dict):
        return None
    parsed = cast("dict[object, object]", raw)
    result: dict[str, object] = {}
    for key, value in parsed.items():
        if isinstance(key, str):
            result[key] = value
    return result


def _manifest_entry(manifest: dict[str, object]) -> dict[str, object] | None:
    for key in ("frontend/src/main.ts", "main"):
        entry = manifest.get(key)
        if isinstance(entry, dict):
            parsed = cast("dict[object, object]", entry)
            result: dict[str, object] = {}
            for item_key, value in parsed.items():
                if isinstance(item_key, str):
                    result[item_key] = value
            return result
    return None


@register.simple_tag
def vite_assets() -> SafeString:
    manifest = _vite_manifest()
    if manifest is None:
        return mark_safe("<!-- vite manifest missing; run npm run build -->")
    entry = _manifest_entry(manifest)
    if entry is None:
        return mark_safe("<!-- vite entry missing in manifest -->")

    parts: list[SafeString] = []
    css_files = entry.get("css", [])
    if isinstance(css_files, list):
        for css_file in cast("list[object]", css_files):
            if isinstance(css_file, str):
                parts.append(
                    format_html(
                        '<link rel="stylesheet" href="{}">',
                        static(f"dist/{css_file}"),
                    )
                )
    file_value = entry.get("file")
    if isinstance(file_value, str):
        parts.append(
            format_html(
                '<script type="module" src="{}"></script>',
                static(f"dist/{file_value}"),
            )
        )
    return mark_safe("\n  ".join(str(part) for part in parts))


def _input_classes(field: BoundField) -> str:
    widget = field.field.widget
    if isinstance(widget, forms.Select):
        classes = SELECT_CLASSES
    elif isinstance(widget, forms.Textarea):
        classes = TEXTAREA_CLASSES
    elif isinstance(widget, forms.CheckboxInput):
        classes = CHECKBOX_CLASSES
    else:
        classes = INPUT_CLASSES
    if field.errors:
        classes += " border-red-500 field-invalid"
    return classes


@register.filter
def ui_field(field: BoundField) -> SafeString:
    attrs: dict[str, str | bool] = {"class": _input_classes(field)}
    described_by: list[str] = []
    if field.errors:
        attrs["aria-invalid"] = "true"
        described_by.append(f"{field.auto_id}-error")
    if field.help_text:
        described_by.append(f"{field.auto_id}-help")
    if described_by:
        attrs["aria-describedby"] = " ".join(described_by)
    if field.field.required:
        attrs["aria-required"] = "true"
    return field.as_widget(attrs=attrs)
