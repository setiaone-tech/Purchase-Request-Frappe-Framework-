# Copyright (c) 2025, setiaone-tech and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import getdate, now_datetime
from frappe import _

class PurchaseRequest(Document):
    def validate(self):
        self.calculate_totals()
        
        self.check_budget_control(action_type="Validate")

    def on_submit(self):
        
        self.check_budget_control(action_type="Submit")
        self.set_next_approval_stage()
        
        create_event_outbox(self, "PR_SUBMITTED")

    def calculate_totals(self):
        total = 0
        for item in self.items:
            item.amount = item.qty * item.rate
            total += item.amount
        self.total_amount = total

    def check_budget_control(self, action_type):
        if not self.posting_date: return
        
        posting_date = getdate(self.posting_date)
        month_name = posting_date.strftime("%B") 
        year_str = str(posting_date.year)
        
        
        budget_limit = frappe.db.get_value("Budget Allocation", {
            "company": self.company,
            "cost_center": self.cost_center,
            "month": month_name,
            "year": year_str,
            "docstatus": 1 
        }, "budget_amount") or 0

        
        consumption = frappe.db.sql("""
            SELECT SUM(total_amount) FROM `tabPurchase Request`
            WHERE company=%s AND cost_center=%s AND workflow_state='Approved'
            AND MONTH(posting_date)=%s AND YEAR(posting_date)=%s AND name != %s
        """, (self.company, self.cost_center, posting_date.month, posting_date.year, self.name))[0][0] or 0

        total_requested = consumption + self.total_amount

        if total_requested > budget_limit:
            
            mode = frappe.db.get_single_value("Procurement Settings", "budget_control_mode") or "Warn"
            
            if mode == "Block":
                frappe.throw(_("Budget Terlampaui! Maksimal budget {0}, total penggunaan saat ini {1}").format(
                    frappe.format(budget_limit, "Currency"), frappe.format(total_requested, "Currency")
                ))
            else:
                self.is_over_budget = 1
                frappe.msgprint(_("Peringatan: Total pengajuan melebihi budget bulanan ({0})").format(
                    frappe.format(budget_limit, "Currency")), indicator="orange")
        else:
            self.is_over_budget = 0

    def set_next_approval_stage(self):
        """3.1 & 3.2: Multi-Company Approval Workflow"""
        policy_name = frappe.db.get_value("Approval Policy", {
            "company": self.company,
            "amount_min": ["<=", self.total_amount],
            "amount_max": [">=", self.total_amount]
        }, "name")

        if not policy_name:
            frappe.throw(_("Tidak ditemukan Approval Policy yang cocok untuk Company {0}").format(self.company))

        policy_doc = frappe.get_doc("Approval Policy", policy_name)
        next_stage = None
        
        if not self.current_stage:
            next_stage = policy_doc.stages[0]
        else:
            current_idx = -1
            for i, stage in enumerate(policy_doc.stages):
                if stage.stage_name == self.current_stage:
                    current_idx = i
                    break
            
            if current_idx != -1 and (current_idx + 1) < len(policy_doc.stages):
                next_stage = policy_doc.stages[current_idx + 1]

        if next_stage:
            approver = self.get_approver_user(next_stage)
            self.db_set("current_stage", next_stage.stage_name)
            self.db_set("current_approver", approver)
            self.db_set("workflow_state", "In Approval")
        else:
            
            self.check_budget_control(action_type="Final Approve")
            self.db_set("current_stage", "Final")
            self.db_set("current_approver", None)
            self.db_set("workflow_state", "Approved")

        frappe.db.commit() 
        self.notify_update()

    def get_approver_user(self, stage):
        base_approver = None
        if stage.approver_source == "Static User":
            base_approver = stage.static_user
        elif stage.approver_source == "Department Manager":
            base_approver = frappe.db.get_value("Department", self.department, "manager")

        if not base_approver: return None

        
        now = now_datetime()
        delegated_user = frappe.db.get_value("Delegation", {
            "delegator": base_approver,
            "start_datetime": ["<=", now],
            "end_datetime": [">=", now]
        }, "delegatee")

        return delegated_user if delegated_user else base_approver

    @frappe.whitelist()
    def approve_request(self):
        
        if self.owner == frappe.session.user:
            frappe.throw(_("Keamanan: Anda tidak diperbolehkan menyetujui dokumen yang Anda buat sendiri."))

        
        is_delegated = False
        actual_approver = self.current_approver 

        if self.current_approver != frappe.session.user:
            
            delegatee = frappe.db.get_value("Delegation", {
                "delegator": self.current_approver,
                "start_datetime": ["<=", now_datetime()],
                "end_datetime": [">=", now_datetime()]
            }, "delegatee")
            
            if delegatee == frappe.session.user:
                is_delegated = True
            else:
                frappe.throw(_("Anda bukan approver yang sah untuk dokumen ini."))
        
        
        self.set_next_approval_stage()
        
        
        note = f"Approved on behalf of {actual_approver}" if is_delegated else ""
        self.add_comment("Info", text=f"Approved by {frappe.session.user}. {note}")
        
        event = "PR_APPROVED" if self.workflow_state == "Approved" else "PR_SUBMITTED"
        create_event_outbox(self, event)

    @frappe.whitelist()
    def reject_request(self, reason):
        if self.current_approver != frappe.session.user:
            
            delegatee = frappe.db.get_value("Delegation", {
                "delegator": self.current_approver,
                "start_datetime": ["<=", now_datetime()],
                "end_datetime": [">=", now_datetime()]
            }, "delegatee")
            if delegatee != frappe.session.user:
                frappe.throw(_("Anda bukan approver yang sah."))
            
        self.db_set("workflow_state", "Rejected")
        self.db_set("current_approver", None)
        self.add_comment("Info", text=f"Ditolak oleh {frappe.session.user}. Alasan: {reason}")
        
        create_event_outbox(self, "PR_REJECTED")



def get_permission_query_conditions(user=None):
    if not user: user = frappe.session.user
    if user == "Administrator": return ""

    user_roles = frappe.get_roles(user)
    
    
    if "Purchase Manager" in user_roles:
        dept = frappe.db.get_value("User", user, "department")
        if dept:
            
            return f"`tabPurchase Request`.department = '{dept}'"
    
    
    return f"(`tabPurchase Request`.owner = '{user}' OR `tabPurchase Request`.current_approver = '{user}')"

def create_event_outbox(doc, event_type):
    frappe.get_doc({
        "doctype": "Event Outbox",
        "aggregate_type": "Purchase Request",
        "aggregate_id": doc.name,
        "event_type": event_type,
        "payload": frappe.as_json(doc.as_dict()),
        "status": "Pending",
        "created_at": now_datetime()
    }).insert(ignore_permissions=True)