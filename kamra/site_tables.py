"""Which tables of KAMRA are a hotel's setup and which are its operation
(go-live plan, 30 Dec 2026). The official site starts from the setup of the
training site and from nothing else, so every doctype stands in one of the
lists below; one that stands in none stops the move (kamra.official_site).
A child table goes with its parent.

SETUP: moved after the go-ahead, with
- drop: fields that belong to the operation or to one machine, left at their
  default on the official site (a room's status, a balance, a counter);
- set: a value given on the official site whatever training had, so a link to
  the outside world arrives switched off;
- only: the rows that move, by a field's values (approved, not a draft).
Password fields never move, wherever they are: they are typed again.

OPERATION: what the hotel did. It stays in the archive and starts empty.
  LOGS are the part of it written while the site is still being prepared.
AGAIN: setup that is made again by hand on the official site, as it is a key
to something or belongs to one machine."""

SETUP = {
	"Property": {"drop": ("business_date",)},
	"Property Setting": {"not": {"setting_key": ("daily_version_before_06",)}},
	# rooms and their equipment
	"HK Building": {},
	"Floor": {},
	"Room Type": {},
	"Room": {"drop": ("housekeeping_status", "occupancy_status", "service_status", "service_reason", "service_until")},
	"Sellable Unit": {},
	"Room Asset Item": {},
	"Room Asset": {},
	"Room Asset Room": {},
	# categories, prices and contracts
	"Entitlement Category": {"only": {"status": ("Approved", "Disabled")}},
	"Meal Plan": {},
	"Rate Plan": {},
	"Rate Plan Version": {"only": {"status": ("Approved",)}, "drop": ("base_version",)},
	"Season": {},
	"Night Occupancy Price": {},
	"Holiday Package": {},
	"Long Stay Discount": {},
	"Booking Window Discount": {},
	"Hurdle Rate": {},
	"Rate Restriction": {},
	"Rate Guardrail": {},
	"Discount Voucher": {"drop": ("times_used",)},
	"Corporate Account": {},
	"City Ledger Account": {"drop": ("balance", "restricted", "restricted_reason", "idempotency_key")},
	"Travel Agent": {},
	"Group Contract": {"only": {"status": ("Approved",)}},
	"Contract Holiday": {"only": {"status": ("Approved",), "team": (None, "")}},  # a team's own holidays stay with the team
	"Revenue Budget": {},
	"Transaction Code": {},
	"Reason Code": {},
	"Unit Owner": {},
	# housekeeping
	"HK Grade": {},
	"HK Shift": {},
	"HK Supervision Group": {},
	"HK Section": {},
	"HK Section Room": {},
	"HK Staff": {},
	"HK Area": {},
	"HK Area Schedule": {},
	"Turnover Profile": {},
	"Cleaning Checklist": {},
	"SOP Template": {},
	"Laundry Rate": {},
	# food and beverage, events, recreation
	"Kitchen Printer": {"drop": ("last_seen", "last_printed", "last_error")},
	"POS Outlet": {},
	"Ingredient": {},
	"Ingredient Stock": {"drop": ("qty_on_hand", "last_counted_at", "last_counted_by")},
	"Menu Modifier Option": {},
	"Menu Modifier Group": {},
	"Menu Item": {},
	"Venue": {},
	"Banquet Dish": {},
	"Banquet Menu": {},
	"Banquet Service Item": {},
	"Banquet Package": {},
	"Banquet Event Template": {},
	"Banquet Checklist Template": {},
	"Recreation Facility": {},
	"Recreation Plan": {},
	"Recreation Therapist": {},
	"Recreation Treatment": {},
	"Experience": {},
	"Vendor": {},
	# cash desks
	"Cashier": {},
	"Cashier Terminal": {},
	"Phone Rate": {},
	# reports the hotel built
	"Kamra Custom Report": {"drop": ("last_sent_on",), "set": {"schedule_frequency": ""}},
	# links to the outside world: they arrive switched off and without their keys
	"AI Assistant Settings": {"set": {"enabled": 0}},
	"Payment Gateway Settings": {"set": {"enabled": 0}, "drop": ("key_id",)},
	"ETA Settings": {"set": {"enabled": 0}},
	"ZATCA Settings": {"set": {"enabled": 0}, "drop": (
		"onboarding_status", "egs_serial", "csid_certificate", "last_icv", "last_invoice_hash")},
	"Channel Manager Connection": {"set": {"active": 0}, "drop": (
		"last_full_sync", "last_push", "last_push_status")},
	"Channel Provider Connection": {"set": {"active": 0}},
	"Channel Room Mapping": {},
	"Outbound Webhook": {"set": {"active": 0}, "drop": (
		"last_status", "last_delivery_on", "consecutive_failures")},
	"iCal Feed": {"set": {"active": 0}, "drop": ("export_url", "export_token", "last_sync", "last_status")},
	"Phone System": {"set": {"enabled": 0}, "drop": (
		"last_sync_at", "last_sync_ok", "started_at", "last_error")},
	"Phone Extension": {"drop": ("reservation", "guest_name", "dnd", "message_waiting", "last_applied_at", "apply_ok",
	                             "apply_message")},
}

OPERATION = {
	"Agent Action Log", "Agent Decision", "Allowance Request", "Banquet Function Task", "Cancelled Invoice",
	"Cash Transfer", "Cashier Session", "Cashier Transaction", "Channel ARI Outbox", "Channel ARI State",
	"City Ledger Entry", "Company Payment Request", "Contract Adjustment", "Copilot Conversation", "Credit Note",
	"Daily KPI Snapshot", "ERPNext Sync Log", "ETA Document", "Exchange Rate", "Exchange Transaction",
	"External POS Charge", "Folio", "Folio Ledger Entry", "Folio Reprint", "Group Booking", "Guest",
	"Guest Outreach", "Guest Review", "HK Area Sheet", "HK Area Task", "HK Assignment Plan", "HK Daily Assignment",
	"HK Section Sheet", "Hosting Enquiry", "Hotel Daily", "Hotel Daily Numbering", "Housekeeping Task",
	"Ingredient Ledger Entry", "Itinerary", "Kamra Notification", "Kamra Notification Read",
	"Laundry Order", "Lost And Found Item", "Loyalty Point Entry", "Night Audit Log", "Night Audit Run",
	"OTA Message", "Outbound Webhook Delivery", "POS Order", "POS Refund", "POS Table Reservation",
	"Petty Cash Voucher", "Phone Call", "Phone Emergency Call", "Price Exception", "Print Job", "Proforma Folio",
	"Recreation Booking", "Recreation Customer", "Recreation Membership", "Recreation Visit", "Reservation",
	"Room Asset Count", "Room Block", "Room Discrepancy", "Room Enquiry", "Room Night Status", "Security Deposit",
	"Service Ticket", "Shift Handover", "Stay Message", "Tax Withheld", "Team", "Team Member", "Ticket Event",
	"Turnaway", "Vendor Bill", "Venue Booking", "Wake-up Call", "WhatsApp Message", "ZATCA Invoice",
}

LOGS = {"Agent Action Log", "Kamra Notification", "Kamra Notification Read"}

# What a timer writes with nobody at the desk. It does not show that the hotel
# operated, so it does not stop a start from being cancelled.
BY_ITSELF = {
	"Channel ARI Outbox", "Channel ARI State", "Daily KPI Snapshot", "ERPNext Sync Log", "Exchange Rate",
	"HK Area Sheet", "HK Area Task", "HK Daily Assignment", "HK Section Sheet", "Hotel Daily Numbering",
	"Housekeeping Task", "Outbound Webhook Delivery", "Print Job",
}

AGAIN = {
	"Cashier PIN", "Kamra App", "Kamra Connect Settings", "Kamra Push Subscription", "Kamra Service Account",
	"MCP OAuth Client", "MCP OAuth Grant", "Official Site",
}

# Frappe's own tables that hold a hotel's setup. The rest of Frappe's tables
# are its machinery or its logs: the official site has its own.
CORE = {
	"Custom Field": {},
	"Property Setter": {},
	"Role": {},
	"Role Profile": {},
	"Module Profile": {},
	"Custom DocPerm": {},
	"User": {"not": {"name": ("Administrator", "Guest")}, "drop": (
		"api_key", "last_login", "last_active", "last_ip", "last_reset_password_key_generated_on",
		"reset_password_key", "last_password_reset_date", "last_known_versions", "login_before", "login_after",
		"onboarding_status", "kamra_temp_password_state", "kamra_temp_password_until", "kamra_temp_password_fails")},
	"User Permission": {},
	"Letter Head": {},
	"Print Format": {"only": {"standard": ("No",)}},
	"Address Template": {},
	"Translation": {},
}
# child rows that are a machine's or a key
CORE_CHILD_AGAIN = {"User Social Login", "User Session Display"}

# Global defaults by the start of their key. A key of KAMRA's in none of them
# stops the move too.
DEFAULTS_SETUP = ("kamra_daily_columns", "kamra_wafy_std:", "kamra_wafy_label:", "kamra_catalog_rev:",
                  "kamra_disabled_ui_languages", "kamra_daily_qr")
DEFAULTS_AGAIN = ("kamra_install_id", "kamra_telemetry_off", "kamra_registration", "kamra_synced_permission_types",
                  "kamra_daily_trial", "kamra_demo_rebuilding", "kamra_demo_mode", "kamra_mcp_extra_redirect_uris", "kamra_app_signing_keys",
                  "kamra_trust_unsigned_apps", "kamra_app_catalog_url")

SYSTEM_SETTINGS = ("country", "language", "time_zone", "date_format", "time_format", "number_format",
                   "float_precision", "currency_precision", "rounding_method", "first_day_of_the_week",
                   "session_expiry", "enable_two_factor_auth", "minimum_password_score", "enable_password_policy",
                   "allow_consecutive_login_attempts", "allow_login_after_fail", "deny_multiple_sessions")
