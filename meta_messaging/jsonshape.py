# SPDX-License-Identifier: AGPL-3.0-or-later
"""Type guards for parsed JSON (pure, no Frappe): an ``isinstance`` check narrows an ``object`` to a dict or list
whose contents the type checker cannot see, and these narrow it to ones whose contents are plain ``object``."""

from __future__ import annotations

from typing import TypeGuard


def is_object(value: object) -> TypeGuard[dict[str, object]]:
	"""Whether a parsed JSON value is an object (JSON object keys are always strings)."""
	return isinstance(value, dict)


def is_list(value: object) -> TypeGuard[list[object]]:
	"""Whether a parsed JSON value is an array."""
	return isinstance(value, list)
