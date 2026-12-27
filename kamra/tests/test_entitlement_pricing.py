"""The pricing policy in piasters, against the shared cases (contract 0.4).

Pure tests (no site): run with pytest. The same JSON cases are given to WAFY
so both systems prove the same numbers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kamra.entitlement_seed import CATEGORIES
from kamra.entitlement_pricing import (
	PlanVersion,
	PricingRefused,
	Tariff,
	less,
	price_layers,
	price_night,
	round_half_away,
)

CASES = json.loads((Path(__file__).parent / "fixtures" / "contract_0_4_price_cases.json")
                   .read_text(encoding="utf-8"))
# the kind of each category as a new site seeds it (the engine itself reads
# it from the site's category list, never from a fixed list)
KINDS = {c[0]: c[2] for c in CATEGORIES}
VERSIONS = {name: PlanVersion(name=name, contract=KINDS.get(v["category"]) == "Contract", **v)
            for name, v in CASES["versions"].items()}
MISSING = CASES["tariff_nights"]["missing"]


def tariff_of(version: str, night: str):
	t = CASES["tariffs"].get(version)
	if t is None or night in MISSING.get(version, []):
		return None
	return Tariff(**t)


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["id"] for c in CASES["cases"]])
def test_shared_case(case):
	v = VERSIONS[case["version"]]
	if "refused" in case:
		with pytest.raises(PricingRefused) as e:
			price_night(v, VERSIONS, tariff_of, case["night"], case.get("party"))
		assert e.value.reason == case["refused"]
		return
	p = price_night(v, VERSIONS, tariff_of, case["night"], case.get("party"))
	a = p.agreed
	if "party_room" in case:
		assert a.accommodation + sum(a.meals.values()) == case["party_room"]
	if "extras" in case:
		assert a.extra_bed + a.child == case["extras"]
	if "infant" in case:
		assert a.infant == case["infant"]


def test_rounding_is_half_away_from_zero_in_integers():
	assert round_half_away(5, 2) == 3
	assert round_half_away(-5, 2) == -3
	assert round_half_away(4, 3) == 1
	assert less(100001, 2000) == 80001
	assert less(12345, 2000) == 9876  # 9876.0


def test_an_infant_is_never_discounted():
	t = Tariff(accommodation=100000, extra_bed=10000, child=5000, infant=3000)
	v = PlanVersion("X", "RPO", "A", "BB", base_version="P", discount_bp=2000,
	                discount_package_meals=True, discount_extras=True)
	base = PlanVersion("P", "PO", "A", "BB")
	p = price_night(v, {"P": base}, lambda n, d: t, "2027-01-01")
	assert p.agreed.infant == 3000
	assert "infant" not in p.discount


def test_the_scope_is_read_from_the_version():
	base = PlanVersion("P", "PO", "A", "BB")
	acc = PlanVersion("R1", "RPO", "A", "BB", base_version="P", discount_bp=2000)
	pkg = PlanVersion("R2", "RPO", "A", "BB", base_version="P", discount_bp=2000,
	                  discount_package_meals=True)
	t = Tariff(accommodation=120000, meals={"breakfast": 30000})
	vs = {"P": base}
	assert price_night(acc, vs, lambda n, d: t, "d").scope == "ACC"
	assert price_night(pkg, vs, lambda n, d: t, "d").scope == "ACC_PKG"


def test_a_draft_version_is_not_sold():
	v = PlanVersion("D", "PO", "A", "BB", status="Draft")
	with pytest.raises(PricingRefused):
		price_night(v, {}, lambda n, d: Tariff(1), "d")


def test_a_contract_plan_never_takes_a_discount():
	v = PlanVersion("C", "TA", "A", "HB", contract_party="NILE", discount_bp=2000, contract=True)
	with pytest.raises(PricingRefused) as e:
		price_night(v, {}, lambda n, d: Tariff(1), "2027-01-01", "NILE")
	assert e.value.reason == "CONTRACT_DISCOUNT"
	assert e.value.contract_code == "E11"


def test_the_layers_stay_apart():
	assert price_layers(126000, None, None, 150000) == {
		"reference_price": 150000, "agreed_price": 126000, "approved_price": None,
		"posted_amount": None, "price_status": "needs_approval"}
	assert price_layers(126000, 126000, 126000)["price_status"] == "approved"


WAFY = json.loads((Path(__file__).parent / "fixtures" / "shared_cases_wafy_engine.json")
                  .read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", CASES["cases"], ids=[c["id"] for c in CASES["cases"]])
def test_wafy_engine_gives_the_same_numbers(case):
	"""Each shared case as WAFY's own engine priced it (the fixture's source):
	the same piasters, the same layers, or a refusal on both sides."""
	if case["id"] in WAFY["not_run_in_wafy"]:
		pytest.skip(WAFY["not_run_in_wafy"][case["id"]])
	got = WAFY["results"][case["id"]]
	v = VERSIONS[case["version"]]
	if "refused" in case:
		assert got["ok"] is False
		assert got["code"] in WAFY["refusal_map"][case["refused"]]
		return
	assert got["ok"] is True
	p = price_night(v, VERSIONS, tariff_of, case["night"], case.get("party"))
	a = p.agreed
	room = a.accommodation + sum(a.meals.values())
	assert room == got["party_room"] == case["party_room"] if "party_room" in case else True
	# WAFY's reference is what the category is due, as KAMRA's now is: RPO's
	# own discount is no deviation
	assert got["reference"] == room and got["price_status"] == "reference"
	if "extras" in case:
		assert a.extra_bed + a.child == got["extras"] == case["extras"]
	if "infant" in case:
		assert a.infant == got["infant"] == case["infant"]
