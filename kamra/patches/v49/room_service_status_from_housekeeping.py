"""Give every room its technical service status (phase 3, step 3-4): a room
marked Out of Order in housekeeping is Out of Order in service; every other
room is In Service. Housekeeping statuses are left as they are.

Adding the column fills it with its default (In Service) on every row, so
rooms out of order are set by their housekeeping status, whatever the column
holds (the migration test caught a first version that only filled empty
values)."""

import frappe


def execute():
	frappe.reload_doc("kamra", "doctype", "room")
	frappe.db.sql("""
		UPDATE `tabRoom` SET service_status = 'Out of Order'
		WHERE housekeeping_status = 'Out of Order'
		  AND IFNULL(service_status, '') != 'Out of Order'
	""")
	frappe.db.sql("""
		UPDATE `tabRoom` SET service_status = 'In Service'
		WHERE IFNULL(service_status, '') = ''
	""")
