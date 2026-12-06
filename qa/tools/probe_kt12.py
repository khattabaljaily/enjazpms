import json
from django.urls import reverse
from apps.core.test_utils import TenantTestCase, make_customer, make_item, make_supplier
class Probe(TenantTestCase):
    subscription_plan = 'pro'
    def test_probe(self):
        item = make_item(self.tenant, name='صنف', cost_price='10', selling_price='20'); self.set_quantity(item, self.default_stock, 50)
        c = make_customer(self.tenant, credit_limit='9999999999'); s = make_supplier(self.tenant)
        for q in ('1e9', '1e15', '99999999999', '1e30'):
            r = self.client.post(reverse('sales:invoice_create'), json.dumps({'action': 'confirm', 'header': {'customer_id': c.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'credit', 'invoice_date': '2026-12-05', 'due_date': '2026-12-05'}, 'lines': [{'item_id': item.pk, 'quantity': q, 'unit_price': '20'}]}), content_type='application/json')
            print('SALE', q, r.status_code, r.content.decode()[:160])
            r = self.client.post(reverse('sales:pos_checkout_api'), json.dumps({'stock_id': self.default_stock.pk, 'payment_method': 'cash', 'cash_amount': '0', 'lines': [{'item_id': item.pk, 'quantity': q, 'unit_price': '20'}]}), content_type='application/json')
            print('POS', q, r.status_code, r.content.decode()[:160])
            r = self.client.post(reverse('purchases:order_create'), json.dumps({'action': 'confirm', 'header': {'supplier_id': s.pk, 'stock_id': self.default_stock.pk, 'payment_method': 'credit', 'invoice_date': '2026-12-05'}, 'lines': [{'item_id': item.pk, 'quantity': q, 'unit_cost': '10'}]}), content_type='application/json')
            print('PUR', q, r.status_code, r.content.decode()[:160])
