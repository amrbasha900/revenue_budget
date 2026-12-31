app_name = "revenue_budget"
app_title = "Revenue Budget"
app_publisher = "Amr Basha"
app_description = "This App For Management Accounting and Sales and custommer Collections and revenue"
app_email = "amrbasha9000@gmail.com"
app_license = "mit"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "revenue_budget",
# 		"logo": "/assets/revenue_budget/logo.png",
# 		"title": "Revenue Budget",
# 		"route": "/revenue_budget",
# 		"has_permission": "revenue_budget.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/revenue_budget/css/revenue_budget.css"
# app_include_js = "/assets/revenue_budget/js/revenue_budget.js"

# include js, css files in header of web template
# web_include_css = "/assets/revenue_budget/css/revenue_budget.css"
# web_include_js = "/assets/revenue_budget/js/revenue_budget.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "revenue_budget/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "revenue_budget/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "revenue_budget.utils.jinja_methods",
# 	"filters": "revenue_budget.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "revenue_budget.install.before_install"
# after_install = "revenue_budget.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "revenue_budget.uninstall.before_uninstall"
# after_uninstall = "revenue_budget.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "revenue_budget.utils.before_app_install"
# after_app_install = "revenue_budget.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "revenue_budget.utils.before_app_uninstall"
# after_app_uninstall = "revenue_budget.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "revenue_budget.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

doc_events = {"BOM": {"validate": "revenue_budget.mass_balance.validate"}}

permission_query_conditions = dict.fromkeys(
	("Item Cost Plan", "Revenue Budget Bulk Update", "Revenue Budget Change Request"),
	"revenue_budget.permissions.query_conditions",
)
has_permission = dict.fromkeys(permission_query_conditions, "revenue_budget.permissions.has_permission")

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"revenue_budget.tasks.all"
# 	],
# 	"daily": [
# 		"revenue_budget.tasks.daily"
# 	],
# 	"hourly": [
# 		"revenue_budget.tasks.hourly"
# 	],
# 	"weekly": [
# 		"revenue_budget.tasks.weekly"
# 	],
# 	"monthly": [
# 		"revenue_budget.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "revenue_budget.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "revenue_budget.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "revenue_budget.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["revenue_budget.utils.before_request"]
# after_request = ["revenue_budget.utils.after_request"]

# Job Events
# ----------
# before_job = ["revenue_budget.utils.before_job"]
# after_job = ["revenue_budget.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"revenue_budget.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

