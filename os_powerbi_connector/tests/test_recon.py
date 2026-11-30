from unittest.mock import patch

from odoo.tests import SavepointCase, tagged


@tagged('post_install', '-at_install')
class TestPowerbiRecon(SavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        cls.ds = cls.env['powerbi.dataset'].create({'name': 'D', 'workspace_id': ws.id, 'pbi_id': 'd1', 'row_limit': 10})
        tbl = cls.env['powerbi.table'].create({'dataset_id': cls.ds.id, 'name': 'Partners',
                                               'model_id': cls.env['ir.model']._get('res.partner').id,
                                               'domain': "[('id', '<', 0)]"})
        cls.env['powerbi.column'].create({'table_id': tbl.id, 'field_path': 'id', 'data_type': 'Int64'})
        cls.tbl = tbl

    def run_with(self, pbi_rows):
        calls = []

        def fake(conn, method, path, json=None, params=None, operation=None, scope=None, raw=False):
            calls.append((method, path))
            if path.endswith('/executeQueries'):
                return {'results': [{'tables': [{'rows': [{'[v]': pbi_rows}]}]}]}
            return {}
        with patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, side_effect=fake):
            self.ds.action_reconcile()
        return calls

    def test_match(self):
        self.run_with(0)
        self.assertEqual(self.ds.recon_ids[0].state, 'ok')
        self.assertEqual(self.ds.recon_state, 'ok')

    def test_mismatch_resyncs(self):
        calls = self.run_with(5)
        self.assertEqual(self.ds.recon_ids[0].state, 'fixed')
        self.assertIn(('DELETE', '/groups/g1/datasets/d1/tables/Partners/rows'), calls)

    def test_no_autofix_and_capacity(self):
        self.ds.write({'recon_autofix': False, 'row_limit': 1})
        self.tbl.domain = '[]'
        self.run_with(3)
        rec = self.ds.recon_ids[0]
        self.assertEqual((rec.state, rec.capacity), ('mismatch', 'warn'))
        self.assertEqual(self.ds.recon_state, 'bad')
