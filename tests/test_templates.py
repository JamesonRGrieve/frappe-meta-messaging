# SPDX-License-Identifier: AGPL-3.0-or-later
"""Template shapes follow the WhatsApp Cloud API's message_templates list (name, language, category, status,
parameter_format, components)."""

from typing import Any

import pytest

from meta_messaging.templates import Template, fill, sendable


def template(*components: object, **fields: object) -> dict[str, Any]:
	return {
		"name": "order_update",
		"language": "en_US",
		"category": "UTILITY",
		"status": "APPROVED",
		"components": list(components),
		**fields,
	}


BODY = {"type": "BODY", "text": "Hi {{1}}, your order {{2}} is ready. Thanks, {{1}}!"}


def test_an_approved_template_with_body_parameters() -> None:
	raw = template(
		{"type": "HEADER", "format": "TEXT", "text": "Order update"},
		BODY,
		{"type": "FOOTER", "text": "Reply STOP to opt out"},
		{
			"type": "BUTTONS",
			"buttons": [{"type": "QUICK_REPLY", "text": "Thanks"}, {"type": "URL", "url": "https://x"}, "x"],
		},
		"x",
	)
	assert sendable(raw) == Template(
		name="order_update", language="en_US", category="UTILITY", parameter_count=2, body=BODY["text"]
	)


def test_a_template_without_parameters_or_body() -> None:
	assert sendable(template({"type": "BODY", "text": "Hello world"}, category=None)) == Template(
		name="order_update", language="en_US", category="", parameter_count=0, body="Hello world"
	)
	bare = sendable({"name": "hi", "language": "en", "status": "APPROVED"})
	assert bare is not None and (bare.parameter_count, bare.body) == (0, "")


@pytest.mark.parametrize(
	"raw",
	[
		"x",
		template(BODY, status="PENDING"),
		template(BODY, name=""),
		template(BODY, language=None),
		template(BODY, parameter_format="NAMED"),
		template({"type": "HEADER", "format": "IMAGE"}, BODY),
		template({"type": "HEADER", "format": "TEXT", "text": "For {{1}}"}, BODY),
		template(BODY, {"type": "BUTTONS", "buttons": [{"type": "URL", "url": "https://x/{{1}}"}]}),
		template(BODY, {"type": "BUTTONS", "buttons": [{"type": "COPY_CODE"}]}),
		template({"type": "CAROUSEL"}),
		template({"type": "BODY", "text": "Hi {{name}}"}),
		template({"type": "BODY", "text": "Hi {{2}}"}),
	],
)
def test_templates_this_app_cannot_fill_are_left_out(raw: object) -> None:
	assert sendable(raw) is None


def test_fill_puts_each_value_in_its_place() -> None:
	assert fill(str(BODY["text"]), ["Ada", "#42"]) == "Hi Ada, your order #42 is ready. Thanks, Ada!"
	assert fill("Hi {{ 1 }}", ["{{2}}"]) == "Hi {{2}}"
