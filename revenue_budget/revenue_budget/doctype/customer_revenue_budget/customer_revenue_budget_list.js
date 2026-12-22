frappe.listview_settings["Customer Revenue Budget"] = {
  onload(listview) {
    if (!frappe.model.can_get_report("Customer Revenue Budget")) return;
    listview.page.add_inner_button(__("Revenue Budget Material Requirements"), () =>
      frappe.require("/assets/revenue_budget/js/material_requirements.js", () =>
        revenue_budget.material_requirements.open())
    );
  }
};
