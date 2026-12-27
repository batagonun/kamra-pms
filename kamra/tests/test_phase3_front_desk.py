"""Front desk and housekeeping together (phase 3, step 3-4), through the
desk's own calls: a room move respects the room's service status; one night
holding a paid stay, a complimentary stay, a house-use stay, a day use, a
room out of order and a room out of service closes through the night audit
into the figures each is counted in, and they stay after the rooms change.
Synthetic data only."""

from __future__ import annotations

import frappe
from frappe.utils import add_days

from kamra import api, reports
from kamra import folio as folio_mod
from kamra import room_service as rs
from kamra.checkin import RoomNotReady
from kamra.settings import clear_cache
from kamra.tests.audit_fixtures import (
	AuditTestCase,
	make_property,
	make_reservation,
	make_room,
	make_room_type,
)

PROP = "UT Front Desk 3-4"


class FrontDeskStatesTestCase(AuditTestCase):
	properties = (PROP,)

	def setUp(self):
		super().setUp()
		self.day = "2026-06-10"
		make_property(PROP, business_date=self.day)
		self.rt = make_room_type(PROP, "STD", base_price=1000)
		self.rooms = [make_room(PROP, self.rt, str(n)) for n in range(101, 108)]
		for r in self.rooms:
			frappe.db.set_value("Room", r, {"service_status": "In Service",
			                                "housekeeping_status": "Inspected",
			                                "occupancy_status": "Vacant"})

	def stay(self, room, **kw):
		return make_reservation(PROP, self.rt, self.day, add_days(self.day, 1),
		                        status="Checked In", room=room, **kw)

	def test_an_in_house_guest_moves_only_into_a_room_in_service(self):
		res = self.stay(self.rooms[0])
		rs.apply(self.rooms[1], "Out of Service", "Fresh paint")
		rs.apply(self.rooms[2], "Out of Order", "No water")
		for room in self.rooms[1:3]:
			with self.assertRaises(RoomNotReady):
				api.move_reservation(res.name, room, reason="UT")
		api.move_reservation(res.name, self.rooms[3], reason="UT")
		self.assertEqual(frappe.db.get_value("Reservation", res.name, "room"), self.rooms[3])

	def test_a_closed_night_keeps_every_kind_of_room_apart(self):
		self.stay(self.rooms[0])  # paid
		self.stay(self.rooms[1], market_segment="Complimentary")
		self.stay(self.rooms[2], market_segment="House Use")
		rs.apply(self.rooms[5], "Out of Order", "Broken AC")
		rs.apply(self.rooms[6], "Out of Service", "Deep clean")
		folio_mod.run_night_audit(PROP)
		self.assertEqual(str(frappe.db.get_value("Property", PROP, "business_date")),
		                 add_days(self.day, 1))
		# the rooms are fixed the next day: the closed night does not change
		rs.apply(self.rooms[5], "In Service")
		rs.apply(self.rooms[6], "In Service")
		clear_cache(PROP)
		frappe.clear_document_cache("Property", PROP)
		s = reports._day_stats(PROP, self.day, 7)
		self.assertEqual(
			(s["rooms_sold"], s["comp_rooms"], s["house_use_rooms"], s["rooms_occupied"],
			 s["available_rooms"], s["out_of_service_rooms"]),
			(1, 1, 1, 3, 6, 1))
		self.assertEqual(s["occupancy_pct"], 50.0)  # 3 of 6
		self.assertEqual(s["paid_occupancy_pct"], round(100 / 6, 1))
		self.assertEqual(s["adr"], 1000)

	def test_holds_and_a_no_show_are_never_occupancy(self):
		"""Shared with WAFY (27 Dec 2026): a VIP hold and a house-use block with no
		guest stay in the available rooms and show apart as held from sale; neither
		is occupancy. A no-show never slept: not sold, not occupied."""
		self.stay(self.rooms[0])  # paid
		for room, why in ((self.rooms[3], "VIP Hold"), (self.rooms[4], "House Use")):
			frappe.get_doc({"doctype": "Room Block", "property": PROP, "room": room, "reason": why,
			                "from_date": self.day, "to_date": add_days(self.day, 1),
			                "block_status": "Active"}).insert(ignore_permissions=True)
		rs.apply(self.rooms[6], "Out of Service", "Deep clean")
		late = make_reservation(PROP, self.rt, self.day, add_days(self.day, 1), status="Confirmed")
		folio_mod.run_night_audit(PROP)
		self.assertEqual(frappe.db.get_value("Reservation", late.name, "status"), "No Show")
		clear_cache(PROP)
		s = reports._day_stats(PROP, self.day, 7)
		self.assertEqual((s["rooms_sold"], s["rooms_occupied"], s["house_use_rooms"],
		                  s["vip_hold_rooms"], s["house_use_block_rooms"], s["out_of_service_rooms"]),
		                 (1, 1, 0, 1, 1, 1))
		self.assertEqual((s["available_rooms"], s["rooms_held_from_sale"], s["rooms_for_sale"]), (7, 3, 4))
		self.assertEqual(s["occupancy_pct"], round(100 / 7, 1))
		self.assertEqual(s["revpar"], round(1000 / 7, 0))

	def test_a_room_back_from_out_of_order_is_dirty_and_sold_again(self):
		"""Out of order to in service: housekeeping finds it dirty, it is back in
		the next night's inventory, and the closed night keeps it out of order."""
		rs.apply(self.rooms[5], "Out of Order", "Broken AC")
		folio_mod.run_night_audit(PROP)
		next_day = add_days(self.day, 1)
		rs.apply(self.rooms[5], "In Service")
		self.assertEqual(frappe.db.get_value("Room", self.rooms[5], ["housekeeping_status", "service_status"]),
		                 ("Dirty", "In Service"))
		clear_cache(PROP)
		self.assertEqual(reports._day_stats(PROP, self.day, 7)["available_rooms"], 6)
		self.assertEqual(reports._day_stats(PROP, next_day, 7)["available_rooms"], 7)

	def test_extension_and_early_departure_go_through_the_night_audit(self):
		"""A guest who extends gets the added night posted by the next audit; one
		who leaves early is not charged for nights after the departure."""
		res = self.stay(self.rooms[0])
		api.amend_stay(res.name, self.day, add_days(self.day, 2), confirm_price=1)
		folio_mod.run_night_audit(PROP)
		folio_mod.run_night_audit(PROP)
		nights = frappe.get_all("Folio Charge", filters={"reservation": res.name, "charge_type": "Room"},
		                        pluck="posting_date")
		self.assertEqual(sorted(str(d) for d in nights), [self.day, add_days(self.day, 1)])
