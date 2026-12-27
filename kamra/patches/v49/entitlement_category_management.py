"""Categories managed from their own screen (27 Dec 2026): a category already
approved on a site keeps its approval (dated today, by the site), and a
derived category with a discount may extend it to the package meals and
the extras as before; each version still needs its decision number."""

import frappe
from frappe.utils import now_datetime


def execute():
	for dt in ("entitlement_category", "entitlement_category_property",
	           "entitlement_category_plan", "entitlement_category_party"):
		frappe.reload_doc("kamra", "doctype", dt)
	frappe.db.sql("""UPDATE `tabEntitlement Category` SET approved_on = %s
		WHERE status = 'Approved' AND approved_on IS NULL""", now_datetime())
	frappe.db.sql("""UPDATE `tabEntitlement Category`
		SET allows_package_meal_discount = 1, allows_extras_discount = 1
		WHERE pricing_rule = 'Derived' AND IFNULL(default_discount_bp, 0) > 0""")
	frappe.db.sql("""UPDATE `tabEntitlement Category` SET source = 'Local'
		WHERE IFNULL(source, '') = ''""")
