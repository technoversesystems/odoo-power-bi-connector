import base64
import json
from unittest.mock import patch

from odoo.tests import SavepointCase, tagged


class Raw:
    content = b'%PDF-1.4 test'


@tagged('post_install', '-at_install')
class TestPowerbiPro(SavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        cls.ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        cls.partner_model = cls.env['ir.model']._get('res.partner')

    def req(self, fn):
        return patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, side_effect=fn)

    def test_semantic_models_refresh(self):
        def fake(conn, method, path, json=None, params=None, operation=None, scope=None, raw=False):
            if path == '/groups/g1/datasets':
                return {'value': [{'id': 'sm1', 'name': 'Finance', 'isRefreshable': True}]}
            if method == 'GET' and path.endswith('/refreshes'):
                return {'value': [{'startTime': '2026-10-15T08:00:00Z', 'status': 'Completed', 'refreshType': 'ViaApi'}]}
            return {}
        with self.req(fake) as req:
            self.ws.action_sync_semantic_models()
            sm = self.ws.semantic_model_ids
            sm.write({'auto_refresh': True, 'refresh_hours': 6})
            self.env['powerbi.semantic.model']._cron_refresh()
            sm.action_history()
        self.assertIn(('POST', '/groups/g1/datasets/sm1/refreshes'), [(c.args[1], c.args[2]) for c in req.call_args_list])
        self.assertEqual(sm.last_status, 'Completed')
        self.assertTrue(sm.next_refresh)

    def test_clone_rebind_and_email(self):
        report = self.env['powerbi.report'].create({'name': 'Sales', 'workspace_id': self.ws.id, 'pbi_id': 'r1'})
        ws2 = self.env['powerbi.workspace'].create({'name': 'Branch', 'connection_id': self.ws.connection_id.id, 'pbi_id': 'g2'})
        def fake(conn, method, path, json=None, params=None, operation=None, scope=None, raw=False):
            if path.endswith('/Clone'):
                return {'id': 'r2', 'embedUrl': 'https://x/r2'}
            if path.endswith('/ExportTo'):
                return {'id': 'e1'}
            if path.endswith('/exports/e1'):
                return {'status': 'Succeeded'}
            if path.endswith('/file'):
                return Raw()
            return {}
        with self.req(fake) as req:
            clone = report.action_clone('Sales Branch', ws2, 'ds-branch')
            clone.action_rebind('ds-other')
            sub = self.env['powerbi.subscription'].create({'report_id': report.id, 'user_ids': [(6, 0, self.env.user.ids)]})
            self.env.user.email = self.env.user.email or 'admin@example.com'
            self.env['powerbi.subscription']._cron_send()
        self.assertEqual((clone.pbi_id, clone.workspace_id, clone.pbi_dataset_id), ('r2', ws2, 'ds-other'))
        clone_body = next(c.kwargs['json'] for c in req.call_args_list if c.args[2].endswith('/Clone'))
        self.assertEqual(clone_body, {'name': 'Sales Branch', 'targetWorkspaceId': 'g2', 'targetModelId': 'ds-branch'})
        mail = self.env['mail.mail'].search([('subject', '=', 'Power BI: Sales')], limit=1)
        raw = mail.attachment_ids.raw
        self.assertEqual(bytes(getattr(raw, 'content', raw) or b''), b'%PDF-1.4 test')  # Odoo 20 gives a binary value object
        self.assertTrue(sub.last_sent)

    def test_snapshot_mask_currency_and_config(self):
        ds = self.env['powerbi.dataset'].create({'name': 'Snap', 'workspace_id': self.ws.id, 'pbi_id': 'd1'})
        partner = self.env['res.partner'].create({'name': 'Snap Partner', 'email': 'secret@example.com', 'phone': '0300-1234567'})
        table = self.env['powerbi.table'].create({
            'dataset_id': ds.id, 'name': 'Partners', 'model_id': self.partner_model.id, 'snapshot': True,
            'domain': "[('id', '=', %d)]" % partner.id,
            'column_ids': [(0, 0, {'field_path': 'email', 'name': 'Email', 'mask': 'hash'}),
                           (0, 0, {'field_path': 'phone', 'name': 'Phone', 'mask': 'partial'}),
                           (0, 0, {'field_path': 'name', 'name': 'Name'})]})
        self.assertIn('Snapshot Date', [c['name'] for c in table._pbi_schema()['columns']])
        pushed = []
        def fake(conn, method, path, json=None, **kw):
            if method == 'POST':
                pushed.extend(json['rows'])
            return {}
        with self.req(fake) as req:
            table._sync()
            table._sync()                     # snapshot: rows appended again, never cleared
        self.assertNotIn('DELETE', [c.args[1] for c in req.call_args_list])
        self.assertEqual(len(pushed), 2)
        row = pushed[0]
        self.assertEqual(len(row['Email']), 16)
        self.assertNotIn('secret', row['Email'])
        self.assertEqual(row['Phone'], '********4567')
        self.assertTrue(row['Snapshot Date'])

        # currency conversion: same currency gives the same value
        cur = self.env.company.currency_id
        col = self.env['powerbi.column'].create({'table_id': table.id, 'field_path': 'partner_latitude', 'currency_id': cur.id})
        partner.partner_latitude = 25.5
        self.assertEqual(col._value(partner), 25.5)

        # configuration export -> import
        data = ds._export_config()
        self.assertEqual(data['tables'][0]['columns'][0]['mask'], 'hash')
        wiz = self.env['powerbi.import.wizard'].create({'workspace_id': self.ws.id,
                                                        'file': base64.b64encode(json.dumps(data).encode()).decode()})
        new_ds = self.env['powerbi.dataset'].browse(wiz.action_import()['res_id'])
        self.assertEqual(new_ds.table_ids.column_ids.mapped('name'), table.column_ids.mapped('name'))
        self.assertTrue(new_ds.table_ids.snapshot)
