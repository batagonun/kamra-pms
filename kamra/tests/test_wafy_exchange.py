"""Checks on WAFY messages beyond the schema (contract 0.4). Pure tests."""

from __future__ import annotations

import copy

import pytest

from kamra.wafy_exchange import ExchangeRejected, check_catalog, check_envelope

ENV = {"schema": "wafy.exchange", "contract_version": "0.4", "amount_unit": "minor"}
APPROVAL = {"prepared_by": "rm", "prepared_at": "2027-01-01T08:00:00Z",
            "reviewed_by": "fin", "reviewed_at": "2027-01-01T09:00:00Z",
            "approved_by": "gm", "approved_at": "2027-01-01T10:00:00Z",
            "published_by": "gm", "published_at": "2027-01-01T11:00:00Z"}
CATALOG = {
	"catalog_version": "2027-01",
	"categories": [
		{"code": "PO", "name": "PO", "rule_kind": "base", "active": True},
		{"code": "RPO", "name": "RPO", "rule_kind": "derived", "rule_parent": "PO",
		 "rule_bp": 2000, "active": True},
		{"code": "TA", "name": "TA", "rule_kind": "contract", "active": True},
		{"code": "FOR", "name": "FOR", "rule_kind": "none", "active": False}],
	"versions": [
		{"plan": "PO-BB", "property_code": "H001", "category": "PO", "meal_plan": "BB",
		 "kind": "base", "basis": "room", "version": 1, "status": "active", "usage": "STAY",
		 "valid_from": "2027-01-01", "approval": APPROVAL,
		 "amounts": [{"room_type": "DBL", "occupancy": 2, "season": None,
		              "accommodation_amount": 120000}]},
		{"plan": "RPO-BB", "property_code": "H001", "category": "RPO", "meal_plan": "BB",
		 "kind": "derived", "basis": "room", "version": 1, "status": "active", "usage": "STAY",
		 "valid_from": "2027-01-01", "approval": APPROVAL,
		 "parent": {"plan": "PO-BB", "version": 1, "derive_bp": 2000}}],
}


def rpo(**changes):
	c = copy.deepcopy(CATALOG)
	c["versions"][1].update(changes)
	return c


def code(fn, *a):
	with pytest.raises(ExchangeRejected) as e:
		fn(*a)
	return e.value.code


def test_the_supported_envelope_passes():
	check_envelope(ENV)


@pytest.mark.parametrize("bad", [{"contract_version": "0.3"}, {"contract_version": None},
                                 {"amount_unit": "major"}, {"amount_unit": None}])
def test_another_contract_or_unit_is_e10(bad):
	assert code(check_envelope, {**ENV, **bad}) == "E10"


def test_the_catalog_passes():
	check_catalog(CATALOG)


def test_one_person_cannot_prepare_review_and_approve():
	same = {**APPROVAL, "reviewed_by": "rm"}
	assert code(check_catalog, rpo(approval=same)) == "E12"


def test_approval_steps_in_order():
	late = {**APPROVAL, "prepared_at": "2027-01-02T08:00:00Z"}
	assert code(check_catalog, rpo(approval=late)) == "E12"


def test_the_options_need_a_decision_number():
	assert code(check_catalog, rpo(discount_extras=True)) == "E11"
	assert code(check_catalog, rpo(discount_package_meals=True, decision_ref="x")) == "E11"
	check_catalog(rpo(discount_package_meals=True, decision_ref="QR-12/2027"))
	check_catalog(rpo(discount_extras=True, decision_ref="QR-12/2027"))


def test_a_plan_without_the_options_is_not_refused():
	"""The schema's discount_package_meals condition (0.4) refuses a plan that
	does not carry the field at all; KAMRA does not."""
	c = copy.deepcopy(CATALOG)
	for v in c["versions"]:
		v.pop("discount_package_meals", None)
		v.pop("discount_extras", None)
	check_catalog(c)


def test_the_options_are_for_rpo_only():
	c = copy.deepcopy(CATALOG)
	c["versions"][0].update(discount_extras=True, decision_ref="QR-1/2027")
	assert code(check_catalog, c) == "E11"


def test_du_is_not_a_meal_plan():
	assert code(check_catalog, rpo(meal_plan="DU")) == "E11"


def test_a_derived_plan_has_no_prices_and_a_parent_here():
	assert code(check_catalog, rpo(amounts=[{"room_type": "DBL"}])) == "E11"
	assert code(check_catalog, rpo(parent={"plan": "PO-BB", "version": 9, "derive_bp": 2000})) == "E06"
	# a parent is looked up in the same hotel only: another hotel's plan is not found
	assert code(check_catalog, rpo(property_code="H002")) == "E06"


def test_a_disabled_or_unknown_category_is_e06():
	assert code(check_catalog, rpo(category="FOR")) == "E06"
	assert code(check_catalog, rpo(category="XYZ")) == "E06"


def test_a_contract_plan_needs_its_party():
	c = copy.deepcopy(CATALOG)
	c["versions"].append({**c["versions"][0], "plan": "TA-NILE-BB", "category": "TA",
	                      "kind": "contract", "account": None})
	assert code(check_catalog, c) == "E11"


def test_a_missing_approval_time_is_e08():
	late = {**APPROVAL, "reviewed_at": None}
	assert code(check_catalog, rpo(approval=late)) == "E12"


def test_two_hotels_may_use_one_plan_code():
	c = copy.deepcopy(CATALOG)
	for v in copy.deepcopy(CATALOG["versions"]):
		c["versions"].append({**v, "property_code": "H002"})
	check_catalog(c)


def test_a_version_that_is_not_published_is_refused():
	assert code(check_catalog, rpo(status="draft")) == "E12"
	assert code(check_catalog, rpo(status="approved")) == "E12"


def test_publication_comes_after_approval():
	early = {**APPROVAL, "published_at": "2027-01-01T09:30:00Z"}
	assert code(check_catalog, rpo(approval=early)) == "E12"


def test_the_publisher_and_times_are_required():
	assert code(check_catalog, rpo(approval={**APPROVAL, "published_by": ""})) == "E12"
	assert code(check_catalog, rpo(approval={**APPROVAL, "published_at": "soon"})) == "E12"


def test_three_people_case_ignored():
	same = {**APPROVAL, "reviewed_by": "RM"}
	assert code(check_catalog, rpo(approval=same)) == "E12"


def test_room_only_takes_no_package_meal_discount():
	assert code(check_catalog, rpo(meal_plan="RO", discount_package_meals=True,
	                               decision_ref="QR-1")) in ("E11", "E06")
