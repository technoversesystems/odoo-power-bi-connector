from unittest.mock import patch

from odoo.tests import SavepointCase, tagged


@tagged('post_install', '-at_install')
class TestPowerbiTemplate(SavepointCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env = cls.env(context=dict(cls.env.context, powerbi_log_same_cursor=True))
        conn = cls.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        cls.ws = cls.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})

    def req(self):
        return patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, return_value={'id': 'd9'})

    def test_hr_or_missing_template_and_calendar(self):
        # 'hr' may not be installed on the test DB: then a clear error, else a dataset
        wiz = self.env['powerbi.template.wizard'].create({'workspace_id': self.ws.id, 'template': 'hr', 'publish': False})
        if 'hr.employee' not in self.env:
            with self.assertRaises(Exception):
                wiz.action_create()
            return
        action = wiz.action_create()
        ds = self.env['powerbi.dataset'].browse(action['res_id'])
        self.assertIn('Calendar', ds.table_ids.mapped('name'))

    def test_calendar_table(self):
        ds = self.env['powerbi.dataset'].create({'name': 'Cal', 'workspace_id': self.ws.id, 'pbi_id': 'd1'})
        cal = self.env['powerbi.table'].create({'dataset_id': ds.id, 'name': 'Calendar', 'kind': 'calendar',
                                                'date_from': '2026-01-01', 'date_to': '2026-12-31'})
        self.assertEqual([c['name'] for c in cal._pbi_schema()['columns']][:3], ['Date', 'Year', 'Quarter'])
        with self.req() as req:
            cal._sync()
        rows = [r for c in req.call_args_list if c.args[1] == 'POST' for r in c.kwargs['json']['rows']]
        self.assertEqual(len(rows), 365)
        self.assertEqual(rows[0]['Date'], '2026-01-01T00:00:00')
        self.assertEqual(rows[-1]['Quarter'], 'Q4')

    def test_date_only_and_custom_template_flow(self):
        partner_model = self.env['ir.model']._get('res.partner')
        ds = self.env['powerbi.dataset'].create({'name': 'P', 'workspace_id': self.ws.id})
        t = self.env['powerbi.table'].create({'dataset_id': ds.id, 'name': 'Partners', 'model_id': partner_model.id,
                                              'domain': "[('id', '=', %d)]" % self.env.user.partner_id.id,
                                              'column_ids': [(0, 0, {'field_path': 'create_date', 'name': 'D', 'date_only': True})]})
        row = t._rows(self.env.user.partner_id)[0]
        self.assertTrue(row['D'].endswith('T00:00:00'))

    def test_kpi_alert(self):
        alert = self.env['powerbi.alert'].create({
            'name': 'New partners today', 'model_id': self.env['ir.model']._get('res.partner').id,
            'domain': "[('name', 'like', 'KPI ')]", 'period': 'today', 'operator': '>', 'threshold': 1,
            'user_ids': [(6, 0, self.env.user.ids)]})
        self.env['res.partner'].create([{'name': 'KPI a'}, {'name': 'KPI b'}])
        alert.action_check()
        self.assertEqual(alert.last_value, 2)
        self.assertTrue(alert.last_alert)
        msgs = alert.message_ids.filtered(lambda m: 'KPI alert' in (m.body or ''))
        self.assertEqual(len(msgs), 1)
        alert.action_check()                       # same period: not notified twice
        self.assertEqual(len(alert.message_ids.filtered(lambda m: 'KPI alert' in (m.body or ''))), 1)
        alert.aggregate, alert.field_name = 'sum', 'color'
        alert.action_check()
        self.assertEqual(alert.last_value, 0)
