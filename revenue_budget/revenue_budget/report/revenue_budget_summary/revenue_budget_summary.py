import frappe
from frappe import _

from revenue_budget.permissions import ACTIVE, permitted_budget_query

def execute(filters=None):
    f=frappe._dict(filters or {})
    frappe.has_permission("Customer Revenue Budget", "report", throw=True)
    parent_filters=dict(ACTIVE)
    for k in ("company","customer","fiscal_year","budget_month","sales_channel"):
        if f.get(k):
            parent_filters[k]=f[k]
    conditions,params=["1=1"],{}
    if f.get("item_code"):
        conditions.append("i.item_code=%(item_code)s")
        params["item_code"]=f.item_code
    # Scope is decided on the server from the budgets the user may read, not from the filters sent.
    parents=permitted_budget_query(parent_filters,(
        "name","company","customer","fiscal_year","budget_month","revision_no","currency","sales_channel"))
    specs=[
        ("budget","Budget","Link","Customer Revenue Budget"),("company","Company","Link","Company"),
        ("customer","Customer","Link","Customer"),("sales_channel","Sales Channel","Data",None),("fiscal_year","Fiscal Year","Link","Fiscal Year"),
        ("budget_month","Month","Data",None),("revision_no","Revision","Int",None),
        ("item_code","Item","Link","Item"),("item_name","Item Name","Data",None),
        ("brand","Brand","Link","Brand"),("planned_qty","Quantity","Float",None),
        ("planned_rate","Unit Price","Currency","currency"),("planned_discount_percentage","Discount %","Percent",None),
        ("planned_net_revenue","Net Revenue","Currency","currency"),
        ("planned_net_revenue_base","Base Revenue","Currency",None),("currency","Currency","Link","Currency")]
    columns=[dict(fieldname=n,label=_(l),fieldtype=t,options=o,width=140) for n,l,t,o in specs]
    data=frappe.db.sql("""
        SELECT b.name AS budget,b.company,b.customer,b.sales_channel,b.fiscal_year,b.budget_month,b.revision_no,b.currency,
        i.item_code,i.item_name,i.brand,i.planned_qty,i.planned_rate,i.planned_discount_percentage,
        i.planned_net_revenue,i.planned_net_revenue_base
        FROM ("""+parents+""") b
        INNER JOIN `tabRevenue Budget Item` i
        ON i.parent=b.name AND i.parenttype='Customer Revenue Budget'
        WHERE """+" AND ".join(conditions)+"""
        ORDER BY b.fiscal_year,b.budget_month,b.customer,i.idx
    """,params,as_dict=True)
    return columns,data
