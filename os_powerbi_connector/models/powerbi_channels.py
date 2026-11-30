"""More templates (star schema, CRM, manufacturing, projects) and KPI alerts to Teams / Slack / any webhook."""
import logging

import requests

from odoo import _, fields, models

from .powerbi_template import TEMPLATES

_logger = logging.getLogger(__name__)

TEMPLATES.update({
    'sales_star': {
        'label': 'Sales (star schema)', 'module': 'sale',
        'tables': [
            ('Fact Sales', 'sale.order.line', "[('order_id.state', '=', 'sale'), ('display_type', '=', False)]", [
                ('order_id.name', 'Order', ''), ('order_id.date_order', 'Order Date', 'date'),
                ('order_id.partner_id', 'Customer Key', ''), ('product_id', 'Product Key', ''),
                ('order_id.user_id', 'Salesperson Key', ''), ('product_uom_qty', 'Quantity', ''),
                ('price_unit', 'Unit Price', ''), ('price_subtotal', 'Revenue', ''), ('discount', 'Discount %', '')],
             [('Total Revenue', "SUM('Fact Sales'[Revenue])", '#,0.00'), ('Units', "SUM('Fact Sales'[Quantity])", '#,0.##'),
              ('Orders', "DISTINCTCOUNT('Fact Sales'[Order])", '#,0'),
              ('Average Price', "DIVIDE([Total Revenue], [Units])", '#,0.00')]),
            ('Dim Customer', 'res.partner', "[('customer_rank', '>', 0)]", [
                ('name', 'Customer', ''), ('country_id', 'Country', 'name'), ('city', 'City', ''),
                ('company_type', 'Type', ''), ('industry_id', 'Industry', 'name')], []),
            ('Dim Product', 'product.product', "[('sale_ok', '=', True)]", [
                ('display_name', 'Product', ''), ('categ_id', 'Category', 'name'), ('default_code', 'Reference', ''),
                ('list_price', 'List Price', ''), ('type', 'Type', '')], []),
            ('Dim Salesperson', 'res.users', "[('share', '=', False)]", [('name', 'Salesperson', '')], []),
        ],
        'relationships': [('Fact Sales', 'Customer Key', 'Dim Customer'), ('Fact Sales', 'Product Key', 'Dim Product'),
                          ('Fact Sales', 'Salesperson Key', 'Dim Salesperson')],
    },
    'inventory_star': {
        'label': 'Inventory (star schema)', 'module': 'stock',
        'tables': [
            ('Fact Stock Moves', 'stock.move', "[('state', '=', 'done')]", [
                ('reference', 'Reference', ''), ('date', 'Date', 'date'), ('product_id', 'Product Key', ''),
                ('location_id', 'From Key', ''), ('location_dest_id', 'To Key', ''), ('quantity', 'Quantity', '')],
             [('Units Moved', "SUM('Fact Stock Moves'[Quantity])", '#,0.##'), ('Moves', "COUNTROWS('Fact Stock Moves')", '#,0')]),
            ('Dim Product', 'product.product', "[('type', '!=', 'service')]", [
                ('display_name', 'Product', ''), ('categ_id', 'Category', 'name'), ('default_code', 'Reference', ''),
                ('standard_price', 'Cost', ''), ('qty_available', 'On Hand', '')], []),
            ('Dim Location', 'stock.location', "[('usage', 'in', ('internal', 'customer', 'supplier'))]", [
                ('complete_name', 'Location', ''), ('usage', 'Type', '')], []),
        ],
        'relationships': [('Fact Stock Moves', 'Product Key', 'Dim Product'), ('Fact Stock Moves', 'From Key', 'Dim Location'),
                          ('Fact Stock Moves', 'To Key', 'Dim Location')],
    },
    'hr_star': {
        'label': 'HR (star schema)', 'module': 'hr_attendance',
        'tables': [
            ('Fact Attendance', 'hr.attendance', '[]', [
                ('employee_id', 'Employee Key', ''), ('check_in', 'Date', 'date'), ('check_in', 'Check In', ''),
                ('check_out', 'Check Out', ''), ('worked_hours', 'Hours Worked', '')],
             [('Total Hours', "SUM('Fact Attendance'[Hours Worked])", '#,0.##'),
              ('Attendances', "COUNTROWS('Fact Attendance')", '#,0')]),
            ('Dim Employee', 'hr.employee', '[]', [
                ('name', 'Employee', ''), ('department_id', 'Department', 'name'), ('job_id', 'Job', 'name'),
                ('parent_id', 'Manager', 'name'), ('company_id', 'Company', 'name')], []),
        ],
        'relationships': [('Fact Attendance', 'Employee Key', 'Dim Employee')],
    },
    'accounting_star': {
        'label': 'Accounting (star schema)', 'module': 'account',
        'tables': [
            ('Fact Journal Items', 'account.move.line', "[('parent_state', '=', 'posted')]", [
                ('move_id.name', 'Entry', ''), ('date', 'Date', 'date'), ('account_id', 'Account Key', ''),
                ('partner_id', 'Partner Key', ''), ('journal_id', 'Journal Key', ''), ('debit', 'Debit', ''),
                ('credit', 'Credit', ''), ('balance', 'Balance', '')],
             [('Total Debit', "SUM('Fact Journal Items'[Debit])", '#,0.00'), ('Total Credit', "SUM('Fact Journal Items'[Credit])", '#,0.00'),
              ('Net Balance', "SUM('Fact Journal Items'[Balance])", '#,0.00')]),
            ('Dim Account', 'account.account', '[]', [
                ('code_store', 'Code', ''), ('name', 'Account', ''), ('account_type', 'Type', '')], []),
            ('Dim Partner', 'res.partner', '[]', [
                ('name', 'Partner', ''), ('country_id', 'Country', 'name'), ('city', 'City', '')], []),
            ('Dim Journal', 'account.journal', '[]', [('name', 'Journal', ''), ('type', 'Type', '')], []),
        ],
        'relationships': [('Fact Journal Items', 'Account Key', 'Dim Account'), ('Fact Journal Items', 'Partner Key', 'Dim Partner'),
                          ('Fact Journal Items', 'Journal Key', 'Dim Journal')],
    },
    'crm': {
        'label': 'CRM Pipeline', 'module': 'crm',
        'tables': [
            ('Opportunities', 'crm.lead', '[]', [
                ('name', 'Opportunity', ''), ('type', 'Type', ''), ('stage_id', 'Stage', 'name'), ('user_id', 'Salesperson', 'name'),
                ('team_id', 'Sales Team', 'name'), ('partner_id', 'Customer', 'name'), ('source_id', 'Source', 'name'),
                ('expected_revenue', 'Expected Revenue', ''), ('prorated_revenue', 'Weighted Revenue', ''),
                ('probability', 'Probability', ''), ('create_date', 'Created', 'date'), ('date_closed', 'Closed', 'date'),
                ('active', 'Active', ''), ('lost_reason_id', 'Lost Reason', 'name')],
             [('Pipeline', "SUM(Opportunities[Expected Revenue])", '#,0.00'),
              ('Weighted Pipeline', "SUM(Opportunities[Weighted Revenue])", '#,0.00'),
              ('Opportunity Count', "COUNTROWS(Opportunities)", '#,0')]),
        ],
        'relationships': [],
    },
    'manufacturing': {
        'label': 'Manufacturing', 'module': 'mrp',
        'tables': [
            ('Manufacturing Orders', 'mrp.production', '[]', [
                ('name', 'Order', ''), ('product_id', 'Product', 'name'), ('product_qty', 'Quantity', ''), ('state', 'Status', ''),
                ('date_start', 'Start', 'date'), ('date_finished', 'Finished', 'date'), ('user_id', 'Responsible', 'name')],
             [('Units Planned', "SUM('Manufacturing Orders'[Quantity])", '#,0.##'),
              ('Orders', "COUNTROWS('Manufacturing Orders')", '#,0')]),
        ],
        'relationships': [],
    },
    'project': {
        'label': 'Projects', 'module': 'project',
        'tables': [
            ('Tasks', 'project.task', '[]', [
                ('name', 'Task', ''), ('project_id', 'Project', 'name'), ('stage_id', 'Stage', 'name'),
                ('partner_id', 'Customer', 'name'), ('date_deadline', 'Deadline', 'date'), ('create_date', 'Created', 'date'),
                ('priority', 'Priority', ''), ('allocated_hours', 'Planned Hours', ''), ('effective_hours', 'Hours Spent', '')],
             [('Tasks Count', "COUNTROWS(Tasks)", '#,0'), ('Hours Spent Total', "SUM(Tasks[Hours Spent])", '#,0.##')]),
        ],
        'relationships': [],
    },
})


class PowerbiTemplateWizard(models.TransientModel):
    _inherit = 'powerbi.template.wizard'

    template = fields.Selection(selection_add=[('sales_star', 'Sales (star schema)'), ('crm', 'CRM Pipeline'),
                                               ('manufacturing', 'Manufacturing'), ('project', 'Projects'),
                                               ('inventory_star', 'Inventory (star schema)'), ('hr_star', 'HR (star schema)'),
                                               ('accounting_star', 'Accounting (star schema)')],
                                  ondelete={k: 'set default' for k in ('sales_star', 'crm', 'manufacturing', 'project',
                                                                       'inventory_star', 'hr_star', 'accounting_star')})


class PowerbiAlert(models.Model):
    _inherit = 'powerbi.alert'

    webhook_url = fields.Char(string='Webhook URL', help='Teams, Slack, Discord, Zapier/Make/n8n (e.g. to WhatsApp) incoming webhook.')
    webhook_format = fields.Selection([('text', 'Teams / Slack / Discord text'), ('json', 'Generic JSON (Zapier, Make, n8n)')],
                                      default='text')
    user_ids = fields.Many2many(required=False)
    wa_phone_id = fields.Char(string='WhatsApp phone number ID', help='WhatsApp Business Cloud API (Meta).')
    wa_token = fields.Char(string='WhatsApp access token', groups='base.group_system')
    wa_to = fields.Char(string='WhatsApp numbers', help='International format without +, comma separated. '
                        'Free text reaches people who messaged your business number in the last 24 hours.')

    def _whatsapp_send(self, text):
        self.ensure_one()
        if not (self.wa_phone_id and self.wa_to and self.sudo().wa_token):
            return
        for number in [n.strip() for n in self.wa_to.split(',') if n.strip()]:
            try:
                res = requests.post('https://graph.facebook.com/v20.0/%s/messages' % self.wa_phone_id, timeout=15,
                                    headers={'Authorization': 'Bearer %s' % self.sudo().wa_token},
                                    json={'messaging_product': 'whatsapp', 'to': number, 'type': 'text', 'text': {'body': text}})
                if res.status_code >= 400:
                    raise ValueError('HTTP %s %s' % (res.status_code, res.text[:120]))
            except Exception as e:  # noqa: BLE001 — one bad number must not stop the others
                self.message_post(body=_('WhatsApp delivery to %(n)s failed: %(e)s') % {'n': number, 'e': e})

    def _webhook_send(self, text, value):
        self.ensure_one()
        self._whatsapp_send(text)
        if not self.webhook_url:
            return
        body = {'text': text, 'content': text} if self.webhook_format == 'text' else {
            'alert': self.name, 'message': text, 'value': value, 'threshold': self.threshold, 'operator': self.operator}
        try:
            res = requests.post(self.webhook_url, json=body, timeout=15)
            if res.status_code >= 400:
                raise ValueError('HTTP %s' % res.status_code)
        except Exception as e:  # noqa: BLE001 — a dead webhook must not break the alert run
            _logger.warning('Power BI alert webhook failed: %s', e)
            self.message_post(body=_('Webhook delivery failed: %s') % e)

    def action_check(self):
        before = {a.id: a.last_alert for a in self}
        res = super().action_check()
        for alert in self:
            if alert.last_alert and alert.last_alert != before[alert.id]:
                alert._webhook_send('KPI alert "%s": value %s %s %s' % (
                    alert.name, round(alert.last_value, 2), dict(alert._fields['operator'].selection)[alert.operator],
                    alert.threshold), alert.last_value)
        return res
