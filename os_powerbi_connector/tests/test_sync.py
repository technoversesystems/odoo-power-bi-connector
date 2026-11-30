import json
from datetime import timedelta
from unittest.mock import patch

from odoo import fields
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestPowerbiSyncFeed(HttpCase):

    def setUp(self):
        super().setUp()
        self.env = self.env(context=dict(self.env.context, powerbi_log_same_cursor=True))
        conn = self.env['powerbi.connection'].create({'name': 'T', 'tenant_id': 't', 'client_id': 'c', 'client_secret': 's'})
        ws = self.env['powerbi.workspace'].create({'name': 'WS', 'connection_id': conn.id, 'pbi_id': 'g1'})
        self.partners = self.env['res.partner'].create([{'name': 'FEED %02d' % i, 'active': i % 2 == 0} for i in range(7)])
        self.ds = self.env['powerbi.dataset'].create({'name': 'Feed DS', 'workspace_id': ws.id, 'pbi_id': 'd1'})
        self.table = self.env['powerbi.table'].create({
            'dataset_id': self.ds.id, 'name': 'Partner List', 'model_id': self.env['ir.model']._get('res.partner').id,
            'domain': "[('name', 'like', 'FEED ')]",
            'column_ids': [(0, 0, {'field_path': 'name', 'name': 'Name'}), (0, 0, {'field_path': 'active', 'name': 'Active'}),
                           (0, 0, {'field_path': 'create_date', 'name': 'Created'})]})

    def req(self):
        return patch.object(type(self.env['powerbi.connection']), '_request', autospec=True, return_value={})

    def test_schedule(self):
        self.ds.write({'auto_sync': True, 'interval_number': 2, 'interval_type': 'hours'})
        with self.req() as req:
            self.env['powerbi.dataset']._cron_sync()
        self.assertTrue(req.called)
        self.assertGreater(self.ds.next_sync, fields.Datetime.now() + timedelta(minutes=110))
        with self.req() as req:
            self.env['powerbi.dataset']._cron_sync()          # not due again
        self.assertFalse(req.called)

    def test_realtime_queue(self):
        self.table.write({'realtime': True, 'last_sync': fields.Datetime.now(), 'last_max_id': max(self.partners.ids)})
        self.env['res.partner'].create({'name': 'FEED new'})
        self.assertEqual(self.env['powerbi.queue'].search_count([('model', '=', 'res.partner')]), 1)
        with self.req() as req:
            self.env['powerbi.queue']._cron_process()
        self.assertEqual([c.args[1] for c in req.call_args_list], ['POST'])     # append only
        self.partners[0].name = 'FEED renamed'
        self.partners[1].unlink()
        with self.req() as req:
            self.env['powerbi.queue']._cron_process()
        self.assertEqual(req.call_args_list[0].args[1], 'DELETE')               # full refresh
        self.assertFalse(self.env['powerbi.queue'].search_count([]))

    def test_odata_feed(self):
        self.ds.feed_enabled = True
        token = self.ds.sudo().feed_token
        self.assertTrue(token and self.ds.feed_url.endswith('/powerbi/odata/%s/' % token))
        self.assertEqual(self.url_open('/powerbi/odata/%s/' % ('x' * 30)).status_code, 401)
        svc = self.url_open('/powerbi/odata/%s/' % token).json()
        self.assertEqual(svc['value'][0]['url'], 'Partner_List')
        meta = self.url_open('/powerbi/odata/%s/$metadata' % token).text
        self.assertIn('<Property Name="Created" Type="Edm.DateTimeOffset"/>', meta)
        url = '/powerbi/odata/%s/Partner_List' % token
        data = self.url_open(url + "?$filter=Active eq true and Name ne 'FEED 00'&$orderby=Name desc&$count=true").json()
        self.assertEqual([r['Name'] for r in data['value']], ['FEED 06', 'FEED 04', 'FEED 02'])
        self.assertEqual(data['@odata.count'], 3)
        self.assertTrue(data['value'][0]['Created'].endswith('Z'))
        page = self.url_open(url + '?$top=3&$select=Name').json()
        self.assertEqual(len(page['value']), 3)
        self.assertEqual(set(page['value'][0]), {'Id', 'Name'})
        self.assertEqual(self.url_open(url + '?$filter=Nope eq 1').status_code, 400)
        with patch('odoo.addons.os_powerbi_connector.controllers.odata.PAGE', 4):
            first = self.url_open(url).json()
            self.assertEqual(len(first['value']), 4)
            nxt = first['@odata.nextLink'].split('Partner_List', 1)[1]
            rest = self.url_open(url + nxt).json()
            self.assertEqual(len(rest['value']), 3)
            self.assertNotIn('@odata.nextLink', rest)
