from odoo import _, fields, models
from odoo.exceptions import UserError


class PowerbiWorkspace(models.Model):
    _name = 'powerbi.workspace'
    _description = 'Power BI Workspace'
    _order = 'name'
    _sql_constraints = [
        ('pbi_uniq', 'unique(connection_id, pbi_id)', 'This workspace is already linked.'),
    ]

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    connection_id = fields.Many2one('powerbi.connection', required=True, ondelete='cascade')
    company_id = fields.Many2one(related='connection_id.company_id', store=True)
    pbi_id = fields.Char(string='Power BI ID', readonly=True, copy=False, index=True)
    dedicated_capacity = fields.Boolean(readonly=True, help='Premium / Fabric capacity (needed for some features).')
    synced = fields.Boolean(readonly=True, copy=False)


    def action_create_in_powerbi(self):
        for rec in self:
            if rec.pbi_id:
                raise UserError(_('Workspace "%s" already exists in Power BI.') % rec.name)
            data = rec.connection_id._request('POST', '/groups?workspaceV2=True', json={'name': rec.name},
                                              operation='Create workspace %s' % rec.name)
            rec.write({'pbi_id': data['id'], 'synced': True})
        return True
