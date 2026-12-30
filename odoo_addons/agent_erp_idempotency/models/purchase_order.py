from odoo import api, fields, models
from odoo.exceptions import ValidationError


class PurchaseOrder(models.Model):
    _inherit = "purchase.order"

    x_agent_erp_operation_key = fields.Char(
        string="AgentERP Operation Key",
        copy=False,
        index=True,
    )
    x_agent_erp_action_hash = fields.Char(
        string="AgentERP Action Hash",
        copy=False,
        index=True,
    )

    _sql_constraints = [
        (
            "agent_erp_operation_key_unique",
            "unique(x_agent_erp_operation_key)",
            "An AgentERP operation key may create only one purchase order.",
        )
    ]

    @api.model_create_multi
    def create(self, vals_list):
        remaining = []
        existing_ids = []
        for vals in vals_list:
            operation_key = vals.get("x_agent_erp_operation_key")
            if not operation_key:
                remaining.append(vals)
                continue
            existing = self.search(
                [("x_agent_erp_operation_key", "=", operation_key)],
                limit=2,
            )
            if existing:
                if len(existing) != 1:
                    raise ValidationError("An AgentERP operation key is associated with multiple purchase orders.")
                action_hash = vals.get("x_agent_erp_action_hash")
                if action_hash and existing.x_agent_erp_action_hash and action_hash != existing.x_agent_erp_action_hash:
                    raise ValidationError("The AgentERP operation key is associated with different approved arguments.")
                existing_ids.append(existing.id)
            else:
                remaining.append(vals)

        created = super().create(remaining) if remaining else self.browse()
        created_ids = existing_ids + created.ids
        return self.browse(created_ids)
