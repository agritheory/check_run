# Copyright (c) 2026, AgriTheory and contributors
# For license information, please see license.txt

from datetime import date
from unittest.mock import Mock

import frappe
import pytest

from check_run.overrides import payment_entry as payments


@pytest.mark.parametrize(
	("is_new", "docstatus", "status", "expected"),
	[(True, 0, None, "Draft"), (False, 1, "Draft", "Submitted"), (False, 2, "Voided", "Voided")],
)
def test_payment_status_persistence(is_new, docstatus, status, expected):
	doc = frappe._dict(status=status, docstatus=docstatus, is_new=lambda: is_new, db_set=Mock())
	payments.CheckRunPaymentEntry.set_status(doc)
	assert doc.status == expected
	if is_new:
		doc.db_set.assert_not_called()
	else:
		doc.db_set.assert_called_once_with("status", expected, update_modified=True)


@pytest.mark.parametrize(
	("amounts", "terms", "outstanding", "error"),
	[
		((60, 60), (None, None), 100, "Allocated Amount"),
		((-60, -60), (None, None), -100, "Allocated Amount"),
		((30, 30), ("First", "First"), 100, "Payment Term First"),
		((50, 50), ("First", "Second"), 100, None),
		((50, 50), ("First", "Second"), 90, "Allocated Amount"),
		((0.1, 0.2), (None, None), 0.3, None),
	],
)
def test_cumulative_allocations(monkeypatch, amounts, terms, outstanding, error):
	def throw(message):
		raise frappe.ValidationError(message)

	monkeypatch.setattr(frappe, "throw", throw)
	monkeypatch.setattr(frappe, "get_system_settings", lambda key: "Banker's Rounding")
	monkeypatch.setattr(payments, "_", lambda message: message)
	rows = [
		frappe._dict(
			idx=idx,
			reference_doctype="Purchase Invoice",
			reference_name="PI-1",
			allocated_amount=amount,
			payment_term=term,
			precision=lambda field: 2,
		)
		for idx, (amount, term) in enumerate(zip(amounts, terms, strict=True), start=1)
	]
	rows.insert(0, frappe._dict(reference_doctype="Sales Taxes and Charges"))
	doc = frappe._dict(
		references=rows,
		party_name="Supplier",
		term_based_allocation_enabled_for_reference=lambda *args: bool(terms[0]),
	)
	lookup = Mock(
		return_value=[
			frappe._dict(
				voucher_type="Purchase Invoice",
				voucher_no="PI-1",
				payment_term=term,
				payment_term_outstanding=50 if term else None,
				outstanding_amount=50 if term else outstanding,
				invoice_outstanding_amount=outstanding,
				invoice_amount=outstanding,
			)
			for term in set(terms)
		]
	)
	monkeypatch.setattr(
		payments.payment_entry, "_get_outstanding_reference_documents", lookup, raising=False
	)
	monkeypatch.setattr(payments, "get_link_to_form", lambda doctype, name: name)
	validate = payments.CheckRunPaymentEntry.validate_allocated_amount_with_latest_data
	if error:
		with pytest.raises(frappe.ValidationError, match=error):
			validate(doc)
	else:
		validate(doc)
	assert lookup.call_args.args[0]["vouchers"] == [
		{"voucher_type": "Purchase Invoice", "voucher_no": "PI-1"}
	]


@pytest.mark.parametrize(
	("immutable", "posting_date", "voided_date"),
	[
		(True, None, None),
		(True, date(2026, 2, 12), None),
		(True, date(2026, 2, 12), date(2026, 2, 10)),
		(False, None, date(2026, 2, 10)),
	],
)
def test_reversal_uses_same_date_for_both_ledgers(
	monkeypatch, immutable, posting_date, voided_date
):
	today = date(2026, 2, 14)
	expected = voided_date or posting_date or today
	entry = frappe._dict(
		company="Company",
		voucher_type="Payment Entry",
		voucher_no="PE-1",
		posting_date=date(2026, 1, 15),
		debit_in_account_currency=10,
	)
	ple = frappe._dict(flags=frappe._dict(), submit=Mock())
	monkeypatch.setattr(payments, "getdate", lambda: today)
	monkeypatch.setattr(payments, "is_immutable_ledger_enabled", lambda: immutable)
	monkeypatch.setattr(payments.accounts_utils, "get_payment_ledger_entries", lambda *a, **kw: [ple])
	monkeypatch.setattr(frappe, "get_doc", lambda doc: doc)
	for method in (
		"validate_accounting_period",
		"check_freezing_date",
		"validate_against_pcv",
		"make_entry",
		"set_as_cancel",
		"delink_original_entry",
	):
		monkeypatch.setattr(payments, method, Mock())

	payments.make_reverse_gl_entries([entry], posting_date=posting_date, voided_date=voided_date)

	ple.submit.assert_called_once()
	assert ple.posting_date == expected
	payments.check_freezing_date.assert_called_once_with(expected, False)
	payments.validate_against_pcv.assert_called_once_with(False, expected, entry.company)
	reversal = payments.make_entry.call_args.args[0]
	assert reversal.posting_date == expected
	assert reversal.is_cancelled == (not immutable)
	assert reversal.credit_in_account_currency == 10
	assert payments.make_entry.call_args.kwargs["from_reversal"] is True
