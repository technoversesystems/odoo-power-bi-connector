"""Microsoft Fabric: Eventhouses and KQL databases as a sync target (in place of a Power BI push dataset)."""
import csv
import io
import time

from odoo import _, api, fields, models
from odoo.exceptions import UserError

FABRIC_URL = 'https://api.fabric.microsoft.com/v1'
FABRIC_SCOPE = 'https://api.fabric.microsoft.com/.default'
KQL_TYPES = {'Int64': 'long', 'Double': 'real', 'Boolean': 'bool', 'DateTime': 'datetime', 'String': 'string'}
INGEST_BATCH = 1000


def kql_name(name):
    return "['%s']" % name.replace("'", "\\'")


class PowerbiWorkspace(models.Model):
    _inherit = 'powerbi.workspace'

    eventhouse_ids = fields.One2many('powerbi.eventhouse', 'workspace_id', string='Eventhouses')

    def _fabric(self, method, path, json=None, operation=None):
        """Fabric REST call; waits for long-running operations (202 + Location) and returns the final item."""
        self.ensure_one()
        conn = self.connection_id
        url = '%s/workspaces/%s%s' % (FABRIC_URL, self.pbi_id, path)
        resp = conn._request(method, url, json=json, operation=operation, scope=FABRIC_SCOPE, raw=True)
        if resp.status_code != 202:
            return resp.json() if resp.content else {}
        location = resp.headers.get('Location')
        for _i in range(60):
            time.sleep(float(resp.headers.get('Retry-After') or 3))
            resp = conn._request('GET', location, operation='%s (waiting)' % operation, scope=FABRIC_SCOPE, raw=True)
            state = (resp.json() if resp.content else {}).get('status')
            if state == 'Succeeded':
                return conn._request('GET', location.rstrip('/') + '/result', operation=operation, scope=FABRIC_SCOPE)
            if state == 'Failed':
                raise UserError(_('Fabric operation "%(op)s" failed: %(msg)s') % {'op': operation, 'msg': resp.text[:500]})
        raise UserError(_('Fabric operation "%s" is still running; try Sync again later.') % operation)

    def action_sync_fabric(self):
        for ws in self.filtered('pbi_id'):
            houses = ws._fabric('GET', '/eventhouses', operation='List eventhouses').get('value', [])
            dbs = ws._fabric('GET', '/kqlDatabases', operation='List KQL databases').get('value', [])
            for eh in houses:
                rec = self.env['powerbi.eventhouse'].search([('workspace_id', '=', ws.id), ('fabric_id', '=', eh['id'])], limit=1) \
                    or self.env['powerbi.eventhouse'].create({'name': eh['displayName'], 'workspace_id': ws.id, 'fabric_id': eh['id']})
                for db in dbs:
                    props = db.get('properties', {})
                    if props.get('parentEventhouseItemId') != eh['id']:
                        continue
                    vals = {'name': db['displayName'], 'eventhouse_id': rec.id, 'fabric_id': db['id'],
                            'query_uri': props.get('queryServiceUri'), 'database_name': props.get('databaseName') or db['displayName']}
                    kdb = rec.database_ids.filtered(lambda d: d.fabric_id == db['id'])
                    kdb.write(vals) if kdb else self.env['powerbi.kql.database'].create(vals)
        return True


class PowerbiEventhouse(models.Model):
    _name = 'powerbi.eventhouse'
    _description = 'Fabric Eventhouse'

    name = fields.Char(required=True)
    workspace_id = fields.Many2one('powerbi.workspace', required=True, ondelete='cascade')
    fabric_id = fields.Char(readonly=True, copy=False)
    database_ids = fields.One2many('powerbi.kql.database', 'eventhouse_id', string='KQL Databases')

    def action_create_in_fabric(self):
        for rec in self.filtered(lambda r: not r.fabric_id):
            item = rec.workspace_id._fabric('POST', '/eventhouses', json={'displayName': rec.name},
                                            operation='Create eventhouse %s' % rec.name)
            rec.fabric_id = item['id']
        return True


class PowerbiKqlDatabase(models.Model):
    _name = 'powerbi.kql.database'
    _description = 'Fabric KQL Database'

    name = fields.Char(required=True)
    eventhouse_id = fields.Many2one('powerbi.eventhouse', required=True, ondelete='cascade')
    workspace_id = fields.Many2one(related='eventhouse_id.workspace_id', store=True)
    fabric_id = fields.Char(readonly=True, copy=False)
    database_name = fields.Char(readonly=True, copy=False)
    query_uri = fields.Char(string='Query URI', readonly=True, copy=False,
                            help='Power BI: Get Data > Azure Data Explorer (Kusto) > this URI and the database name.')

    def action_create_in_fabric(self):
        for rec in self.filtered(lambda r: not r.fabric_id):
            if not rec.eventhouse_id.fabric_id:
                rec.eventhouse_id.action_create_in_fabric()
            ws = rec.workspace_id
            item = ws._fabric('POST', '/kqlDatabases', json={
                'displayName': rec.name, 'creationPayload': {
                    'databaseType': 'ReadWrite', 'parentEventhouseItemId': rec.eventhouse_id.fabric_id}},
                operation='Create KQL database %s' % rec.name)
            rec.fabric_id = item['id']
            props = ws._fabric('GET', '/kqlDatabases/%s' % item['id'], operation='Read KQL database').get('properties', {})
            rec.write({'query_uri': props.get('queryServiceUri'), 'database_name': props.get('databaseName') or rec.name})
        return True

    def _command(self, csl, operation):
        """Run a Kusto management command (create table, clear, ingest) on this database."""
        self.ensure_one()
        if not self.query_uri:
            raise UserError(_('The KQL database "%s" is not created in Fabric yet.') % self.name)
        uri = self.query_uri.rstrip('/')
        return self.workspace_id.connection_id._request(
            'POST', uri + '/v1/rest/mgmt', json={'db': self.database_name, 'csl': csl},
            operation=operation, scope=uri + '/.default')


class PowerbiDataset(models.Model):
    _inherit = 'powerbi.dataset'

    target = fields.Selection([('push', 'Power BI dataset'), ('kql', 'Fabric KQL database')], default='push', required=True)
    kql_database_id = fields.Many2one('powerbi.kql.database', string='KQL Database',
                                      domain="[('workspace_id', '=', workspace_id)]")

    @api.depends('pbi_id', 'target', 'kql_database_id.fabric_id')
    def _compute_state(self):
        for rec in self:
            rec.state = 'published' if (rec.kql_database_id.fabric_id if rec.target == 'kql' else rec.pbi_id) else 'draft'

    def _check_published(self):
        if self.target != 'kql':
            return super()._check_published()
        if not self.kql_database_id.query_uri:
            raise UserError(_('Choose a KQL database that exists in Fabric for "%s".') % self.name)

    def action_publish(self):
        kql = self.filtered(lambda d: d.target == 'kql')
        for rec in kql:
            if not rec.kql_database_id:
                raise UserError(_('Choose the KQL database of "%s".') % rec.name)
            rec.kql_database_id.action_create_in_fabric()
            rec.action_update_schema()
            rec.table_ids.write({'last_sync': False, 'last_max_id': 0})
        return super(PowerbiDataset, self - kql).action_publish()

    def action_update_schema(self):
        kql = self.filtered(lambda d: d.target == 'kql')
        for rec in kql:
            rec._check_published()
            for table in rec.table_ids:
                cols = ', '.join('%s:%s' % (kql_name(c['name']), KQL_TYPES[c['dataType']])
                                 for c in table._pbi_schema()['columns'])
                rec.kql_database_id._command('.create-merge table %s (%s)' % (kql_name(table.name), cols),
                                             'KQL schema %s.%s' % (rec.name, table.name))
        return super(PowerbiDataset, self - kql).action_update_schema()

    def action_unpublish(self):
        return super(PowerbiDataset, self.filtered(lambda d: d.target != 'kql')).action_unpublish()


class PowerbiTable(models.Model):
    _inherit = 'powerbi.table'

    def _kql_rows_csv(self, rows, columns):
        out = io.StringIO()
        writer = csv.writer(out, lineterminator='\n')
        for row in rows:
            line = []
            for col in columns:
                value = row.get(col)
                if value is None:
                    value = ''
                elif value is True:
                    value = 'true'
                elif value is False:
                    value = 'false'
                line.append(value)
            writer.writerow(line)
        return out.getvalue()

    def _kql_push(self, rows):
        db = self.dataset_id.kql_database_id
        columns = [c['name'] for c in self._pbi_schema()['columns']]
        for start in range(0, len(rows), INGEST_BATCH):
            chunk = rows[start:start + INGEST_BATCH]
            db._command('.ingest inline into table %s <|\n%s' % (kql_name(self.name), self._kql_rows_csv(chunk, columns)),
                        'Ingest %s rows to %s.%s' % (len(chunk), db.name, self.name))

    def _sync(self):
        if self.dataset_id.target != 'kql':
            return super()._sync()
        db = self.dataset_id.kql_database_id
        mode = self.env.context.get('powerbi_force_mode') or self.sync_mode
        if mode == 'smart':
            changed = self.last_sync and self._records([('id', '<=', self.last_max_id), ('write_date', '>', self.last_sync)])
            mode = 'full' if (not self.last_sync or changed) else 'append'
        if self.kind == 'calendar':
            mode, rows = 'full', self._calendar_rows()
        else:
            records = self._records() if mode == 'full' else self._records([('id', '>', self.last_max_id)])
            rows = self._rows(records)
        started = fields.Datetime.now()
        if mode == 'full':
            db._command('.clear table %s data' % kql_name(self.name), 'Clear %s.%s' % (db.name, self.name))
        self._kql_push(rows)
        ids = [r['Id'] for r in rows if 'Id' in r]
        self.write({'last_sync': started, 'last_rows': len(rows),
                    'last_max_id': max(ids or [self.last_max_id if mode == 'append' else 0])})
        return mode
