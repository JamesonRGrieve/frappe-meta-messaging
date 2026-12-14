# SPDX-License-Identifier: AGPL-3.0-or-later
"""core_fields.py against the custom-field fixtures, both ways: every declared field exists on that
doctype with a matching fieldtype (and, for a Select or Table, the same options), and every data field
the fixtures add to a core doctype is declared. Pure: it parses the module and reads the JSON, so it
needs no site.

The reference copy (frappe-new-home-warranty). An app copies it changing only PREFIX. It is written to
read cleanly at 110 columns; an app whose ruff line-length differs may let `ruff format` rewrap it,
and changes nothing else."""

from __future__ import annotations

import ast
import json
import re
import unittest
from importlib import import_module
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
PREFIX = "meta_"
# Layout-only fieldtypes hold no value, so frappe's own generated types leave them out too.
NO_VALUE = {"Section Break", "Column Break", "Tab Break", "HTML", "Heading", "Button", "Fold", "Image"}
# A capitalised word, a run of capitals before a capitalised word (an acronym), or a trailing run of capitals.
WORD = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z0-9]+|[A-Z]+|[0-9]+")

type Declared = dict[tuple[str, str], tuple[str, str | None]]
"""(doctype, fieldname) → (fieldtype, options it implies: a Select's choices or a Table's doctype)."""


def words(camel: str) -> str:
	"""A class name as a doctype name: TimesheetDetail → Timesheet Detail, CRMDeal → CRM Deal."""
	return " ".join(WORD.findall(camel))


def declared_type(annotation: ast.expr) -> tuple[str, str | None]:
	"""`DF.Link | None` → ("Link", None); `DF.Literal["", "A"]` → ("Select", "\\nA");
	`DF.Table[X]` → ("Table", "X")."""
	if isinstance(annotation, ast.BinOp):
		annotation = annotation.left
	options = None
	if isinstance(annotation, ast.Subscript):
		inner = annotation.slice
		if isinstance(inner, ast.Tuple):
			options = "\n".join(str(ast.literal_eval(item)) for item in inner.elts)
		elif isinstance(inner, ast.Name):
			options = words(inner.id)
		else:
			options = str(ast.literal_eval(inner))
		annotation = annotation.value
	assert isinstance(annotation, ast.Attribute), ast.dump(annotation)
	name = annotation.attr
	return ("Select" if name == "Literal" else words(name)), options


def declared() -> Declared:
	tree = ast.parse((APP / "core_fields.py").read_text())
	found: Declared = {}
	for node in ast.walk(tree):
		if isinstance(node, ast.ClassDef):
			(base,) = node.bases
			assert isinstance(base, ast.Name)
			for item in node.body:
				assert isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name)
				found[(words(base.id), item.target.id)] = declared_type(item.annotation)
	return found


def fixtures() -> Declared:
	rows = json.loads((APP / "fixtures" / "custom_field.json").read_text())
	return {
		(row["dt"], row["fieldname"]): (
			row["fieldtype"],
			row.get("options") if row["fieldtype"] in ("Select", "Table") else None,
		)
		for row in rows
		if row["fieldname"].startswith(PREFIX) and row["fieldtype"] not in NO_VALUE
	}


class TestCoreFields(unittest.TestCase):
	def test_declared_fields_match_the_fixtures(self) -> None:
		self.assertEqual(declared(), fixtures())

	def test_the_classes_exist_only_for_the_type_checker(self) -> None:
		# Imported here so coverage measures the module, which nothing imports at run time.
		module = import_module(f"{APP.name}.core_fields")
		self.assertFalse([name for name, value in vars(module).items() if isinstance(value, type)])

	def test_annotation_forms(self) -> None:
		self.assertEqual(words("PurchaseInvoiceItem"), "Purchase Invoice Item")
		self.assertEqual(words("CRMDeal"), "CRM Deal")
		self.assertEqual(words("FCRMSettings"), "FCRM Settings")
		self.assertEqual(words("HTMLEditor"), "HTML Editor")
		self.assertEqual(words("CRMDealCRM"), "CRM Deal CRM")
		self.assertEqual(words("Address2"), "Address2")
		self.assertEqual(declared_type(ast.parse("DF.Link | None", mode="eval").body), ("Link", None))
		self.assertEqual(declared_type(ast.parse('DF.Literal["", "A", "B"]', mode="eval").body), ("Select", "\nA\nB"))
		self.assertEqual(declared_type(ast.parse('DF.Literal["A"]', mode="eval").body), ("Select", "A"))
		self.assertEqual(
			declared_type(ast.parse("DF.Table[RetainerPeriod]", mode="eval").body),
			("Table", "Retainer Period"),
		)
		self.assertEqual(declared_type(ast.parse("DF.SmallText | None", mode="eval").body), ("Small Text", None))
