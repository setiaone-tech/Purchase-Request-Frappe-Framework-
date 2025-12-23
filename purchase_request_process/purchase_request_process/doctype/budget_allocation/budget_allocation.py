# Copyright (c) 2025, setiaone-tech and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe import _

class BudgetAllocation(Document):
    def validate(self):
        
        duplicate = frappe.db.exists("Budget Allocation", {
            "company": self.company,
            "year": self.year, 
            "cost_center": self.cost_center,
            "month": self.month,
            "name": ["!=", self.name]
        })
        
        if duplicate:
            frappe.throw(_("Budget Allocation sudah ada untuk kombinasi ini!"))
