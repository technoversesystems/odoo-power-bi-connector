"""Real capacities from the Power BI API: SKU, state, and the dataset size limit that follows from the SKU."""
from odoo import fields, models

# Largest dataset (MB) per SKU family; shared (Pro) workspaces are limited to 1 GB.
SKU_LIMIT_MB = {'A1': 3072, 'EM1': 3072, 'F2': 3072, 'F4': 3072, 'A2': 5120, 'EM2': 5120, 'F8': 5120, 'F16': 5120,
                'A3': 10240, 'EM3': 10240, 'F32': 10240, 'A4': 25600, 'P1': 25600, 'F64': 25600, 'A5': 51200,
                'P2': 51200, 'F128': 51200, 'A6': 102400, 'P3': 102400, 'F256': 102400}


class PowerbiCapacity(models.Model):
    _name = 'powerbi.capacity'
    _description = 'Power BI Capacity'

    name = fields.Char(required=True)
    connection_id = fields.Many2one('powerbi.connection', required=True, ondelete='cascade')
    pbi_id = fields.Char(string='Power BI ID', readonly=True, index=True)
    sku = fields.Char(readonly=True)
    state = fields.Char(readonly=True)
    region = fields.Char(readonly=True)
    size_limit_mb = fields.Integer(string='Dataset size limit (MB)', help='From the SKU; edit if your tenant differs.')
    workspace_ids = fields.One2many('powerbi.workspace', 'capacity_id')


class PowerbiWorkspace(models.Model):
    _inherit = 'powerbi.workspace'

    capacity_pbi_id = fields.Char(readonly=True, copy=False)
    capacity_id = fields.Many2one('powerbi.capacity', readonly=True, copy=False)


class PowerbiConnection(models.Model):
    _inherit = 'powerbi.connection'

    capacity_ids = fields.One2many('powerbi.capacity', 'connection_id')

    def action_sync_capacities(self):
        Capacity = self.env['powerbi.capacity']
        for conn in self:
            for item in conn._request('GET', '/capacities', operation='Sync capacities').get('value', []):
                sku = item.get('sku') or ''
                vals = {'name': item.get('displayName') or sku, 'connection_id': conn.id, 'pbi_id': item['id'], 'sku': sku,
                        'state': item.get('state'), 'region': item.get('region')}
                cap = Capacity.search([('connection_id', '=', conn.id), ('pbi_id', '=', item['id'])], limit=1)
                if cap:
                    cap.write(vals)
                else:
                    cap = Capacity.create(dict(vals, size_limit_mb=SKU_LIMIT_MB.get(sku.upper(), 1024)))
            conn.action_sync_workspaces()
            for cap in conn.capacity_ids:
                conn.workspace_ids.filtered(lambda w: w.capacity_pbi_id == cap.pbi_id).capacity_id = cap
                self.env['powerbi.dataset'].search([('workspace_id', 'in', cap.workspace_ids.ids)]).write(
                    {'size_limit_mb': cap.size_limit_mb})
        return True
