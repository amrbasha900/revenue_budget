// Shared by the standard report and the Desk dialog.
frappe.provide("revenue_budget");

revenue_budget.material_requirements = (() => {
  const title = __("Revenue Budget Material Requirements");
  const previewMethod = "revenue_budget.revenue_budget.report.revenue_budget_material_requirements.revenue_budget_material_requirements.preview";

  function fields(initial = {}) {
    const link = (fieldname, label, options, required = false) => ({
      fieldname, label: __(label), fieldtype: "Link", options, reqd: required,
      default: initial[fieldname] || (required ? frappe.defaults.get_user_default(options) : undefined)
    });
    const select = (fieldname, label, options) => ({
      fieldname, label: __(label), fieldtype: "Select", options: options.join("\n"), default: options[0]
    });
    return [
      link("company", "Company", "Company", true),
      link("fiscal_year", "Fiscal Year", "Fiscal Year", true),
      {fieldtype: "Column Break"},
      select("view", "Group By", ["BOM Tree", "Raw Material", "Finished Item", "Customer Category",
        "Finished Item Group", "Raw Material Group"]),
      select("display", "Display", ["Quantity and Value", "Quantity", "Value"]),
      {fieldtype: "Column Break"},
      select("rate_source", "Material Cost Source", ["BOM", "Stock Valuation", "Price List"]),
      {fieldname: "show_stock", label: __("Show Current Stock Quantity"), fieldtype: "Check"},
      {fieldname: "show_monthly_share", label: __("Show Monthly Cost Share"), fieldtype: "Check",
        description: __("Share of all material costs for the company and month, before item and category filters.")},
      {fieldtype: "Section Break", label: __("Item and Customer Filters"), collapsible: 1},
      link("finished_item", "Finished Item", "Item"),
      link("finished_item_group", "Finished Item Group", "Item Group"),
      {fieldtype: "Column Break"},
      link("raw_material", "Raw Material", "Item"),
      link("raw_material_group", "Raw Material Group", "Item Group"),
      {fieldtype: "Column Break"},
      link("customer_category", "Customer Category", "Revenue Budget Customer Category")
    ];
  }

  function formatCell(value, row, column, data) {
    if (value == null || value === "") return "";
    if (["Currency", "Float", "Int", "Percent"].includes(column.fieldtype)) {
      value = frappe.format(value, column, {only_value: true, always_show_decimals: true}, data);
    }
    const text = frappe.utils.escape_html(String(value));
    return column.fieldname === "label" && data?.indent === 0 ? "<strong>" + text + "</strong>" : text;
  }

  function settings() {
    return {
      filters: fields().filter(field => field.fieldname),
      tree: true, name_field: "row_id", parent_field: "parent_id", initial_depth: 1,
      formatter: formatCell
    };
  }

  async function open(initial = {}) {
    if (!window.DataTable) await frappe.require("report.bundle.js");
    let table;
    let generation = 0;
    const filterFields = fields(initial);
    const dialog = new frappe.ui.Dialog({
      title, size: "extra-large", primary_action_label: __("Run Report"),
      fields: [...filterFields, {fieldtype: "Section Break"}, {fieldtype: "HTML", fieldname: "output"}],
      primary_action(values) {
        reset();
        const current = generation;
        const filters = {};
        for (const {fieldname} of filterFields) {
          if (fieldname && values[fieldname] != null) filters[fieldname] = values[fieldname];
        }
        status.text(__("Loading report…"));
        frappe.call({
          type: "GET", method: previewMethod, args: {filters}, btn: dialog.get_primary_btn(),
          callback(response) {
            if (current !== generation) return;
            const {columns, result, message} = response.message;
            // The standard report also uses this message, which may contain line breaks and escaped names.
            const warning = message ? new DOMParser().parseFromString(
              message.replace(/<br\s*\/?\s*>/gi, "\n"), "text/html").body.textContent : "";
            status.text([warning, !result.length && __("No matching material requirements")].filter(Boolean).join("\n"));
            if (!result.length) return;
            const visible = columns.filter(column => !column.hidden).map(column => ({
              ...column, id: column.fieldname, name: frappe.utils.escape_html(column.label),
              editable: false, sortable: false, dropdown: false, format: formatCell
            }));
            table = new window.DataTable(grid[0], {
              columns: visible, data: result, treeView: true, cellHeight: 33, layout: "fixed",
              direction: frappe.utils.is_rtl() ? "rtl" : "ltr",
              language: frappe.boot.lang, translations: frappe.utils.datatable.get_translations()
            });
            table.rowmanager.setTreeDepth(1);
          },
          error() {
            if (current === generation) status.text(__("Unable to load material requirements"));
          }
        });
      },
      on_hide: reset
    });
    const output = dialog.get_field("output").$wrapper;
    $('<p class="text-muted">').text(__("Quantities use stock UOM. Assembly costs sum their raw materials. Stock valuation uses current warehouse balances, then the latest positive Stock Ledger valuation in accessible company warehouses when the current rate is unavailable.")).appendTo(output);
    const status = $('<div role="status" class="text-muted mb-2">').css("white-space", "pre-line").appendTo(output);
    const grid = $('<div class="report-wrapper">').appendTo(output);

    function reset() {
      generation++;
      table?.destroy();
      table = null;
      status.empty();
    }

    // Keep the displayed result tied to the filters used for the last run.
    dialog.$wrapper.on("change", "input, select", reset);
    dialog.$wrapper.one("hidden.bs.modal", () => dialog.$wrapper.remove());
    dialog.show();
  }

  return {settings, open};
})();
