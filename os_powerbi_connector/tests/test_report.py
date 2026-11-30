from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPowerbiReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        cls.ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        cls.viewer = new_test_user(cls.env, 'pbi_viewer', groups='base.group_user,os_powerbi_connector.group_powerbi_user')
        cls.other = new_test_user(cls.env, 'pbi_other', groups='base.group_user,os_powerbi_connector.group_powerbi_user')

    def req(self, fn):
        return patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, side_effect=fn)

    def test_sync_reports(self):
        def fake(conn, method, path, **kw):
            if path.endswith('/reports'):
                return {'value': [{'id': 'r1', 'name': 'Sales', 'embedUrl': 'https://app.powerbi.com/r1', 'datasetId': 'd1'}]}
            return {'value': [{'id': 'b1', 'displayName': 'KPIs', 'embedUrl': 'https://app.powerbi.com/b1'}]}
        with self.req(fake):
            self.ws.action_sync_reports()
        self.assertEqual(sorted(self.ws.report_ids.mapped('kind')), ['dashboard', 'report'])
        self.assertEqual(self.ws.report_ids.filtered(lambda r: r.kind == 'report').pbi_dataset_id, 'd1')

    def test_embed_rls_filter_access_menu(self):
        partner = self.env['res.partner'].create({'name': 'Embed Customer', 'ref': 'C-77'})
        report = self.env['powerbi.report'].create({
            'name': 'Customer 360', 'workspace_id': self.ws.id, 'pbi_id': 'r1', 'embed_url': 'https://app.powerbi.com/r1',
            'pbi_dataset_id': 'd1', 'rls_role': 'Customer', 'rls_identity': 'email',
            'model_id': self.env['ir.model']._get('res.partner').id, 'filter_field': 'ref',
            'filter_table': 'Customers', 'filter_column': 'Code',
            'restrict_access': True, 'user_ids': [(6, 0, self.viewer.ids)]})
        bodies = []
        def fake(conn, method, path, json=None, **kw):
            bodies.append((path, json))
            return {'token': 'emb-tok', 'expiration': '2030-01-01T00:00:00Z'}
        with self.req(fake):
            cfg = report.with_user(self.viewer).get_embed_config('res.partner', partner.id)
        path, body = bodies[0]
        self.assertEqual(path, '/groups/g1/reports/r1/GenerateToken')
        self.assertEqual(body['identities'][0]['roles'], ['Customer'])
        self.assertEqual(body['identities'][0]['username'], self.viewer.email or self.viewer.login)
        self.assertEqual(cfg['filters'][0]['values'], ['C-77'])
        self.assertEqual((cfg['accessToken'], cfg['type']), ('emb-tok', 'report'))
        self.assertEqual(report.view_count, 1)

        # not allowed: hidden by the record rule and refused when called directly
        self.assertFalse(self.env['powerbi.report'].with_user(self.other).search([('id', '=', report.id)]))
        with self.assertRaises(AccessError), self.req(fake):
            report.with_user(self.other).get_embed_config()

        # action menu binding on partner forms, and a menu
        self.assertEqual(report.binding_action_id.binding_model_id.model, 'res.partner')
        report.action_create_menu()
        self.assertEqual(report.menu_id.action.url, '/powerbi/embed/%d' % report.id)
        report.action_remove_menu()
        self.assertFalse(report.menu_id.exists())
        report.model_id = False
        self.assertFalse(report.binding_action_id.exists())
