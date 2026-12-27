frappe.query_reports["Revenue Budget Monthly Mix"] = {
  onload(report) {
    report.page.add_inner_button(__("Revenue Budget Material Requirements"), () =>
      frappe.require("/assets/revenue_budget/js/material_requirements.js", () => {
        const filters = report.get_filter_values() || {};
        revenue_budget.material_requirements.open({
          company: filters.company, fiscal_year: filters.fiscal_year, customer_category: filters.customer_category,
          finished_item: filters.item_code, finished_item_group: filters.item_group
        });
      })
    );
    return frappe.require("/assets/revenue_budget/js/mix_dashboard.js").then(() => {
      revenue_budget.mix_dashboard.setup(report);
    });
  },
  after_datatable_render() {
    if (revenue_budget.mix_dashboard && frappe.query_report) {
      revenue_budget.mix_dashboard.refresh(frappe.query_report);
    }
  },

  filters: [{
    fieldname:"fiscal_year", label:__("Fiscal Year"), fieldtype:"Link", options:"Fiscal Year", reqd:1, on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }},{
    fieldname:"company", label:__("Company"), fieldtype:"Link", options:"Company", on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }},{
    fieldname:"customer_category", label:__("Customer Category"), fieldtype:"Link", options:"Revenue Budget Customer Category", on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }},{
    fieldname:"customer", label:__("Customer"), fieldtype:"Link", options:"Customer", on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }},{
    fieldname:"item_group", label:__("Item Group"), fieldtype:"Link", options:"Item Group", on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }},{
    fieldname:"item_code", label:__("Item"), fieldtype:"Link", options:"Item", on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }},{
    fieldname:"value_mode", label:__("Display"), fieldtype:"Select",
    options:"Percentage\nBefore Discount\nAfter Discount", default:"Percentage", on_change(report) {
      report.refresh(true);
      if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
    }},{
    fieldname:"group_by", label:__("Tree Grouping"), fieldtype:"Select", options:"\nNone\nCustomer Category\nItem Group\nCustomer Category > Item Group\nItem Group > Customer Category", default:"None", on_change(report) {
      if (!report._no_refresh) {
        report.refresh(true);
        if (revenue_budget.mix_dashboard) revenue_budget.mix_dashboard.refresh(report);
      }
    }}],
  tree: true,
  name_field: "row_id",
  parent_field: "parent_id",
  initial_depth: 2,
  formatter(value, row, column, data, default_formatter) {
    value = default_formatter(value, row, column, data);
    if (data && data.is_group) return "<strong>" + value + "</strong>";
    return value;
  }
};
