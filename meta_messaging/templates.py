# SPDX-License-Identifier: AGPL-3.0-or-later
"""WhatsApp message templates as the Graph API lists them (WhatsApp Cloud API → Templates), reduced to what this app
can send (pure, no Frappe).

A template is sendable here when it is APPROVED, numbers its parameters (``{{1}}``, ``{{2}}``, ...: not the NAMED
format) and has parameters only in its body: a header with a parameter or with media, a button that takes a value
(a dynamic URL, a copy code, a one-time password, a flow, a catalog) or a carousel needs values this app has no
place to hold, so such a template is left out of the channel's list rather than failing at send time."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, cast

APPROVED = "APPROVED"
NAMED = "NAMED"
PLACEHOLDER = re.compile(r"\{\{\s*(\d+)\s*\}\}")
ANY_PLACEHOLDER = re.compile(r"\{\{[^{}]*\}\}")
PLAIN_COMPONENTS = frozenset({"HEADER", "BODY", "FOOTER", "BUTTONS"})
VALUE_BUTTONS = frozenset({"COPY_CODE", "OTP", "FLOW", "CATALOG", "MPM"})


@dataclass(frozen=True)
class Template:
	name: str
	language: str
	category: str
	parameter_count: int
	body: str


def _objects(value: Any) -> list[dict[str, Any]]:
	"""The JSON objects in a list (a template's components, a component's buttons); anything else is skipped."""
	items = cast("list[Any]", value) if isinstance(value, list) else []
	return [cast("dict[str, Any]", item) for item in items if isinstance(item, dict)]


def _upper(part: dict[str, Any], key: str, default: str = "") -> str:
	return str(part.get(key) or default).upper()


def _component(raw: dict[str, Any], kind: str) -> dict[str, Any]:
	for component in _objects(raw.get("components")):
		if _upper(component, "type") == kind:
			return component
	return {}


def _needs_other_values(raw: dict[str, Any]) -> bool:
	"""A part other than the body that would need a value at send time."""
	for component in _objects(raw.get("components")):
		kind = _upper(component, "type")
		if kind not in PLAIN_COMPONENTS:
			return True
		if kind == "HEADER" and (
			_upper(component, "format", "TEXT") != "TEXT" or ANY_PLACEHOLDER.search(str(component.get("text") or ""))
		):
			return True
		for button in _objects(component.get("buttons")) if kind == "BUTTONS" else []:
			if _upper(button, "type") in VALUE_BUTTONS or "{{" in str(button.get("url") or ""):
				return True
	return False


def sendable(raw: Any) -> Template | None:
	"""The template, if this app can send it."""
	template = cast("dict[str, Any]", raw) if isinstance(raw, dict) else {}
	if template.get("status") != APPROVED or not template.get("name") or not template.get("language"):
		return None
	if _upper(template, "parameter_format") == NAMED or _needs_other_values(template):
		return None
	body = str(_component(template, "BODY").get("text") or "")
	numbered: list[str] = PLACEHOLDER.findall(body)
	numbers = {int(number) for number in numbered}
	# Every placeholder numbered, and numbered 1..n without a gap.
	if len(ANY_PLACEHOLDER.findall(body)) != len(numbered) or numbers != set(range(1, len(numbers) + 1)):
		return None
	return Template(
		name=str(template["name"]),
		language=str(template["language"]),
		category=str(template.get("category") or ""),
		parameter_count=len(numbers),
		body=body,
	)


def fill(body: str, values: list[str]) -> str:
	"""The body as sent: ``{{n}}`` replaced by the n-th value."""
	return PLACEHOLDER.sub(lambda match: values[int(match.group(1)) - 1], body)
