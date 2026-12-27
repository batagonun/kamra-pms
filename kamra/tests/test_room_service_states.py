"""Room states apart (phase 3, step 3-4): a technical status (in service, out
of order, out of service) beside cleanliness and occupancy; OOO leaves the
night's inventory and OOS stays in it but is not assigned or checked into;
a VIP or house-use hold is counted on its own; the night audit keeps the
night's OOS rooms; a room a day-use guest used today takes an overnight
guest only once cleaned and inspected. Synthetic data only."""

from __future__ import annotations

import frappe
from frappe.utils import add_days, nowdate

from kamra import api, reports
from kamra import room_service as rs
from kamra.checkin import RoomNotReady, assert_room_takes_guest
from kamra.room_night_history import record_night
from kamra.tests.audit_fixtures import (
	AuditTestCase,
	make_property,
	make_reservation,
	make_room,
	make_room_type,
)

PROP = "UT Room States"


class RoomServiceStatesTestCase(AuditTestCase):
	properties = (PROP,)

	def setUp(self):
		super().setUp()
		self.today = nowdate()
		make_property(PROP, business_date=self.today)
		self.rt = make_room_type(PROP, "STD", base_price=1000)
		self.r1 = make_room(PROP, self.rt, "101")
		self.r2 = make_room(PROP, self.rt, "102")
		self.r3 = make_room(PROP, self.rt, "103")
		for r in (self.r1, self.r2, self.r3):
			frappe.db.set_value("Room", r, {"service_status": "In Service",
			                                "housekeeping_status": "Inspected",
			                                "occupancy_status": "Vacant"})

	def stats(self, date=None):
		return reports._day_stats(PROP, date or self.today, 3)

	def free(self):
		return {r.name for r in api._available_rooms_raw(
			PROP, self.rt, self.today, add_days(self.today, 1), assignable=True)}

	def test_out_of_order_leaves_the_inventory_and_comes_back_dirty(self):
		rs.apply(self.r1, "Out of Order", "Leaking pipe")
		self.assertEqual(frappe.db.get_value("Room", self.r1, "housekeeping_status"), "Out of Order")
		self.assertEqual(self.stats()["available_rooms"], 2)
		self.assertNotIn(self.r1, self.free())
		rs.apply(self.r1, "In Service")
		self.assertEqual(frappe.db.get_value("Room", self.r1,
		                                     ["service_status", "housekeeping_status"]),
		                 ("In Service", "Dirty"))
		self.assertEqual(self.stats()["available_rooms"], 3)

	def test_out_of_service_stays_in_the_inventory_but_is_not_assigned(self):
		rs.apply(self.r2, "Out of Service", "Smell after painting")
		s = self.stats()
		self.assertEqual((s["available_rooms"], s["out_of_service_rooms"]), (3, 1))
		self.assertEqual(frappe.db.get_value("Room", self.r2, "housekeeping_status"), "Inspected")
		self.assertNotIn(self.r2, self.free())
		# the channels and the booking engine still count it (it is in the inventory)
		self.assertIn(self.r2, {r.name for r in api._available_rooms_raw(
			PROP, self.rt, self.today, add_days(self.today, 1))})
		res = make_reservation(PROP, self.rt, self.today, add_days(self.today, 1))
		with self.assertRaises(RoomNotReady):
			assert_room_takes_guest(res, self.r2)
		assert_room_takes_guest(res, self.r3)  # a room in service passes

	def test_a_reason_is_given(self):
		with self.assertRaises(frappe.ValidationError):
			rs.apply(self.r1, "Out of Service")

	def test_the_housekeeping_screen_keeps_both_in_step(self):
		api.set_housekeeping_status(self.r1, "Out of Order")
		self.assertEqual(rs.service_status(self.r1), "Out of Order")
		api.set_housekeeping_status(self.r1, "Dirty")
		self.assertEqual(frappe.db.get_value("Room", self.r1, "service_status"), "In Service")

	def test_the_night_audit_keeps_the_nights_out_of_service_rooms(self):
		rs.apply(self.r1, "Out of Order", "Broken AC")
		rs.apply(self.r2, "Out of Service", "Deep clean")
		self.assertEqual(record_night(PROP, self.today), 2)
		rs.apply(self.r1, "In Service")
		rs.apply(self.r2, "In Service")
		from kamra.room_night_history import out_of_order_on, out_of_service_on
		self.assertEqual(out_of_order_on(PROP, self.today), {self.r1})
		self.assertEqual(out_of_service_on(PROP, self.today), {self.r2})
		self.assertEqual(frappe.db.get_value("Room Night Status", f"{self.r2}:{self.today}",
		                                     "reason"), "Deep clean")

	def test_vip_and_house_use_holds_are_counted_on_their_own(self):
		for room, why in ((self.r1, "VIP Hold"), (self.r2, "House Use")):
			frappe.get_doc({"doctype": "Room Block", "property": PROP, "room": room,
			                "reason": why, "block_status": "Active",
			                "from_date": self.today, "to_date": add_days(self.today, 2)}
			               ).insert(ignore_permissions=True)
		s = self.stats()
		self.assertEqual((s["vip_hold_rooms"], s["house_use_block_rooms"], s["available_rooms"]),
		                 (1, 1, 3))

	def test_an_overnight_guest_waits_for_inspection_after_day_use(self):
		du = make_reservation(PROP, self.rt, self.today, self.today, is_day_use=1)
		du.db_set({"room": self.r3, "status": "Checked In"})
		night = make_reservation(PROP, self.rt, self.today, add_days(self.today, 1))
		with self.assertRaises(RoomNotReady):
			assert_room_takes_guest(night, self.r3)  # the day-use guest is still in
		du.db_set("status", "Checked Out")
		frappe.db.set_value("Room", self.r3, "housekeeping_status", "Dirty")
		with self.assertRaises(RoomNotReady):
			assert_room_takes_guest(night, self.r3)
		frappe.db.set_value("Room", self.r3, "housekeeping_status", "Clean")
		with self.assertRaises(RoomNotReady):
			assert_room_takes_guest(night, self.r3)  # cleaned, not yet inspected
		frappe.db.set_value("Room", self.r3, "housekeeping_status", "Inspected")
		assert_room_takes_guest(night, self.r3)

	def test_rooms_get_their_service_status_on_migration(self):
		frappe.db.set_value("Room", self.r1, {"service_status": None,
		                                      "housekeeping_status": "Out of Order"})
		frappe.db.set_value("Room", self.r2, "service_status", None)
		from unittest.mock import patch

		from kamra.patches.v49.room_service_status_from_housekeeping import execute
		with patch.object(frappe, "reload_doc"):  # the schema is already there
			execute()
		self.assertEqual(frappe.db.get_value("Room", self.r1, "service_status"), "Out of Order")
		self.assertEqual(frappe.db.get_value("Room", self.r2, "service_status"), "In Service")


	def test_revpar_and_occupancy_are_on_the_available_rooms(self):
		closed = add_days(self.today, -3)
		rs.apply(self.r1, "Out of Order", "Flood")
		record_night(PROP, closed)
		rs.apply(self.r1, "In Service")
		span = reports.range_stats(PROP, closed, closed, 3)
		self.assertEqual(span["available_room_nights"], 2)
		from kamra.dashboards import group_total
		row = {"total_rooms": 3, "rooms_sold": 1, "room_revenue": 3000.0, "currency": "EGP",
		       "available_room_nights": 2}
		g = group_total([row], 1)
		self.assertEqual((g["revpar"], g["occupancy_pct"]), (1500, 50.0))
