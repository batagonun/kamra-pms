"""Temporary 4-digit passwords for staff, set by a manager in Staff & access.

A hotel PC often has no working email, so a new person can't get a
set-your-password link. Instead the manager types a 4-digit temporary
password. The person signs in with it once, and Kamra then asks them to
choose their own password before anything else opens.

Four digits are easy to guess, so a temporary password:

- is stored like any password (Frappe's hashed __Auth table), never as text;
- works for 24 hours (TEMP_HOURS) after the manager sets it;
- works for one sign-in only: once used, only the person's own new password
  opens the account, and signing out before choosing one means asking the
  manager for a new temporary password;
- stops working after MAX_FAILS wrong tries; the account then waits for a
  new temporary password from the manager.

State lives on the User (custom fields, ensure_user_fields):
kamra_temp_password_state is "" (none), "Pending" (set, not used yet),
"Used" (signed in with it, must choose a password) or "Locked" (too many
wrong tries); kamra_temp_password_until is the end of the 24 hours;
kamra_temp_password_fails counts wrong tries.

Hooks: before_login and on_login (the sign-in itself), auth_hooks
(require_own_password: while "Used", the API answers only what the
choose-a-password screen needs).
"""

import re
import secrets

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime, today

TEMP_HOURS = 24
MAX_FAILS = 5
PIN = re.compile(r"^\d{4}$")

STATE = "kamra_temp_password_state"
UNTIL = "kamra_temp_password_until"
FAILS = "kamra_temp_password_fails"

# what a signed-in person who still has to choose a password may call
ALLOWED_WHILE_CHANGING = {
	"kamra.api.whoami",
	"kamra.sso.options",
	"kamra.temp_password.set_own_password",
	"kamra.public_api.site_info",
	"login",
	"logout",
	"frappe.auth.get_logged_user",
	"frappe.realtime.get_user_info",
	"frappe.translate.load_all_translations",
}


def user_fields() -> list[dict]:
	"""Custom fields on User (kamra.install.ensure_user_fields)."""
	common = {"permlevel": 1, "read_only": 1, "no_copy": 1, "hidden": 1}
	return [
		{"fieldname": STATE, "label": "Temporary password", "fieldtype": "Select",
		 "options": "\nPending\nUsed\nLocked", "insert_after": "kamra_job_title", **common},
		{"fieldname": UNTIL, "label": "Temporary password valid until", "fieldtype": "Datetime",
		 "insert_after": STATE, **common},
		{"fieldname": FAILS, "label": "Wrong temporary password tries", "fieldtype": "Int",
		 "insert_after": UNTIL, **common},
	]


def check_pin(pin) -> str:
	pin = str(pin or "").strip()
	if not PIN.match(pin):
		frappe.throw(_("The temporary password is 4 digits."))
	return pin


def issue(user: str, pin: str) -> str:
	"""Give `user` the temporary password `pin` for TEMP_HOURS. Ends their
	sessions, so whoever is signed in as them now has to sign in again.
	Returns when it stops working (as text)."""
	from frappe.utils.password import update_password

	from kamra.session_guard import end_sessions

	pin = check_pin(pin)
	update_password(user, pin)
	until = add_to_date(now_datetime(), hours=TEMP_HOURS)
	frappe.db.set_value("User", user, {STATE: "Pending", UNTIL: until, FAILS: 0},
	                    update_modified=False)
	end_sessions(user)
	return str(until)


def _state(user: str) -> dict:
	return frappe.db.get_value("User", user, [STATE, UNTIL, FAILS], as_dict=True) or {}


def _scramble(user: str) -> None:
	"""No password anyone knows: the account waits for a new temporary one."""
	from frappe.utils.password import update_password

	update_password(user, secrets.token_urlsafe(24))


def _refuse(login_manager, user: str, kind: str, message: str):
	# the sign-in screen tells these apart from a plain wrong password
	frappe.local.response["kamra_temp_password"] = kind
	login_manager.fail(message, user=user)


def before_login(login_manager=None, **kwargs) -> None:
	"""Hold a temporary password to its rules before Frappe checks it."""
	from frappe.core.doctype.user.user import User

	usr, pwd = frappe.form_dict.get("usr"), frappe.form_dict.get("pwd")
	if not (isinstance(usr, str) and isinstance(pwd, str) and usr and pwd):
		return
	found = User.find_by_credentials(usr, pwd)
	if not found or found.name in frappe.STANDARD_USERS:
		return
	user = found.name
	st = _state(user)
	state = st.get(STATE) or ""
	if not state:
		return
	if state == "Used":
		# the one sign-in it allows has happened; only their own password from now
		_refuse(login_manager, user, "used",
		        _("This temporary password was already used. Ask your manager for a new one."))
	if state == "Locked":
		_refuse(login_manager, user, "locked",
		        _("Too many wrong tries. Ask your manager for a new temporary password."))
	# Pending
	if st.get(UNTIL) and get_datetime(st[UNTIL]) < now_datetime():
		_refuse(login_manager, user, "expired",
		        _("This temporary password has expired. Ask your manager for a new one."))
	if found.is_authenticated:
		return  # right: on_login marks it used once the sign-in completes
	fails = cint(st.get(FAILS)) + 1
	if fails >= MAX_FAILS:
		_scramble(user)
		frappe.db.set_value("User", user, {STATE: "Locked", FAILS: fails}, update_modified=False)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the refused sign-in rolls back; the lock must stay
		_refuse(login_manager, user, "locked",
		        _("Too many wrong tries. Ask your manager for a new temporary password."))
	frappe.db.set_value("User", user, FAILS, fails, update_modified=False)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- the refused sign-in rolls back; the count must stay
	# Frappe goes on and refuses the wrong password as usual


def on_login(login_manager=None, **kwargs) -> None:
	"""The temporary password has done its one sign-in."""
	user = getattr(login_manager, "user", None)
	if not user or user in frappe.STANDARD_USERS:
		return
	if (_state(user).get(STATE) or "") == "Pending":
		frappe.db.set_value("User", user, {STATE: "Used", FAILS: 0}, update_modified=False)


def must_choose_password(user: str | None = None) -> bool:
	user = user or frappe.session.user
	if not user or user in frappe.STANDARD_USERS:
		return False
	return (frappe.db.get_value("User", user, STATE) or "") == "Used"


def require_own_password() -> None:
	"""auth_hooks: someone signed in with a temporary password reaches only
	the choose-a-password screen's calls until they pick their own."""
	req = getattr(frappe.local, "request", None)
	if not req or not req.path.startswith("/api/"):
		return
	if not must_choose_password():
		return
	cmd = frappe.form_dict.get("cmd") or ""
	if req.path.startswith("/api/method/"):
		cmd = req.path[len("/api/method/"):].split("?")[0]
	if cmd in ALLOWED_WHILE_CHANGING:
		return
	frappe.throw(_("Choose your own password first."), frappe.PermissionError)


@frappe.whitelist(methods=["POST"])
def set_own_password(new_password: str) -> dict:
	"""After signing in with a temporary password: the person's own password,
	held to the site's password rules. The temporary one stops working."""
	from frappe.core.doctype.user.user import handle_password_test_fail, test_password_strength
	from frappe.utils.password import update_password

	user = frappe.session.user
	if not must_choose_password(user):
		frappe.throw(_("There is no temporary password to replace."), frappe.PermissionError)
	new_password = str(new_password or "")
	if PIN.match(new_password.strip()):
		frappe.throw(_("Choose a longer password than the temporary one."))
	feedback = (test_password_strength(new_password) or {}).get("feedback")
	if feedback and not feedback.get("password_policy_validation_passed", False):
		handle_password_test_fail(feedback)
	update_password(user, new_password)
	frappe.db.set_value("User", user, {STATE: "", UNTIL: None, FAILS: 0,
	                                   "last_password_reset_date": today()},
	                    update_modified=False)
	return {"ok": True}
