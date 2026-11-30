import logging
import time

import requests

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

LOGIN_URL = 'https://login.microsoftonline.com/%s/oauth2/v2.0/token'
SCOPE = 'https://analysis.windows.net/powerbi/api/.default'
API_URL = 'https://api.powerbi.com/v1.0/myorg'
RETRY_STATUS = (429, 500, 502, 503, 504)


class PowerbiConnection(models.Model):
    _name = 'powerbi.connection'
    _description = 'Power BI Connection'
    _inherit = ['mail.thread']

    name = fields.Char(required=True, tracking=True)
    active = fields.Boolean(default=True)
    company_id = fields.Many2one('res.company', default=lambda self: self.env.company)
    tenant_id = fields.Char(string='Tenant (Directory) ID', required=True, tracking=True)
    client_id = fields.Char(string='Application (Client) ID', required=True, tracking=True)
    client_secret = fields.Char(string='Client Secret', required=True, groups='base.group_system')
    state = fields.Selection([('draft', 'Not tested'), ('ok', 'Connected'), ('error', 'Error')],
                             default='draft', readonly=True, tracking=True)
    last_error = fields.Text(readonly=True)
    access_token = fields.Char(readonly=True, groups='base.group_system', copy=False)
    token_expiry = fields.Float(readonly=True, groups='base.group_system', copy=False)
    workspace_ids = fields.One2many('powerbi.workspace', 'connection_id', string='Workspaces')
    workspace_count = fields.Integer(compute='_compute_workspace_count')
    max_retries = fields.Integer(default=4, help='Retries when Power BI answers "too many requests" or a server error.')

    @api.depends('workspace_ids')
    def _compute_workspace_count(self):
        for rec in self:
            rec.workspace_count = len(rec.workspace_ids)

    # ------------------------------------------------------------------ auth
    _token_cache = {}  # (db, connection id, scope) -> (token, expiry) for Fabric / Kusto scopes

    def _get_token(self, scope=None):
        """Service-principal (client credentials) token, cached until 2 minutes before it expires."""
        self.ensure_one()
        rec = self.sudo()
        key = (self.env.cr.dbname, rec.id, scope)
        if scope and scope != SCOPE:
            token, expiry = self._token_cache.get(key, (None, 0))
            if token and expiry > time.time() + 120:
                return token
        elif rec.access_token and rec.token_expiry > time.time() + 120:
            return rec.access_token
        resp = requests.post(LOGIN_URL % rec.tenant_id, data={
            'grant_type': 'client_credentials', 'client_id': rec.client_id,
            'client_secret': rec.client_secret, 'scope': scope or SCOPE,
        }, timeout=30)
        data = resp.json() if resp.content else {}
        if resp.status_code != 200 or 'access_token' not in data:
            raise UserError(_('Power BI sign-in failed: %s') % (data.get('error_description') or resp.text[:300]))
        expiry = time.time() + int(data.get('expires_in', 3600))
        if scope and scope != SCOPE:
            self._token_cache[key] = (data['access_token'], expiry)
        else:
            rec.write({'access_token': data['access_token'], 'token_expiry': expiry})
        return data['access_token']

    # ------------------------------------------------------------------ API
    def _request(self, method, path, json=None, operation=None, params=None, scope=None, raw=False):
        """Call the Power BI REST API with retry/back-off; every call is written to the sync log."""
        self.ensure_one()
        url = path if path.startswith('http') else API_URL + path
        start, attempt = time.time(), 0
        while True:
            attempt += 1
            resp = requests.request(method, url, json=json, params=params, timeout=120,
                                    headers={'Authorization': 'Bearer %s' % self._get_token(scope)})
            if resp.status_code in RETRY_STATUS and attempt <= self.max_retries:
                wait = float(resp.headers.get('Retry-After') or 2 ** attempt)
                _logger.info('Power BI %s %s -> %s, retry in %ss', method, path, resp.status_code, wait)
                time.sleep(min(wait, 60))
                continue
            break
        ok = resp.status_code < 400
        self._log(operation or '%s %s' % (method, path), ok, time.time() - start, attempt, '' if ok else resp.text[:2000])
        if not ok:
            raise UserError(_('Power BI error %(code)s on %(op)s:\n%(msg)s') % {
                'code': resp.status_code, 'op': operation or path, 'msg': resp.text[:500]})
        if raw:
            return resp
        return resp.json() if resp.content else {}

    def _log(self, operation, ok, duration=0.0, attempts=1, message='', rows=0):
        """Write a sync log line. Failures use their own cursor so they survive the rollback of the failed call."""
        vals = {'connection_id': self.id, 'operation': operation, 'status': 'ok' if ok else 'error',
                'duration': duration, 'attempts': attempts, 'message': message, 'rows': rows}
        if ok or self.env.context.get('powerbi_log_same_cursor'):
            self.env['powerbi.log'].sudo().create(vals)
            return
        with self.env.registry.cursor() as cr:
            self.env(cr=cr)['powerbi.log'].sudo().create(vals)

    # ------------------------------------------------------------------ actions
    def action_test_connection(self):
        errors = []
        for rec in self:
            try:
                rec._request('GET', '/groups', params={'$top': 1}, operation='Test connection')
                rec.write({'state': 'ok', 'last_error': False})
            except (UserError, requests.RequestException) as e:
                rec.write({'state': 'error', 'last_error': str(e)})
                errors.append('%s: %s' % (rec.name, e))
        msg = '\n'.join(errors) or _('Connected to Power BI.')
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'type': 'danger' if errors else 'success', 'message': msg, 'sticky': bool(errors),
                           'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def action_sync_workspaces(self):
        Workspace = self.env['powerbi.workspace']
        for rec in self:
            data = rec._request('GET', '/groups', operation='Sync workspaces').get('value', [])
            seen = Workspace
            for ws in data:
                vals = {'name': ws['name'], 'pbi_id': ws['id'], 'connection_id': rec.id,
                        'dedicated_capacity': ws.get('isOnDedicatedCapacity', False), 'synced': True,
                        'capacity_pbi_id': ws.get('capacityId')}
                existing = Workspace.with_context(active_test=False).search(
                    [('connection_id', '=', rec.id), ('pbi_id', '=', ws['id'])], limit=1)
                if existing:
                    existing.write(dict(vals, active=True))
                    seen |= existing
                else:
                    seen |= Workspace.create(vals)
            (rec.workspace_ids.filtered('pbi_id') - seen).write({'active': False})
        return True

    def action_view_workspaces(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window', 'name': _('Workspaces'), 'res_model': 'powerbi.workspace',
                'view_mode': 'list,form', 'domain': [('connection_id', '=', self.id)],
                'context': {'default_connection_id': self.id}}
