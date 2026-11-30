"""Features beyond the usual connectors: semantic model refresh, report clone/rebind, emailed report exports,
snapshots, data masking, currency conversion and configuration export/import."""
import base64
import hashlib
import json
import time

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError


# ---------------------------------------------------------------------- semantic models (import datasets) refresh
class PowerbiSemanticModel(models.Model):
    _name = 'powerbi.semantic.model'
    _description = 'Power BI Semantic Model'
    _order = 'name'

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    workspace_id = fields.Many2one('powerbi.workspace', required=True, ondelete='cascade')
    connection_id = fields.Many2one(related='workspace_id.connection_id', store=True)
    pbi_id = fields.Char(string='Power BI ID', readonly=True)
    is_refreshable = fields.Boolean(readonly=True)
    auto_refresh = fields.Boolean(string='Refresh from Odoo')
    refresh_hours = fields.Integer(default=24, string='Every (hours)')
    next_refresh = fields.Datetime()
    last_status = fields.Char(readonly=True)
    last_refresh = fields.Datetime(readonly=True)
    history = fields.Text(readonly=True, help='Last refreshes reported by Power BI.')

    def _path(self):
        return '/groups/%s/datasets/%s/refreshes' % (self.workspace_id.pbi_id, self.pbi_id)

    def action_refresh(self):
        for rec in self:
            rec.connection_id._request('POST', rec._path(), json={'notifyOption': 'NoNotification'},
                                       operation='Refresh %s' % rec.name)
            rec.write({'last_status': 'Requested', 'last_refresh': fields.Datetime.now()})
        return True

    def action_history(self):
        for rec in self:
            items = rec.connection_id._request('GET', rec._path(), params={'$top': 10},
                                               operation='Refresh history %s' % rec.name).get('value', [])
            rec.history = '\n'.join('%s  %s  %s' % (i.get('startTime', ''), i.get('status', ''), i.get('refreshType', ''))
                                    for i in items)
            if items:
                rec.last_status = items[0].get('status')
        return True

    @api.model
    def _cron_refresh(self):
        now = fields.Datetime.now()
        for rec in self.search([('auto_refresh', '=', True), '|', ('next_refresh', '=', False), ('next_refresh', '<=', now)]):
            rec.next_refresh = now + relativedelta(hours=max(rec.refresh_hours, 1))
            try:
                with self.env.cr.savepoint():
                    rec.action_refresh()
            except Exception as e:  # noqa: BLE001
                rec.connection_id._log('Scheduled refresh %s' % rec.name, False, message=str(e))


class PowerbiWorkspace(models.Model):
    _inherit = 'powerbi.workspace'

    semantic_model_ids = fields.One2many('powerbi.semantic.model', 'workspace_id', string='Semantic Models')

    def action_sync_semantic_models(self):
        SM = self.env['powerbi.semantic.model']
        for ws in self.filtered('pbi_id'):
            found = SM
            for d in ws.connection_id._request('GET', '/groups/%s/datasets' % ws.pbi_id,
                                               operation='Sync semantic models %s' % ws.name).get('value', []):
                vals = {'name': d['name'], 'workspace_id': ws.id, 'pbi_id': d['id'], 'is_refreshable': d.get('isRefreshable', False)}
                rec = SM.with_context(active_test=False).search([('workspace_id', '=', ws.id), ('pbi_id', '=', d['id'])], limit=1)
                rec.write(dict(vals, active=True)) if rec else None
                found |= rec or SM.create(vals)
            (ws.semantic_model_ids - found).write({'active': False})
        return True


# ---------------------------------------------------------------------- report clone / rebind and emailed exports
class PowerbiReport(models.Model):
    _inherit = 'powerbi.report'

    subscription_ids = fields.One2many('powerbi.subscription', 'report_id', string='Email Subscriptions')

    def action_clone(self, name, workspace, dataset_pbi_id=None):
        """Copy this report to a workspace (and optionally point it at another dataset)."""
        self.ensure_one()
        body = {'name': name, 'targetWorkspaceId': workspace.pbi_id}
        if dataset_pbi_id:
            body['targetModelId'] = dataset_pbi_id
        data = self.connection_id._request('POST', '/groups/%s/reports/%s/Clone' % (self.workspace_id.pbi_id, self.pbi_id),
                                           json=body, operation='Clone report %s' % self.name)
        return self.create({'name': name, 'workspace_id': workspace.id, 'pbi_id': data['id'],
                            'embed_url': data.get('embedUrl'), 'pbi_dataset_id': data.get('datasetId') or dataset_pbi_id})

    def action_rebind(self, dataset_pbi_id):
        for rec in self:
            rec.connection_id._request('POST', '/groups/%s/reports/%s/Rebind' % (rec.workspace_id.pbi_id, rec.pbi_id),
                                       json={'datasetId': dataset_pbi_id}, operation='Rebind report %s' % rec.name)
            rec.pbi_dataset_id = dataset_pbi_id
        return True

    def _export_file(self, file_format='PDF'):
        """Export the report with the Power BI ExportTo API (needs Premium / Fabric / Embedded capacity)."""
        self.ensure_one()
        conn, base = self.connection_id, '/groups/%s/reports/%s' % (self.workspace_id.pbi_id, self.pbi_id)
        export = conn._request('POST', base + '/ExportTo', json={'format': file_format}, operation='Export %s' % self.name)
        for _i in range(60):
            state = conn._request('GET', '%s/exports/%s' % (base, export['id']), operation='Export status %s' % self.name)
            if state.get('status') == 'Succeeded':
                resp = conn._request('GET', '%s/exports/%s/file' % (base, export['id']), operation='Download %s' % self.name, raw=True)
                return resp.content
            if state.get('status') == 'Failed':
                raise UserError(_('Power BI could not export "%s".') % self.name)
            time.sleep(min(int(state.get('retryAfter') or 5), 30))
        raise UserError(_('The export of "%s" took too long.') % self.name)


class PowerbiCloneWizard(models.TransientModel):
    _name = 'powerbi.clone.wizard'
    _description = 'Clone a Power BI report'

    report_id = fields.Many2one('powerbi.report', required=True)
    name = fields.Char(required=True)
    workspace_id = fields.Many2one('powerbi.workspace', required=True)
    dataset_id = fields.Many2one('powerbi.dataset', string='Point to dataset', domain="[('pbi_id', '!=', False)]")

    def action_clone(self):
        new = self.report_id.action_clone(self.name, self.workspace_id, self.dataset_id.pbi_id or None)
        return {'type': 'ir.actions.act_window', 'res_model': 'powerbi.report', 'res_id': new.id, 'view_mode': 'form'}


class PowerbiSubscription(models.Model):
    _name = 'powerbi.subscription'
    _description = 'Power BI Report Email Subscription'

    report_id = fields.Many2one('powerbi.report', required=True, ondelete='cascade')
    active = fields.Boolean(default=True)
    file_format = fields.Selection([('PDF', 'PDF'), ('PNG', 'PNG image'), ('PPTX', 'PowerPoint')], default='PDF', required=True)
    interval = fields.Selection([('daily', 'Every day'), ('weekly', 'Every week'), ('monthly', 'Every month')],
                                default='daily', required=True)
    user_ids = fields.Many2many('res.users', string='Recipients', required=True)
    next_send = fields.Datetime(default=fields.Datetime.now)
    last_sent = fields.Datetime(readonly=True)

    def action_send(self):
        for sub in self:
            content = sub.report_id._export_file(sub.file_format)
            ext = sub.file_format.lower()
            attachment = self.env['ir.attachment'].create({
                'name': '%s.%s' % (sub.report_id.name, ext), 'raw': content,
                'res_model': 'powerbi.subscription', 'res_id': sub.id})
            self.env['mail.mail'].sudo().create({
                'subject': _('Power BI: %s') % sub.report_id.name,
                'body_html': _('<p>Attached is the latest <b>%s</b> report from Power BI.</p>') % sub.report_id.name,
                'email_to': ','.join(sub.user_ids.filtered('email').mapped('email')),
                'attachment_ids': [(4, attachment.id)]})
            sub.last_sent = fields.Datetime.now()
        return True

    @api.model
    def _cron_send(self):
        now = fields.Datetime.now()
        step = {'daily': relativedelta(days=1), 'weekly': relativedelta(weeks=1), 'monthly': relativedelta(months=1)}
        for sub in self.search([('next_send', '<=', now)]):
            sub.next_send = now + step[sub.interval]
            try:
                with self.env.cr.savepoint():
                    sub.action_send()
            except Exception as e:  # noqa: BLE001
                sub.report_id.connection_id._log('Email %s' % sub.report_id.name, False, message=str(e))


# ---------------------------------------------------------------------- snapshots, masking, currency
class PowerbiTable(models.Model):
    _inherit = 'powerbi.table'

    snapshot = fields.Boolean(help='Keep history: every sync appends all rows with a "Snapshot Date" column '
                                   'instead of replacing them (stock levels, receivables...).')

    def _pbi_schema(self):
        schema = super()._pbi_schema()
        if self.snapshot and self.kind == 'model':
            schema['columns'].append({'name': 'Snapshot Date', 'dataType': 'DateTime'})
        return schema

    def _rows(self, records):
        rows = super()._rows(records)
        if self.snapshot:
            stamp = fields.Datetime.to_string(fields.Datetime.now()).replace(' ', 'T')
            for row in rows:
                row['Snapshot Date'] = stamp
        return rows

    def _sync(self):
        if self.snapshot and self.kind == 'model':
            return super(PowerbiTable, self.with_context(powerbi_snapshot=True, powerbi_force_mode='append'))._sync()
        return super()._sync()

    def _records(self, extra_domain=None):
        if self.env.context.get('powerbi_snapshot'):
            extra_domain = [d for d in (extra_domain or []) if not (isinstance(d, tuple) and d[0] == 'id')]
        return super()._records(extra_domain)


class PowerbiColumn(models.Model):
    _inherit = 'powerbi.column'

    mask = fields.Selection([('hash', 'Hash (same value = same code)'), ('partial', 'Keep last 4 characters'),
                             ('hide', 'Empty')], help='Protect personal data before it leaves Odoo.')
    currency_id = fields.Many2one('res.currency', string='Convert to',
                                  help='Convert this amount from the record currency to this currency at the record date.')

    @api.depends('field_path', 'many2one_as', 'table_id.model_id', 'mask')
    def _compute_data_type(self):
        super()._compute_data_type()
        for col in self.filtered('mask'):
            col.data_type = 'String'

    def _value(self, record):
        value = super()._value(record)
        if self.currency_id and isinstance(value, (int, float)) and not isinstance(value, bool):
            src = record['currency_id'] if 'currency_id' in record._fields else record.env.company.currency_id
            company = record['company_id'] if 'company_id' in record._fields and record['company_id'] else record.env.company
            day = next((record[f] for f in ('date', 'invoice_date', 'date_order', 'create_date')
                        if f in record._fields and record[f]), fields.Date.today())
            value = src._convert(value, self.currency_id, company, fields.Date.to_date(day)) if src else value
        if self.mask and value not in (None, ''):
            text = str(value)
            value = {'hash': hashlib.sha256(text.encode()).hexdigest()[:16],
                     'partial': '*' * max(len(text) - 4, 0) + text[-4:], 'hide': None}[self.mask]
        return value


# ---------------------------------------------------------------------- configuration export / import
class PowerbiDataset(models.Model):
    _inherit = 'powerbi.dataset'

    def _export_config(self):
        self.ensure_one()
        tables = []
        for t in self.table_ids:
            columns = []
            for c in t.column_ids:
                columns.append({'field_path': c.field_path, 'name': c.name, 'many2one_as': c.many2one_as,
                                'date_only': c.date_only, 'mask': c.mask or False})
            measures = []
            for m in t.measure_ids:
                measures.append({'name': m.name, 'expression': m.expression, 'format_string': m.format_string or False})
            tables.append({'name': t.name, 'kind': t.kind, 'model': t.model_name, 'domain': t.domain,
                           'sync_mode': t.sync_mode, 'realtime': t.realtime, 'snapshot': t.snapshot,
                           'columns': columns, 'measures': measures})
        relationships = []
        for r in self.relationship_ids:
            relationships.append({'from': r.from_table_id.name, 'from_column': r.from_column,
                                  'to': r.to_table_id.name, 'to_column': r.to_column, 'both': r.both_directions})
        return {'name': self.name, 'target': self.target, 'tables': tables, 'relationships': relationships}

    def action_export_config(self):
        self.ensure_one()
        att = self.env['ir.attachment'].create({
            'name': '%s.powerbi.json' % self.name, 'res_model': self._name, 'res_id': self.id, 'mimetype': 'application/json',
            'datas': base64.b64encode(json.dumps(self._export_config(), indent=2).encode()).decode()})
        return {'type': 'ir.actions.act_url', 'url': '/web/content/%s?download=true' % att.id, 'target': 'self'}

    @api.model
    def _import_config(self, data, workspace):
        ds = self.create({'name': data['name'], 'workspace_id': workspace.id, 'target': data.get('target', 'push')})
        tables = {}
        for t in data['tables']:
            vals = {'dataset_id': ds.id, 'name': t['name'], 'kind': t.get('kind', 'model'), 'domain': t.get('domain') or '[]',
                    'sync_mode': t.get('sync_mode', 'smart'), 'realtime': t.get('realtime'), 'snapshot': t.get('snapshot'),
                    'measure_ids': [(0, 0, m) for m in t.get('measures', [])]}
            if t.get('model'):
                if t['model'] not in self.env:
                    continue
                vals['model_id'] = self.env['ir.model']._get(t['model']).id
            table = self.env['powerbi.table'].create(vals)
            table.column_ids = [(0, 0, c) for c in t.get('columns', []) if table.kind == 'calendar' or
                                self.env['powerbi.column'].new({'table_id': table.id, 'field_path': c['field_path']})._field()]
            tables[t['name']] = table
        self.env['powerbi.relationship'].create([{
            'dataset_id': ds.id, 'from_table_id': tables[r['from']].id, 'from_column': r['from_column'],
            'to_table_id': tables[r['to']].id, 'to_column': r['to_column'], 'both_directions': r.get('both')}
            for r in data.get('relationships', []) if r['from'] in tables and r['to'] in tables])
        return ds


class PowerbiImportWizard(models.TransientModel):
    _name = 'powerbi.import.wizard'
    _description = 'Import a Power BI dataset configuration'

    file = fields.Binary(required=True)
    workspace_id = fields.Many2one('powerbi.workspace', required=True)

    def action_import(self):
        try:
            data = json.loads(self.file.content)
        except ValueError as e:
            raise UserError(_('This is not a Power BI configuration file.')) from e
        ds = self.env['powerbi.dataset']._import_config(data, self.workspace_id)
        return {'type': 'ir.actions.act_window', 'res_model': 'powerbi.dataset', 'res_id': ds.id, 'view_mode': 'form'}
