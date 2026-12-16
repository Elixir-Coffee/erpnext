"""PR-Foundry fork patch (framework#450): a line's net-rate Item Tax band is a fixed point.

The band (Item Tax rows with minimum/maximum net rate) is chosen from the line's net. With
a tax included in the print rate that net depends on the template the line carries, so a
price across a band edge used to flip band, and invoice total, on every save; and a fresh
invoice was banded on a net of 0, so it carried no template until its first re-save.

Fixtures are created in _Test Company; ERPNextTestSuite rolls every test back, and
``frappe.db.commit`` is suppressed so nothing outlives the rollback.
"""

from unittest.mock import patch

import frappe

from erpnext.accounts.doctype.purchase_invoice.test_purchase_invoice import make_purchase_invoice
from erpnext.accounts.doctype.sales_invoice.test_sales_invoice import create_sales_invoice
from erpnext.selling.doctype.sales_order.test_sales_order import make_sales_order
from erpnext.stock.doctype.item.test_item import make_item
from erpnext.tests.utils import ERPNextTestSuite

COMPANY = "_Test Company"
VAT_ACCOUNT = "_Test Account VAT - _TC"
SERVICE_ACCOUNT = "_Test Account Service Tax - _TC"
COST_CENTER = "_Test Cost Center - _TC"
SAVES = 3


class TestItemTaxBandFixedPoint(ERPNextTestSuite):
	def setUp(self):
		frappe.set_user("Administrator")
		commit_patcher = patch("frappe.db.commit")
		commit_patcher.start()
		self.addCleanup(commit_patcher.stop)
		self.zero = self.make_template(0)
		self.full = self.make_template(15)
		# 0 % up to a net of 25, 15 % above it
		self.item_code = make_item(
			properties={
				"taxes": [
					{"item_tax_template": self.zero, "minimum_net_rate": 1, "maximum_net_rate": 25},
					{"item_tax_template": self.full, "minimum_net_rate": 25.01, "maximum_net_rate": 1000},
				]
			}
		).name

	def make_template(self, rate):
		doc = frappe.new_doc("Item Tax Template")
		doc.title = f"_Test Band {rate} {frappe.generate_hash(length=6)}"
		doc.company = COMPANY
		doc.append("taxes", {"tax_type": VAT_ACCOUNT, "tax_rate": rate})
		return doc.insert().name

	def make_invoice(self, rate, included, service_charge=False, template=None, factory=create_sales_invoice):
		si = factory(item_code=self.item_code, qty=1, rate=rate, do_not_save=True)
		si.disable_rounded_total = 1
		si.items[0].item_tax_template = template
		si.append(
			"taxes",
			{
				"charge_type": "On Net Total",
				"account_head": VAT_ACCOUNT,
				"cost_center": COST_CENTER,
				"description": "VAT",
				"rate": 15,
				"included_in_print_rate": int(included),
				# read by Purchase Taxes and Charges only
				"category": "Total",
				"add_deduct_tax": "Add",
			},
		)
		if service_charge:
			si.append(
				"taxes",
				{
					"charge_type": "On Net Total",
					"account_head": SERVICE_ACCOUNT,
					"cost_center": COST_CENTER,
					"description": "Service charge",
					"rate": 10,
				},
			)
		return si

	def history(self, si):
		"""(template, grand total) at insert and after each of SAVES saves."""
		si.insert()
		steps = [(si.items[0].item_tax_template, si.grand_total)]
		for _ in range(SAVES):
			si.save()
			steps.append((si.items[0].item_tax_template, si.grand_total))
		return steps

	def test_included_tax_across_band_edge_is_stable(self):
		# Arrange: 28.75 is 25.00 net under the 15 % template (0 % band) and 28.75 net
		# under the 0 % template (15 % band): no template is consistent with its own net.
		si = self.make_invoice(28.75, included=True)

		# Act
		steps = self.history(si)

		# Assert: the band is taken at the net under the document's own tax rows (25.00)
		self.assertEqual(steps, [(self.zero, 28.75)] * (SAVES + 1))

	def test_included_tax_result_does_not_depend_on_starting_template(self):
		results = set()
		for start in (None, self.zero, self.full):
			si = self.make_invoice(28.75, included=True, template=start)
			steps = self.history(si)
			self.assertEqual(len(set(steps)), 1, f"start {start}: {steps}")
			results.add(steps[0])

		self.assertEqual(results, {(self.zero, 28.75)})

	def test_included_and_exclusive_rows_are_stable(self):
		si = self.make_invoice(28.75, included=True, service_charge=True)

		steps = self.history(si)

		# 0 % VAT: net 28.75, service charge 2.88
		self.assertEqual(steps, [(self.zero, 31.63)] * (SAVES + 1))

	def test_included_tax_with_consistent_band_is_banded_at_insert(self):
		# 34.50 is 30.00 net under 15 %, inside the 15 % band
		si = self.make_invoice(34.50, included=True)

		steps = self.history(si)

		self.assertEqual(steps, [(self.full, 34.50)] * (SAVES + 1))
		self.assertEqual(si.items[0].net_rate, 30)

	def test_exclusive_tax_is_banded_at_insert_and_unchanged(self):
		# exclusive: the band is taken at the rate, as upstream does
		si = self.make_invoice(28.75, included=False)

		steps = self.history(si)

		self.assertEqual(steps, [(self.full, 33.06)] * (SAVES + 1))

	def test_exclusive_tax_below_edge_is_banded_at_insert(self):
		si = self.make_invoice(20, included=False)

		steps = self.history(si)

		self.assertEqual(steps, [(self.zero, 20)] * (SAVES + 1))

	def test_sales_order_and_purchase_invoice_are_stable(self):
		# the same controller runs for every taxed document
		for factory in (make_sales_order, make_purchase_invoice):
			with self.subTest(doctype=factory.__name__):
				doc = self.make_invoice(28.75, included=True, factory=factory)

				steps = self.history(doc)

				self.assertEqual(steps, [(self.zero, 28.75)] * (SAVES + 1))
