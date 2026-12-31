"""Preserve the old company checkbox after the column becomes a Select."""

import frappe


def execute():
	# After model sync, the old check values are strings. Leave any selected mode intact.
	frappe.db.sql(
		"""UPDATE `tabRevenue Budget Company Setting`
		SET require_bom_mass_balance = CASE
			WHEN require_bom_mass_balance = '1' THEN 'Block Submission' ELSE 'Off' END
		WHERE require_bom_mass_balance IS NULL OR require_bom_mass_balance IN ('', '0', '1')"""
	)
	frappe.clear_document_cache("Revenue Budget Settings", "Revenue Budget Settings")
