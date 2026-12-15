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
from typing import Any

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


def _component(raw: dict[str, Any], kind: str) -> dict[str, Any]:
	for component in raw.get("components") or []:
		if isinstance(component, dict) and str(component.get("type") or "").upper() == kind:
			return component
	return {}


def _needs_other_values(raw: dict[str, Any]) -> bool:
	"""A part other than the body that would need a value at send time."""
	for component in raw.get("components") or []:
		if not isinstance(component, dict):
			continue
		kind = str(component.get("type") or "").upper()
		if kind not in PLAIN_COMPONENTS:
			return True
		if kind == "HEADER" and (
			str(component.get("format") or "TEXT").upper() != "TEXT"
			or ANY_PLACEHOLDER.search(str(component.get("text") or ""))
		):
			return True
		buttons = component.get("buttons") if kind == "BUTTONS" else None
		for button in buttons if isinstance(buttons, list) else []:
			if not isinstance(button, dict):
				continue
			if str(button.get("type") or "").upper() in VALUE_BUTTONS or "{{" in str(button.get("url") or ""):
				return True
	return False


def sendable(raw: Any) -> Template | None:
	"""The template, if this app can send it."""
	if not isinstance(raw, dict) or raw.get("status") != APPROVED or not raw.get("name") or not raw.get("language"):
		return None
	if str(raw.get("parameter_format") or "").upper() == NAMED or _needs_other_values(raw):
		return None
	body = str(_component(raw, "BODY").get("text") or "")
	numbered = PLACEHOLDER.findall(body)
	numbers = {int(number) for number in numbered}
	# Every placeholder numbered, and numbered 1..n without a gap.
	if len(ANY_PLACEHOLDER.findall(body)) != len(numbered) or numbers != set(range(1, len(numbers) + 1)):
		return None
	return Template(
		name=str(raw["name"]),
		language=str(raw["language"]),
		category=str(raw.get("category") or ""),
		parameter_count=len(numbers),
		body=body,
	)


def fill(body: str, values: list[str]) -> str:
	"""The body as sent: ``{{n}}`` replaced by the n-th value."""
	return PLACEHOLDER.sub(lambda match: values[int(match.group(1)) - 1], body)
