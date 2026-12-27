"""The full JSON Schema of contract 0.4 (WAFY's own files, copied in
kamra/integration_contract_0_4), validated with the jsonschema library
(draft 2020-12): the review of 27 Dec 2026 found that checking only types
and required fields let through a plan version of 0 and an approval number
too short for an approved exception. Pure tests, no Frappe site."""

from __future__ import annotations

import copy
import json
import os

import pytest

from kamra.wafy_exchange import ExchangeRejected, validate_schema

HERE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "integration_contract_0_4")


def _load(name):
	with open(os.path.join(HERE, name), encoding="utf-8") as f:
		return json.load(f)


EXAMPLE = _load("daily_close.example.json")
CLOSE = _load("daily_close.schema.json")
ENVELOPE = _load("envelope.schema.json")


def _close(**line):
	payload = copy.deepcopy(EXAMPLE["payload"])
	payload["stay_lines"][0].update(line)
	return payload


def test_the_contract_example_is_valid():
	validate_schema(EXAMPLE["payload"], CLOSE)
	validate_schema(EXAMPLE, ENVELOPE)


def test_a_plan_version_of_zero_is_refused():
	with pytest.raises(ExchangeRejected) as e:
		validate_schema(_close(plan_version=0), CLOSE)
	assert e.value.code == "E04" and "plan_version" in str(e.value)


def test_an_approved_exception_needs_a_real_number():
	with pytest.raises(ExchangeRejected):
		validate_schema(_close(price_status="approved_exception", approved_price=100,
		                       approval_ref="A"), CLOSE)
	validate_schema(_close(price_status="approved_exception", approved_price=100,
	                       approval_ref="PEX-2027-00001"), CLOSE)


def test_a_price_that_needs_approval_has_no_approved_price():
	with pytest.raises(ExchangeRejected):
		validate_schema(_close(price_status="needs_approval", approved_price=100), CLOSE)


def test_a_benefit_needs_its_approval_number():
	payload = copy.deepcopy(EXAMPLE["payload"])
	payload["benefits"] = [{"kind": "HU", "room_type": "DBL", "rooms": 1,
	                        "reference_value": 100, "approval_ref": ""}]
	with pytest.raises(ExchangeRejected):
		validate_schema(payload, CLOSE)


def test_no_guest_data_and_no_unknown_fields():
	payload = copy.deepcopy(EXAMPLE["payload"])
	payload["guests"] = ["x"]
	with pytest.raises(ExchangeRejected):
		validate_schema(payload, CLOSE)
	with pytest.raises(ExchangeRejected):
		validate_schema(_close(no_show_net=5), CLOSE)


def test_the_old_partial_check_missed_these():
	"""The checker the tests used before (types, required fields, enums)
	passes the two cases the full schema refuses."""
	from kamra.tests.legacy_schema_check import check
	check(_close(plan_version=0), CLOSE)
	check(_close(price_status="approved_exception", approved_price=100, approval_ref="A"), CLOSE)
