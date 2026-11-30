from unittest.mock import MagicMock, patch

from odoo.tests import TransactionCase, tagged

REQ = 'odoo.addons.os_powerbi_connector.models.powerbi_channels.requests.post'


@tagged('post_install', '-at_install')
class TestPowerbiChannels(TransactionCase):

    def test_alert_webhook(self):
        alert = self.env['powerbi.alert'].create({
            'name': 'No contacts', 'model_id': self.env['ir.model']._get('res.partner').id, 'period': 'all',
            'operator': '>', 'threshold': -1, 'webhook_url': 'https://hooks.example.com/x', 'webhook_format': 'json'})
        with patch(REQ, return_value=MagicMock(status_code=200)) as post:
            alert.action_check()
            alert.action_check()  # same period: no second message
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['json']['alert'], 'No contacts')

    def test_whatsapp(self):
        alert = self.env['powerbi.alert'].create({
            'name': 'W', 'model_id': self.env['ir.model']._get('res.partner').id, 'period': 'all', 'operator': '>',
            'threshold': -1, 'wa_phone_id': '123', 'wa_to': '9230012345, 9230099999'})
        alert.sudo().wa_token = 'tok'
        with patch(REQ, return_value=MagicMock(status_code=200)) as post:
            alert.action_check()
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args.kwargs['json']['to'], '9230099999')
        self.assertIn('/123/messages', post.call_args.args[0])

    def test_webhook_failure_is_contained(self):
        alert = self.env['powerbi.alert'].create({
            'name': 'A', 'model_id': self.env['ir.model']._get('res.partner').id, 'period': 'all',
            'operator': '>', 'threshold': -1, 'webhook_url': 'https://hooks.example.com/x'})
        with patch(REQ, side_effect=OSError('down')):
            alert.action_check()
        self.assertTrue(alert.last_alert)

    def test_new_templates_build(self):
        conn = self.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = self.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        for key in ('sales_star', 'crm', 'manufacturing', 'project', 'inventory_star', 'hr_star', 'accounting_star'):
            mod = {'sales_star': 'sale', 'manufacturing': 'mrp', 'inventory_star': 'stock', 'hr_star': 'hr_attendance',
                   'accounting_star': 'account'}.get(key, key)
            if not self.env['ir.module.module'].search([('name', '=', mod),
                                                        ('state', '=', 'installed')]):
                continue
            res = self.env['powerbi.template.wizard'].create(
                {'workspace_id': ws.id, 'template': key, 'publish': False}).action_create()
            ds = self.env['powerbi.dataset'].browse(res['res_id'])
            self.assertTrue(all(t.column_ids for t in ds.table_ids if t.kind == 'model'), key)
            if key == 'sales_star':
                self.assertEqual(len(ds.relationship_ids), 4)
