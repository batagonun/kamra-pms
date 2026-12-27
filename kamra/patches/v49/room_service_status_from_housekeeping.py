"""Give every room its technical service status (phase 3, step 3-4): a room
marked Out of Order in housekeeping is Out of Order in service; every other
room is In Service. Housekeeping statuses are left as they are."""

import frappe


def execute():
	frappe.reload_doc("kamra", "doctype", "room")
	frappe.db.sql("""
		UPDATE `tabRoom`
		SET service_status = IF(housekeeping_status = 'Out of Order', 'Out of Order', 'In Service')
		WHERE service_status IS NULL OR service_status = ''
	""")
