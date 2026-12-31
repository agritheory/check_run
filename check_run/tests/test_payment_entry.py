# Copyright (c) 2025, AgriTheory and contributors
# For license information, please see license.txt

import datetime

import frappe
import pytest
from erpnext.accounts.doctype.budget.budget import BudgetError
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from erpnext.accounts.doctype.purchase_invoice.purchase_invoice import make_debit_note
from frappe.exceptions import ValidationError
from frappe.model.workflow import apply_workflow
from frappe.utils import add_days, getdate

from check_run.check_run.doctype.check_run.check_run import get_entries
from check_run.overrides.payment_entry import make_reverse_gl_entries, set_voided_date
from check_run.tests.test_check_run import cr  # noqa

year = datetime.date.today().year


def make_supplier_invoice(supplier, item_code, amount, posting_date=None, terms_template=None):
	pi = frappe.new_doc("Purchase Invoice")
	pi.company = "Chelsea Fruit Co"
	pi.supplier = supplier
	pi.set_posting_time = 1
	pi.posting_date = posting_date or getdate()
	pi.payment_terms_template = terms_template
	pi.append("items", {"item_code": item_code, "rate": amount, "qty": 1})
	pi.save()
	pi.submit()
	pi.reload()
	return pi


def make_supplier_check(pi, reference_no, posting_date=None):
	pe = get_payment_entry("Purchase Invoice", pi.name)
	pe.posting_date = pe.reference_date = posting_date or getdate()
	pe.mode_of_payment = "Check"
	pe.bank_account = "Primary Checking - Local Bank"
	pe.reference_no = reference_no
	return pe


def general_ledger_entries(pe):
	return sorted(
		frappe.get_all(
			"GL Entry",
			filters={"voucher_type": pe.doctype, "voucher_no": pe.name},
			fields=["posting_date", "account", "debit", "credit", "is_cancelled"],
			as_list=True,
		)
	)


def payment_ledger_entries(pe):
	return sorted(
		frappe.get_all(
			"Payment Ledger Entry",
			filters={"voucher_type": pe.doctype, "voucher_no": pe.name},
			fields=["posting_date", "account", "amount", "delinked"],
			as_list=True,
		)
	)


@pytest.mark.order(30)
def test_partial_payment_payment_entry_with_terms():
	pi_name = frappe.get_value(
		"Purchase Invoice",
		{"supplier": "Exceptional Grid", "grand_total": 150, "posting_date": datetime.date(year, 1, 1)},
	)
	pe0 = get_payment_entry("Purchase Invoice", pi_name)
	pe0.mode_of_payment = "Check"
	pe0.paid_amount = 30.00
	pe0.bank_account = "Primary Checking - Local Bank"
	pe0.reference_no = frappe.get_value("Bank Account", pe0.bank_account, "check_number")
	pe0.references[0].allocated_amount = 30.00
	pe0.save()
	pe0.submit()

	pi = frappe.get_doc("Purchase Invoice", pi_name)
	assert pi.payment_schedule[0].outstanding == 120.00
	assert pi.outstanding_amount == 120.00

	pe1 = get_payment_entry("Purchase Invoice", pi_name)
	pe1.mode_of_payment = "Check"
	pe1.paid_amount = 120.00
	pe1.bank_account = "Primary Checking - Local Bank"
	pe1.reference_no = frappe.get_value("Bank Account", pe1.bank_account, "check_number")
	pe1.references[0].allocated_amount = 120.00
	pe1.save()
	pe1.submit()

	pi = frappe.get_doc("Purchase Invoice", pi_name)
	assert pi.payment_schedule[0].outstanding == 0.00
	assert pi.outstanding_amount == 0.0


@pytest.mark.order(31)
def test_payment_payment_entry_of_multiple_terms():
	pi_name = frappe.get_all(
		"Purchase Invoice",
		{"supplier": "Tireless Equipment Rental, Inc"},
		pluck="name",
		order_by="posting_date ASC",
		limit=1,
	)[0]
	pe0 = get_payment_entry("Purchase Invoice", pi_name)
	pe0.mode_of_payment = "Check"
	pe0.paid_amount = 4500.00
	pe0.bank_account = "Primary Checking - Local Bank"
	pe0.reference_no = frappe.get_value("Bank Account", pe0.bank_account, "check_number")
	pe0.references[0].allocated_amount = 4500
	pe0.save()
	pe0.submit()

	pi = frappe.get_doc("Purchase Invoice", pi_name)
	assert pi.payment_schedule[0].outstanding == 0.0
	assert pi.payment_schedule[1].outstanding == 0.0
	assert pi.payment_schedule[2].outstanding == 500.01

	pe0.cancel()
	pi.reload()
	assert pi.payment_schedule[2].outstanding == 1666.67
	assert pi.payment_schedule[1].outstanding == 1666.67
	assert pi.payment_schedule[0].outstanding == 1666.67


@pytest.mark.order(32)
def test_partial_payment_payment_entry_without_terms():
	pi_name = frappe.get_all(
		"Purchase Invoice",
		{"supplier": "Sphere Cellular"},
		pluck="name",
		order_by="posting_date ASC",
		limit=1,
	)[0]
	pi = frappe.get_doc("Purchase Invoice", pi_name)
	assert pi.payment_schedule[0].outstanding == 250.00
	assert pi.outstanding_amount == 250.00

	pe0 = get_payment_entry("Purchase Invoice", pi_name)
	pe0.mode_of_payment = "Check"
	pe0.paid_amount = 100.00
	pe0.bank_account = "Primary Checking - Local Bank"
	pe0.reference_no = frappe.get_value("Bank Account", pe0.bank_account, "check_number")
	pe0.references[0].allocated_amount = 100.00
	pe0.save()
	pe0.submit()

	pi.reload()
	assert pi.payment_schedule[0].outstanding == 150.00
	assert pi.outstanding_amount == 150

	pe1 = get_payment_entry("Purchase Invoice", pi_name)
	pe1.mode_of_payment = "Check"
	pe1.paid_amount = 100.00
	pe1.bank_account = "Primary Checking - Local Bank"
	pe1.reference_no = frappe.get_value("Bank Account", pe1.bank_account, "check_number")
	pe1.references[0].allocated_amount = 100.00
	pe1.save()
	pe1.submit()

	pi = frappe.get_doc("Purchase Invoice", pi_name)
	assert pi.payment_schedule[0].outstanding == 50.00
	assert pi.outstanding_amount == 50.00

	pe2 = get_payment_entry("Purchase Invoice", pi_name)
	pe2.mode_of_payment = "Check"
	pe2.paid_amount = 100.00
	pe2.bank_account = "Primary Checking - Local Bank"
	pe2.reference_no = frappe.get_value("Bank Account", pe2.bank_account, "check_number")
	pe2.references[0].allocated_amount = 100.00

	pi = frappe.get_doc("Purchase Invoice", pi_name)
	with pytest.raises(
		frappe.exceptions.ValidationError,
		# match='Allocated Amount of 100.0 cannot be greater than outstanding amount of 50.0',
	):
		pe2.save()

	pe2.paid_amount = 50.00
	pe2.references[0].allocated_amount = 50.00
	pe2.save()
	pe2.submit()

	pi.reload()
	assert pi.payment_schedule[0].outstanding == 00.00
	assert pi.outstanding_amount == 0.00


@pytest.mark.order(33)
def test_outstanding_amount_in_check_run(cr):
	pi_name = frappe.get_value(
		"Purchase Invoice",
		{"supplier": "Mare Digitalis", "grand_total": 200, "posting_date": datetime.date(year, 1, 1)},
	)
	pi = frappe.get_doc("Purchase Invoice", pi_name)
	assert pi.outstanding_amount == 200.00
	assert pi.payment_schedule[0].outstanding == 200.00

	pe0 = get_payment_entry("Purchase Invoice", pi_name)
	pe0.mode_of_payment = "Check"
	pe0.paid_amount = 110.00
	pe0.bank_account = "Primary Checking - Local Bank"
	pe0.reference_no = frappe.get_value("Bank Account", pe0.bank_account, "check_number")
	pe0.references[0].allocated_amount = 110.00
	pe0.save()
	pe0.submit()
	pi.reload()
	assert pi.payment_schedule[0].outstanding == 90.00
	assert pi.outstanding_amount == 90.00

	cr.transactions = None
	cr.save()
	entries = get_entries(cr)
	for row in entries.get("transactions"):
		row["pay"] = False
	transactions = frappe.utils.safe_json_loads(entries.get("transactions"))

	t = list(filter(lambda x: x.get("name") == f"ACC-PINV-{year}-00004", transactions))
	assert t[0].get("amount") == 90.00

	pe0.cancel()
	pi.reload()
	assert pi.payment_schedule[0].outstanding == 200.00
	assert pi.outstanding_amount == 200.00

	cr.transactions = None
	cr.save()
	entries = get_entries(cr)
	for row in entries.get("transactions"):
		row["pay"] = False
	transactions = frappe.utils.safe_json_loads(entries.get("transactions"))

	t = list(filter(lambda x: x.get("name") == f"ACC-PINV-{year}-00004", transactions))
	assert t[0].get("amount") == 200.00


@pytest.mark.order(34)
def test_voided_payment_entry(cr):
	"""
	For illustrative purposes, the dates used for the following T-accounts assume
	- current date is Jan-02
	- original PI created on Nov-01 (prior year) with Net 30 terms, due Dec-01
	- check payment sent and Payment Entry posting date set to Dec-01 (prior year)
	- current date is Jan-02, but learned about lost check two days prior on Dec-31

	Purchase Invoice:
	| Date | Account | Party | Debit | Credit |
	| :---- | :--------| :----: | -----: | ------: |
	| Nov-01 | Accounts Payable | Cooperative Ag Finance | | $5,000 |
	| Nov-01 | Inventory Received But Not Billed |  | $5,000 |  |

	Payment Entry:
	| Date | Account | Party | Debit | Credit |
	| :---- | :--------| :----: | -----: | ------: |
	| Dec-01 | Accounts Payable | Cooperative Ag Finance | $5,000 |  |
	| Dec-01 | Primary Checking |  |  | $5,000 |

	Payment Entry Voided as of Dec-31:
	| Date | Account | Party | Debit | Credit |
	| :---- | :--------| :----: | -----: | ------: |
	| Dec-31 | Accounts Payable | Cooperative Ag Finance |  | $5,000 |
	| Dec-31 | Primary Checking |  | $5,000 |  |
	"""
	# Activate Voidable Payment Entry workflow
	vpe = frappe.get_doc("Workflow", "Voidable Payment Entry")
	vpe.is_active = 1
	vpe.save()

	invoice_date = add_days(getdate(), -60)
	payment_posting_date = add_days(getdate(), -30)
	lost_check_date = add_days(getdate(), -2)

	# Create a 2-month-old Purchase Invoice
	pi = frappe.new_doc("Purchase Invoice")
	pi.supplier = "Cooperative Ag Finance"
	pi.company = frappe.defaults.get_defaults().company
	pi.set_posting_time = 1
	pi.posting_date = invoice_date
	pi.append(
		"items",
		{
			"item_code": "Financial Services",
			"rate": 5000.00,
			"qty": 1,
		},
	)
	pi.payment_terms = "Net 30"
	pi.save()
	pi.submit()

	# Create a Payment Entry 1 month ago using Check
	company = frappe.defaults.get_defaults().company
	bank_account = "Primary Checking - Local Bank"
	gl_account = frappe.get_value("Bank Account", bank_account, "account")
	gl_account_currency = frappe.db.get_value("Account", gl_account, "account_currency")
	last_check_no = frappe.get_value("Bank Account", bank_account, "check_number")
	total_amount = pi.outstanding_amount

	pe = frappe.new_doc("Payment Entry")
	pe.payment_type = "Pay"
	pe.posting_date = payment_posting_date
	pe.mode_of_payment = "Check"
	pe.company = company
	pe.bank_account = bank_account
	pe.paid_from = gl_account
	pe.paid_to = frappe.get_value("Account", {"name": ["like", "%Accounts Payable%"]})
	pe.paid_to_account_currency = gl_account_currency
	pe.paid_from_account_currency = pe.paid_to_account_currency
	pe.party_type = "Supplier"
	pe.party = pi.supplier
	pe.reference_no = int(last_check_no) + 1
	pe.reference_date = pe.posting_date
	pe.append(
		"references",
		{
			"reference_doctype": pi.doctype,
			"reference_name": pi.name,
			"due_date": pi.get("due_date"),
			"outstanding_amount": total_amount,
			"allocated_amount": total_amount,
			"total_amount": total_amount,
			"payment_term": frappe.get_value("Payment Schedule", {"parent": pi.name}, "payment_term"),
		},
	)
	pe.received_amount = total_amount
	pe.base_received_amount = total_amount
	pe.paid_amount = total_amount
	pe.base_paid_amount = total_amount
	pe.base_grand_total = total_amount
	pe.save()
	pe.submit()

	pi.reload()
	assert pi.outstanding_amount == 0

	# Check initial GL Entries
	gl_count = len(
		frappe.get_all("GL Entry", {"voucher_type": "Payment Entry", "voucher_no": pe.name})
	)
	assert gl_count == 2

	payable_acct = frappe.get_value(
		"Account", {"account_type": "Payable", "name": ["like", "%Accounts Payable%"]}
	)
	checking_acct = frappe.get_value(
		"Account", {"account_type": "Bank", "name": ["like", "%Primary Checking%"]}
	)

	gl_1 = frappe.get_doc(
		"GL Entry", {"voucher_no": pe.name, "account": payable_acct, "party": pi.supplier}
	)
	assert gl_1.against_voucher == pi.name
	assert gl_1.debit == total_amount
	assert gl_1.credit == 0
	assert gl_1.is_cancelled == 0
	assert gl_1.posting_date == payment_posting_date

	gl_2 = frappe.get_doc(
		"GL Entry", {"voucher_no": pe.name, "account": checking_acct, "against": pi.supplier}
	)
	assert gl_2.debit == 0
	assert gl_2.credit == total_amount
	assert gl_2.is_cancelled == 0
	assert gl_2.posting_date == payment_posting_date

	# Learned check lost in mail (two days ago), apply Voidable Payment Entry workflow
	# Note: set_voided_date would normally be called from the dialog in UI

	# Raise error if void date is before Payment Entry posting date
	invalid_void_date = add_days(pe.posting_date, -5)
	with pytest.raises(ValidationError) as exc_info:
		set_voided_date(pe.doctype, pe.name, str(invalid_void_date))

	assert (
		"Void As Of Date cannot be before the Payment Entry's posting date." in exc_info.value.args[0]
	)

	# Use appropriate void date
	set_voided_date(pe.doctype, pe.name, str(lost_check_date))
	apply_workflow(pe, "Void")
	pe.reload()
	assert pe.status == "Voided"
	assert pe.voided_date == lost_check_date
	pi.reload()
	assert pi.outstanding_amount == total_amount

	# Check voided GL Entries
	gl_count = len(
		frappe.get_all("GL Entry", {"voucher_type": "Payment Entry", "voucher_no": pe.name})
	)
	assert gl_count == 4

	gl_1.reload()
	assert gl_1.is_cancelled == 1
	gl_2.reload()
	assert gl_2.is_cancelled == 1

	gl_3 = frappe.get_doc(
		"GL Entry",
		{"voucher_no": pe.name, "account": payable_acct, "party": pi.supplier, "credit": [">", 0]},
	)
	assert gl_3.against_voucher == pi.name
	assert gl_3.debit == 0
	assert gl_3.credit == total_amount
	assert gl_3.is_cancelled == 1
	assert gl_3.posting_date == lost_check_date

	gl_4 = frappe.get_doc(
		"GL Entry",
		{"voucher_no": pe.name, "account": checking_acct, "against": pi.supplier, "debit": [">", 0]},
	)
	assert gl_4.debit == total_amount
	assert gl_4.credit == 0
	assert gl_4.is_cancelled == 1
	assert gl_4.posting_date == lost_check_date

	assert payment_ledger_entries(pe) == [
		(payment_posting_date, payable_acct, -total_amount, 0),
		(lost_check_date, payable_acct, total_amount, 0),
	]


@pytest.mark.order(60)
def test_payment_status_follows_the_document():
	"""An unsaved payment has no row to update, so setting its status must not touch `modified`."""
	pi = make_supplier_invoice("HIJ Telecom, Inc", "Internet Services", 150.00)
	pe = make_supplier_check(pi, "Test-Status-60")
	pe.set_status()
	assert pe.is_new()
	assert pe.status == "Draft"
	assert not pe.modified

	pe.save()
	assert frappe.db.get_value("Payment Entry", pe.name, "status") == "Draft"
	pe.submit()
	assert frappe.db.get_value("Payment Entry", pe.name, "status") == "Submitted"
	pe.cancel()
	assert frappe.db.get_value("Payment Entry", pe.name, "status") == "Cancelled"


@pytest.mark.order(61)
def test_split_allocations_cannot_exceed_the_invoice():
	"""Two $60.00 rows each fit a $100.00 phone bill, but not together."""
	pi = make_supplier_invoice("HIJ Telecom, Inc", "Internet Services", 100.00)
	pe = make_supplier_check(pi, "Test-Split-61")
	pe.references[0].allocated_amount = 60.00
	pe.validate_allocated_amount()

	pe.append("references", frappe.copy_doc(pe.references[0]).as_dict())
	with pytest.raises(ValidationError, match="Allocated Amount of 120.0 cannot be greater"):
		pe.validate_allocated_amount()

	assert not frappe.db.exists(
		"GL Entry", {"voucher_type": "Payment Entry", "against_voucher": pi.name}
	)
	assert frappe.db.get_value("Purchase Invoice", pi.name, "outstanding_amount") == 100.00


@pytest.mark.order(62)
def test_split_refunds_cannot_exceed_the_debit_note():
	"""Two $60.00 refund rows each fit a $100.00 debit note, but not together."""
	pi = make_supplier_invoice("Cooperative Ag Finance", "Financial Services", 100.00)
	debit_note = make_debit_note(pi.name)
	debit_note.return_against = None
	debit_note.save()
	debit_note.submit()
	debit_note.reload()
	assert debit_note.outstanding_amount == -100.00

	pe = make_supplier_check(debit_note, "Test-Refund-62")
	pe.references[0].allocated_amount = -60.00
	pe.validate_allocated_amount()

	pe.append("references", frappe.copy_doc(pe.references[0]).as_dict())
	with pytest.raises(ValidationError, match="Allocated Amount of -120.0 cannot be greater"):
		pe.validate_allocated_amount()

	assert frappe.db.get_value("Purchase Invoice", debit_note.name, "outstanding_amount") == -100.00


@pytest.mark.order(63)
def test_term_allocations_cannot_exceed_the_term():
	"""
	The first half of a $100.00 bill cannot take $60.00, in one row or two. Paying both halves
	settles it.

	| Account          |   Debit  |  Credit  | Party       |
	| ---------------- | --------:| --------:| ----------- |
	| Accounts Payable |  $50.00  |          | AgriTheory  |
	| Accounts Payable |  $50.00  |          | AgriTheory  |
	| Primary Checking |          | $100.00  |             |
	"""
	pi = make_supplier_invoice(
		"AgriTheory", "ERPNext Consulting", 100.00, terms_template="Half Now Half in 30 Days"
	)
	pe = make_supplier_check(pi, "Test-Terms-63")
	assert [(row.payment_term, row.allocated_amount) for row in pe.references] == [
		("Half on Receipt", 50.00),
		("Half in 30 Days", 50.00),
	]
	pe.references[0].allocated_amount = 60.00
	with pytest.raises(ValidationError, match="for Payment Term Half on Receipt"):
		pe.validate_allocated_amount()

	pe.references[0].allocated_amount = 30.00
	pe.append("references", frappe.copy_doc(pe.references[0]).as_dict())
	with pytest.raises(ValidationError, match="for Payment Term Half on Receipt"):
		pe.validate_allocated_amount()

	pe = make_supplier_check(pi, "Test-Terms-63")
	pe.save()
	pe.submit()
	pi.reload()
	assert pi.outstanding_amount == 0.00
	assert [row.outstanding for row in pi.payment_schedule] == [0.00, 0.00]
	assert general_ledger_entries(pe) == [
		(pe.posting_date, pe.paid_from, 0.00, 100.00, 0),
		(pe.posting_date, pe.paid_to, 50.00, 0.00, 0),
		(pe.posting_date, pe.paid_to, 50.00, 0.00, 0),
	]


@pytest.mark.order(64)
def test_term_allocations_cannot_exceed_a_reduced_invoice():
	"""
	A $10.00 credit lowers the bill to $90.00 but leaves its payment schedule at $50.00 and
	$50.00. Each half still fits its term, but together they overpay the bill.
	"""
	pi = make_supplier_invoice(
		"AgriTheory", "ERPNext Consulting", 100.00, terms_template="Half Now Half in 30 Days"
	)
	debit_note = make_debit_note(pi.name)
	debit_note.items[0].rate = 10.00
	debit_note.update_outstanding_for_self = 0
	debit_note.save()
	debit_note.submit()
	pi.reload()
	assert pi.outstanding_amount == 90.00
	assert [row.outstanding for row in pi.payment_schedule] == [50.00, 50.00]

	pe = make_supplier_check(pi, "Test-Reduced-64")
	for row in pe.references:
		row.allocated_amount = 50.00
	with pytest.raises(ValidationError, match="Allocated Amount of 100.0 cannot be greater"):
		pe.validate_allocated_amount()

	pe.references[1].allocated_amount = 40.00
	pe.validate_allocated_amount()


@pytest.mark.order(65)
def test_split_allocations_ignore_float_noise():
	"""$1.10 and $2.20 add up to 3.3000000000000003 in floats, which still pays a $3.30 bill."""
	pi = make_supplier_invoice("Sphere Cellular", "Phone Services", 3.30)
	pe = make_supplier_check(pi, "Test-Rounding-65")
	pe.references[0].allocated_amount = 1.10
	pe.append("references", frappe.copy_doc(pe.references[0]).as_dict())
	pe.references[1].allocated_amount = 2.20
	assert sum(row.allocated_amount for row in pe.references) > pi.outstanding_amount
	pe.validate_allocated_amount()


@pytest.mark.order(66)
def test_void_with_immutable_ledger_uses_the_void_date():
	"""
	The check is dated 30 days ago and voided as of 10 days ago. An immutable ledger keeps the
	original entries active and offsets them on the void date.

	| Date        | Account          |   Debit   |   Credit  | Party                  |
	| ----------- | ---------------- | ---------:| ---------:| ---------------------- |
	| 30 days ago | Accounts Payable |   $500.00 |           | Cooperative Ag Finance |
	| 30 days ago | Primary Checking |           |   $500.00 |                        |
	| 10 days ago | Accounts Payable |           |   $500.00 | Cooperative Ag Finance |
	| 10 days ago | Primary Checking |   $500.00 |           |                        |
	"""
	paid_on = add_days(getdate(), -30)
	voided_on = add_days(getdate(), -10)
	pi = make_supplier_invoice(
		"Cooperative Ag Finance", "Financial Services", 500.00, add_days(getdate(), -60)
	)
	pe = make_supplier_check(pi, "Test-Void-66", paid_on)
	pe.save()
	pe.submit()

	immutable_ledger = frappe.db.get_single_value("Accounts Settings", "enable_immutable_ledger")
	frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", 1)
	try:
		set_voided_date(pe.doctype, pe.name, str(voided_on))
		apply_workflow(pe, "Void")
	finally:
		frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", immutable_ledger)

	assert frappe.db.get_value("Payment Entry", pe.name, "status") == "Voided"
	assert general_ledger_entries(pe) == [
		(paid_on, pe.paid_from, 0.00, 500.00, 0),
		(paid_on, pe.paid_to, 500.00, 0.00, 0),
		(voided_on, pe.paid_from, 500.00, 0.00, 0),
		(voided_on, pe.paid_to, 0.00, 500.00, 0),
	]
	assert payment_ledger_entries(pe) == [
		(paid_on, pe.paid_to, -500.00, 0),
		(voided_on, pe.paid_to, 500.00, 0),
	]
	assert frappe.db.get_value("Purchase Invoice", pi.name, "outstanding_amount") == 500.00


@pytest.mark.order(67)
def test_cancel_with_immutable_ledger_uses_today():
	"""
	| Date        | Account          |   Debit   |   Credit  | Party                  |
	| ----------- | ---------------- | ---------:| ---------:| ---------------------- |
	| 30 days ago | Accounts Payable |   $600.00 |           | Cooperative Ag Finance |
	| 30 days ago | Primary Checking |           |   $600.00 |                        |
	| Today       | Accounts Payable |           |   $600.00 | Cooperative Ag Finance |
	| Today       | Primary Checking |   $600.00 |           |                        |
	"""
	paid_on = add_days(getdate(), -30)
	pi = make_supplier_invoice(
		"Cooperative Ag Finance", "Financial Services", 600.00, add_days(getdate(), -60)
	)
	pe = make_supplier_check(pi, "Test-Cancel-67", paid_on)
	pe.save()
	pe.submit()

	immutable_ledger = frappe.db.get_single_value("Accounts Settings", "enable_immutable_ledger")
	frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", 1)
	try:
		pe.cancel()
	finally:
		frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", immutable_ledger)

	assert general_ledger_entries(pe) == [
		(paid_on, pe.paid_from, 0.00, 600.00, 0),
		(paid_on, pe.paid_to, 600.00, 0.00, 0),
		(getdate(), pe.paid_from, 600.00, 0.00, 0),
		(getdate(), pe.paid_to, 0.00, 600.00, 0),
	]
	assert payment_ledger_entries(pe) == [
		(paid_on, pe.paid_to, -600.00, 0),
		(getdate(), pe.paid_to, 600.00, 0),
	]


@pytest.mark.order(68)
def test_reversal_date_precedence():
	"""
	With an immutable ledger, a reversal uses the posting date it is given, unless the check also
	has a void date. Without one, reversing by voucher also marks the original entries cancelled.

	| Date          | Account          |   Debit   |   Credit  | Party                  |
	| ------------- | ---------------- | ---------:| ---------:| ---------------------- |
	| 30 days ago   | Accounts Payable |   $700.00 |           | Cooperative Ag Finance |
	| 30 days ago   | Primary Checking |           |   $700.00 |                        |
	| Reversal date | Accounts Payable |           |   $700.00 | Cooperative Ag Finance |
	| Reversal date | Primary Checking |   $700.00 |           |                        |
	"""
	paid_on = add_days(getdate(), -30)
	voided_on = add_days(getdate(), -10)
	posted_on = add_days(getdate(), -5)
	immutable_ledger = frappe.db.get_single_value("Accounts Settings", "enable_immutable_ledger")
	try:
		for immutable, posting_date, voided_date, reversed_on in (
			(1, posted_on, None, posted_on),
			(1, posted_on, voided_on, voided_on),
			(0, None, voided_on, voided_on),
		):
			frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", immutable)
			pi = make_supplier_invoice(
				"Cooperative Ag Finance", "Financial Services", 700.00, add_days(getdate(), -60)
			)
			pe = make_supplier_check(pi, "Test-Reversal-68", paid_on)
			pe.save()
			pe.submit()
			make_reverse_gl_entries(
				voucher_type=pe.doctype,
				voucher_no=pe.name,
				posting_date=posting_date,
				voided_date=voided_date,
			)

			is_cancelled = 0 if immutable else 1
			assert general_ledger_entries(pe) == [
				(paid_on, pe.paid_from, 0.00, 700.00, is_cancelled),
				(paid_on, pe.paid_to, 700.00, 0.00, is_cancelled),
				(reversed_on, pe.paid_from, 700.00, 0.00, is_cancelled),
				(reversed_on, pe.paid_to, 0.00, 700.00, is_cancelled),
			]
			assert payment_ledger_entries(pe) == [
				(paid_on, pe.paid_to, -700.00, 0),
				(reversed_on, pe.paid_to, 700.00, 0),
			]
	finally:
		frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", immutable_ledger)


@pytest.mark.order(69)
def test_void_checks_frozen_books_on_the_void_date():
	"""
	Books frozen through 20 days ago cover the check's date but not its void date, so the void
	posts, whether from the workflow or by reversing the voucher's stored entries. Books frozen
	through 5 days ago cover both, so it is refused.

	| Date        | Account          |   Debit   |   Credit  | Party                  |
	| ----------- | ---------------- | ---------:| ---------:| ---------------------- |
	| 30 days ago | Accounts Payable |   $800.00 |           | Cooperative Ag Finance |
	| 30 days ago | Primary Checking |           |   $800.00 |                        |
	| 10 days ago | Accounts Payable |           |   $800.00 | Cooperative Ag Finance |
	| 10 days ago | Primary Checking |   $800.00 |           |                        |
	"""
	paid_on = add_days(getdate(), -30)
	voided_on = add_days(getdate(), -10)
	checks = []
	for reference_no in ("Test-Open-Books-69", "Test-Stored-Entries-69", "Test-Frozen-Books-69"):
		pi = make_supplier_invoice(
			"Cooperative Ag Finance", "Financial Services", 800.00, add_days(getdate(), -60)
		)
		pe = make_supplier_check(pi, reference_no, paid_on)
		pe.save()
		pe.submit()
		set_voided_date(pe.doctype, pe.name, str(voided_on))
		checks.append(pe)
	voidable, reversible, refused = checks

	frozen_till = frappe.db.get_value("Company", "Chelsea Fruit Co", "accounts_frozen_till_date")
	try:
		frappe.db.set_value(
			"Company", "Chelsea Fruit Co", "accounts_frozen_till_date", add_days(getdate(), -20)
		)
		apply_workflow(voidable, "Void")
		make_reverse_gl_entries(
			voucher_type=reversible.doctype, voucher_no=reversible.name, voided_date=voided_on
		)

		frappe.db.set_value(
			"Company", "Chelsea Fruit Co", "accounts_frozen_till_date", add_days(getdate(), -5)
		)
		frappe.db.savepoint("before_refused_void")
		with pytest.raises(ValidationError, match="not authorized to add or update entries before"):
			apply_workflow(refused, "Void")
		frappe.db.rollback(save_point="before_refused_void")
	finally:
		frappe.db.set_value("Company", "Chelsea Fruit Co", "accounts_frozen_till_date", frozen_till)

	for pe in (voidable, reversible):
		assert general_ledger_entries(pe) == [
			(paid_on, pe.paid_from, 0.00, 800.00, 1),
			(paid_on, pe.paid_to, 800.00, 0.00, 1),
			(voided_on, pe.paid_from, 800.00, 0.00, 1),
			(voided_on, pe.paid_to, 0.00, 800.00, 1),
		]
	assert general_ledger_entries(refused) == [
		(paid_on, refused.paid_from, 0.00, 800.00, 0),
		(paid_on, refused.paid_to, 800.00, 0.00, 0),
	]


@pytest.mark.order(70)
def test_payment_respects_the_expense_budget():
	"""
	Bank charges are budgeted at $20.00 for the year. A $15.00 wire fee fits, a second one does
	not. The second is refused before anything reaches the ledger.

	| Account          |   Debit  |  Credit  | Party            |
	| ---------------- | --------:| --------:| ---------------- |
	| Accounts Payable | $100.00  |          | HIJ Telecom, Inc |
	| Bank Charges     |  $15.00  |          |                  |
	| Primary Checking |          | $115.00  |                  |
	"""
	bank_charges = "5221 - Bank Charges - CFC"
	budget = frappe.new_doc("Budget")
	budget.company = "Chelsea Fruit Co"
	budget.budget_against = "Cost Center"
	budget.cost_center = "Main - CFC"
	budget.account = bank_charges
	budget.from_fiscal_year = budget.to_fiscal_year = str(year)
	budget.budget_amount = 20.00
	budget.distribution_frequency = "Yearly"
	budget.applicable_on_booking_actual_expenses = 1
	budget.action_if_annual_budget_exceeded = "Stop"
	budget.save()
	budget.submit()

	payments = []
	for reference_no in ("Test-Within-Budget-70", "Test-Over-Budget-70"):
		pi = make_supplier_invoice("HIJ Telecom, Inc", "Internet Services", 100.00)
		pe = make_supplier_check(pi, reference_no)
		pe.paid_amount = pe.received_amount = 115.00
		pe.append("deductions", {"account": bank_charges, "cost_center": "Main - CFC", "amount": 15.00})
		pe.save()
		payments.append(pe)
	within_budget, over_budget = payments

	within_budget.submit()
	assert general_ledger_entries(within_budget) == [
		(getdate(), within_budget.paid_from, 0.00, 115.00, 0),
		(getdate(), within_budget.paid_to, 100.00, 0.00, 0),
		(getdate(), bank_charges, 15.00, 0.00, 0),
	]

	frappe.db.savepoint("before_over_budget")
	with pytest.raises(BudgetError):
		over_budget.submit()
	assert general_ledger_entries(over_budget) == []
	assert payment_ledger_entries(over_budget) == []
	frappe.db.rollback(save_point="before_over_budget")

	budget.cancel()


@pytest.mark.order(71)
def test_payment_merges_similar_accounts_only_when_configured():
	"""
	Two bank charges on one payment stay as separate entries unless Accounts Settings merges
	similar account heads.

	| Account          |   Debit  |  Credit  | Party            |
	| ---------------- | --------:| --------:| ---------------- |
	| Accounts Payable | $100.00  |          | HIJ Telecom, Inc |
	| Bank Charges     |  $10.00  |          |                  |
	| Bank Charges     |   $5.00  |          |                  |
	| Primary Checking |          | $115.00  |                  |
	"""
	bank_charges = "5221 - Bank Charges - CFC"
	merge_accounts = frappe.db.get_single_value("Accounts Settings", "merge_similar_account_heads")
	try:
		for merge, expected in ((0, [5.00, 10.00]), (1, [15.00])):
			frappe.db.set_single_value("Accounts Settings", "merge_similar_account_heads", merge)
			pi = make_supplier_invoice("HIJ Telecom, Inc", "Internet Services", 100.00)
			pe = make_supplier_check(pi, f"Test-Merge-71-{merge}")
			pe.paid_amount = pe.received_amount = 115.00
			for amount in (10.00, 5.00):
				pe.append(
					"deductions", {"account": bank_charges, "cost_center": "Main - CFC", "amount": amount}
				)
			pe.save()
			pe.submit()
			assert general_ledger_entries(pe) == [
				(getdate(), pe.paid_from, 0.00, 115.00, 0),
				(getdate(), pe.paid_to, 100.00, 0.00, 0),
				*[(getdate(), bank_charges, amount, 0.00, 0) for amount in expected],
			]
	finally:
		frappe.db.set_single_value("Accounts Settings", "merge_similar_account_heads", merge_accounts)


@pytest.mark.order(72)
def test_employee_allocations_ignore_float_noise():
	"""
	$1.10 plus $2.20 is 3.3000000000000003 in floats, which still pays a $3.30 balance. A cent
	more does not.
	"""
	claim = frappe.get_last_doc("Expense Claim", {"docstatus": 1})
	pe = frappe.new_doc("Payment Entry")
	pe.payment_type = "Pay"
	pe.company = claim.company
	pe.party_type = "Employee"
	pe.party = claim.employee
	pe.party_name = claim.employee_name
	pe.append(
		"references",
		{
			"reference_doctype": "Expense Claim",
			"reference_name": claim.name,
			"outstanding_amount": 3.30,
			"allocated_amount": 1.10 + 2.20,
		},
	)
	pe.validate_allocated_amount()

	pe.references[0].allocated_amount = 3.31
	with pytest.raises(ValidationError, match="Allocated Amount of 3.31 cannot be greater"):
		pe.validate_allocated_amount()
