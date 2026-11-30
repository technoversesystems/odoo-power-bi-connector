"""Versioned backups: dataset setups (JSON, restorable) and reports (PBIX, downloadable)."""
import base64
import json

from odoo import _, api, fields, models
from odoo.exceptions import UserError


class PowerbiBackup(models.Model):
    _name = 'powerbi.backup'
    _description = 'Power BI Backup'
    _order = 'id desc'

    name = fields.Char(required=True)
    kind = fields.Selection([('dataset', 'Dataset setup'), ('report', 'Report (PBIX)')], required=True)
    dataset_id = fields.Many2one('powerbi.dataset', ondelete='cascade')
    report_id = fields.Many2one('powerbi.report', ondelete='cascade')
    file = fields.Binary(attachment=True, readonly=True)
    filename = fields.Char(readonly=True)
    reason = fields.Char(readonly=True)
    user_id = fields.Many2one('res.users', default=lambda self: self.env.user, readonly=True)

    def action_download(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'target': 'self',
                'url': '/web/content/powerbi.backup/%s/file/%s?download=true' % (self.id, self.filename)}

    def action_restore(self):
        """Dataset setups come back as a new draft dataset next to the current one; nothing is overwritten."""
        self.ensure_one()
        if self.kind != 'dataset':
            raise UserError(_('PBIX backups are re-imported from Power BI (Upload a file).'))
        data = json.loads(self.file.content)
        data['name'] = '%s (restored %s)' % (data['name'], fields.Date.today())
        ds = self.env['powerbi.dataset']._import_config(data, self.dataset_id.workspace_id)
        return {'type': 'ir.actions.act_window', 'res_model': 'powerbi.dataset', 'res_id': ds.id, 'view_mode': 'form'}


class PowerbiDataset(models.Model):
    _inherit = 'powerbi.dataset'

    backup_ids = fields.One2many('powerbi.backup', 'dataset_id')
    backup_auto = fields.Boolean(string='Weekly backup', help='Also back up the setup every week and before schema updates.')
    backup_keep = fields.Integer(string='Versions to keep', default=10)

    def _backup(self, reason='Manual'):
        Backup = self.env['powerbi.backup']
        for ds in self:
            stamp = fields.Datetime.now().strftime('%Y%m%d-%H%M')
            Backup.create({'name': '%s %s' % (ds.name, stamp), 'kind': 'dataset', 'dataset_id': ds.id, 'reason': reason,
                           'filename': '%s-%s.powerbi.json' % (ds.name, stamp),
                           'file': base64.b64encode(json.dumps(ds._export_config(), indent=2).encode()).decode()})
            old = ds.backup_ids.sorted('id', reverse=True)[max(ds.backup_keep, 1):]
            old.unlink()

    def action_backup(self):
        self._backup('Manual')
        return True

    def action_update_schema(self):
        if not self.env.context.get('powerbi_skip_backup'):
            self.filtered('backup_auto')._backup('Before schema update')
        return super().action_update_schema()

    @api.model
    def _cron_backup(self):
        self.search([('backup_auto', '=', True)])._backup('Weekly')


class PowerbiReport(models.Model):
    _inherit = 'powerbi.report'

    backup_ids = fields.One2many('powerbi.backup', 'report_id')

    def action_backup(self):
        for rep in self:
            if rep.kind != 'report':
                raise UserError(_('Only reports can be exported as PBIX.'))
            path = '/groups/%s/reports/%s/Export' % (rep.workspace_id.pbi_id, rep.pbi_id)
            resp = rep.connection_id._request('GET', path, operation='Backup %s' % rep.name, raw=True)
            stamp = fields.Datetime.now().strftime('%Y%m%d-%H%M')
            self.env['powerbi.backup'].create({
                'name': '%s %s' % (rep.name, stamp), 'kind': 'report', 'report_id': rep.id, 'reason': 'Manual',
                'filename': '%s-%s.pbix' % (rep.name, stamp), 'file': base64.b64encode(resp.content).decode()})
        return True
