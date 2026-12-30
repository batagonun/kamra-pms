import json

import frappe

from kamra.csrf import session_csrf_token

no_cache = 1


def get_context(context):
	"""The Go Live screen, for the system manager alone. It shows what
	kamra.start says and presses nothing by itself: every rule is there."""
	if frappe.session.user == "Guest":
		frappe.local.flags.redirect_location = "/login?redirect-to=/go-live"
		raise frappe.Redirect
	from kamra.authz import IT_ADMIN
	if not set(IT_ADMIN) & set(frappe.get_roles()):
		raise frappe.PermissionError
	context.no_cache = 1
	context.no_header = context.no_breadcrumbs = 1
	context.token = json.dumps(session_csrf_token()).replace("<", "\\u003c")
	return context
