from unittest.mock import MagicMock, patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

REQ = 'odoo.addons.os_powerbi_connector.models.powerbi_ai.requests.post'


@tagged('post_install', '-at_install')
class TestPowerbiAi(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        cls.ds = cls.env['powerbi.dataset'].create({'name': 'D', 'workspace_id': ws.id, 'pbi_id': 'd1'})
        tbl = cls.env['powerbi.table'].create({'dataset_id': cls.ds.id, 'name': 'Sales',
                                               'model_id': cls.env['ir.model']._get('res.partner').id})
        cls.env['powerbi.column'].create({'table_id': tbl.id, 'field_path': 'name', 'data_type': 'String'})
        cls.conn = conn

    def ask(self):
        return self.env['powerbi.ask'].create({'dataset_id': self.ds.id, 'question': 'Top customers?'})

    def test_needs_key(self):
        ask = self.ask()
        ask.action_ask()
        self.assertEqual(ask.state, 'error')
        self.assertIn('API key', ask.error)

    def test_answer(self):
        self.conn.sudo().ai_key = 'k'
        llm = MagicMock(status_code=200)
        llm.json.return_value = {'choices': [{'message': {'content': 'x {"dax": "EVALUATE TOPN(5, Sales)", "explanation": "Top 5"} y'}}]}
        ask = self.ask()

        def fake(conn, method, path, json=None, params=None, operation=None, scope=None, raw=False):
            return {'results': [{'tables': [{'rows': [{'Sales[name]': '<b>A</b>'}]}]}]}
        with patch(REQ, return_value=llm) as post, \
                patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, side_effect=fake):
            ask.action_ask()
        self.assertEqual((ask.state, ask.explanation), ('done', 'Top 5'))
        self.assertIn("Table 'Sales'", post.call_args.kwargs['json']['messages'][0]['content'])
        self.assertIn('&lt;b&gt;A', ask.result_html)

    def test_chart(self):
        from odoo.addons.os_powerbi_connector.models.powerbi_ai import PowerbiAsk
        html = PowerbiAsk._table_html([{'[Customer]': 'A', '[Total]': 10.5}, {'[Customer]': 'B', '[Total]': 4}])
        self.assertIn('<svg', html)
        self.assertNotIn('<svg', PowerbiAsk._table_html([{'[Customer]': 'A', '[Total]': 10.5}]))

    def test_rejects_non_query(self):
        ask = self.ask()
        ask.dax = 'DROP everything'
        ask.action_run_query()
        self.assertEqual(ask.state, 'error')
