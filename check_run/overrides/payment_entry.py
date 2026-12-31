# Copyright (c) 2023, AgriTheory and contributors
# For license information, please see license.txt

import base64
import copy
import json

import frappe
from erpnext.accounts.doctype.invoice_discounting.invoice_discounting import (
	get_party_account_based_on_invoice_discounting,
)
from erpnext.accounts.doctype.payment_entry.payment_entry import (
	PaymentEntry,
	_get_outstanding_reference_documents,
	add_regional_gl_entries,
)
from erpnext.accounts.general_ledger import (
	check_freezing_date,
	make_acc_dimensions_offsetting_entry,
	make_entry,
	process_gl_map,
	save_entries,
	set_as_cancel,
	validate_accounting_period,
	validate_against_pcv,
	validate_disabled_accounts,
)
from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_dimensions
from erpnext.accounts import utils as accounts_utils
from erpnext.accounts.utils import is_immutable_ledger_enabled
from erpnext.controllers.budget_controller import BudgetValidation
from frappe import _, safe_decode, scrub
from frappe.core.doctype.file.utils import get_local_image
from frappe.utils import cint, comma_and, comma_or, flt, get_link_to_form, now
from frappe.utils.data import getdate


class CheckRunPaymentEntry(PaymentEntry):
	def make_gl_entries(self, cancel=0, adv_adj=0):
		"""
		HASH: 0ff50b0e620615441e7af81eafc6be14661f6bbf
		REPO: https://github.com/frappe/erpnext/
		PATH: erpnext/accounts/doctype/payment_entry/payment_entry.py
		METHOD: make_gl_entries

		This method overrides both build_gl_map and make_gl_entries
		"""
		if self.payment_type in ("Receive", "Pay") and not self.get("party_account_field"):
			self.setup_party_account_field()
		self.set_transaction_currency_and_rate()

		voided_date = None
		if self.status == "Voided":
			# voided_date field is set via the dialog from the UI
			voided_date = frappe.get_value(self.doctype, self.name, "voided_date") or getdate()
			original_posting_date = self.posting_date
			self.voided_date = self.posting_date = voided_date

		gl_entries = []
		self.add_party_gl_entries(gl_entries)
		self.add_bank_gl_entries(gl_entries)
		self.add_deductions_gl_entries(gl_entries)
		self.add_tax_gl_entries(gl_entries)
		add_regional_gl_entries(gl_entries, self)

		merge_entries = frappe.get_single_value("Accounts Settings", "merge_similar_account_heads")
		gl_entries = process_gl_map(gl_entries, merge_entries=merge_entries)
		make_gl_entries(
			gl_entries,
			cancel=cancel,
			adv_adj=adv_adj,
			merge_entries=merge_entries,
			voided_date=voided_date,
		)

		if self.status == "Voided":
			self.posting_date = original_posting_date

	def set_status(self):
		"""
		HASH: 87232e7185fba4389faf6bc1b2408adefcd1cae9
		REPO: https://github.com/frappe/erpnext/
		PATH: erpnext/accounts/doctype/payment_entry/payment_entry.py
		METHOD: set_status
		"""
		if self.status == "Voided":
			pass
		elif self.docstatus == 2:
			self.status = "Cancelled"
		elif self.docstatus == 1:
			self.status = "Submitted"
		else:
			self.status = "Draft"

		# Insert saves the status; an update of the missing row would only take gap locks
		if not self.is_new():
			self.db_set("status", self.status, update_modified=True)

	# Bug Fix
	def get_valid_reference_doctypes(self):
		"""
		HASH: 86853224c3df3089c78b09916c1d26a63bd9751e
		REPO: https://github.com/frappe/erpnext/
		PATH: erpnext/accounts/doctype/payment_entry/payment_entry.py
		METHOD: get_valid_reference_doctypes
		"""
		if self.party_type == "Customer":
			return ("Sales Order", "Sales Invoice", "Journal Entry", "Dunning")
		elif self.party_type == "Supplier":
			return (
				"Purchase Order",
				"Purchase Invoice",
				"Journal Entry",
				"Sales Taxes and Charges",
			)  # Tax Payable
		elif self.party_type == "Shareholder":
			return ("Journal Entry",)
		elif self.party_type == "Employee":
			return ("Journal Entry", "Expense Claim")  # Expense Claim

	def validate_party_details(self):
		"""
		HASH: cd8b39d3787f17594137fa5a09a24ccd09989d6a
		REPO: https://github.com/frappe/erpnext/
		PATH: erpnext/accounts/doctype/payment_entry/payment_entry.py
		METHOD: validate_party_details
		"""
		if not self.is_tax_remittance():
			return super().validate_party_details()

		# Tax authorities are Suppliers, but the liability account is Tax, not Payable.
		# Keep ERPNext's party checks and validate the account against each tax row below.
		account = self.party_account
		try:
			self.party_account = None
			super().validate_party_details()
		finally:
			self.party_account = account

	def is_tax_remittance(self):
		return bool(
			self.payment_type == "Pay"
			and self.party_type == "Supplier"
			and self.party
			and self.paid_to
			and self.party_account == self.paid_to
			and self.references
			and all(
				row.reference_doctype == "Sales Taxes and Charges"
				and row.reference_name
				and row.allocated_amount
				for row in self.references
			)
			and frappe.get_cached_value("Account", self.paid_to, "account_type") == "Tax"
			and frappe.db.exists(
				"Check Run Settings",
				{
					"company": self.company,
					"bank_account": self.bank_account,
					"pay_to_account": self.paid_to,
					"include_tax_payable": 1,
				},
			)
		)

	def validate_reference_documents(self):
		valid_reference_doctypes = self.get_valid_reference_doctypes()

		if not valid_reference_doctypes:
			return

		for d in self.get("references"):
			if not d.allocated_amount:
				continue
			if d.reference_doctype not in valid_reference_doctypes:
				frappe.throw(
					_("Reference Doctype must be one of {0}").format(
						comma_or(_(d) for d in valid_reference_doctypes)
					)
				)

			elif d.reference_name:
				if not frappe.db.exists(d.reference_doctype, d.reference_name):
					frappe.throw(_("{0} {1} does not exist").format(d.reference_doctype, d.reference_name))
				else:
					ref_doc = frappe.get_doc(d.reference_doctype, d.reference_name)
					if d.reference_doctype == "Sales Taxes and Charges":
						if ref_doc.parenttype != "Sales Invoice" or self.paid_to != ref_doc.account_head:
							frappe.throw(_("Tax reference must belong to a Sales Invoice using the payment account."))
						if self.party_type != ref_doc.party_type or self.party != ref_doc.party:
							frappe.throw(
								_("{0} {1} is not associated with {2} {3}").format(
									_(d.reference_doctype), d.reference_name, _(self.party_type), self.party
								)
							)
					elif d.reference_doctype != "Journal Entry":
						if self.party != ref_doc.get(scrub(self.party_type)):
							frappe.throw(
								_("{0} {1} is not associated with {2} {3}").format(
									_(d.reference_doctype), d.reference_name, _(self.party_type), self.party
								)
							)
					else:
						self.validate_journal_entry()

					if d.reference_doctype in frappe.get_hooks("invoice_doctypes"):
						if self.party_type == "Customer":
							ref_party_account = (
								get_party_account_based_on_invoice_discounting(d.reference_name) or ref_doc.debit_to
							)
						elif self.party_type == "Supplier":
							ref_party_account = ref_doc.credit_to
						elif self.party_type == "Employee":
							ref_party_account = ref_doc.payable_account

						if (
							ref_party_account != self.party_account
							and not self.book_advance_payments_in_separate_party_account
						):
							frappe.throw(
								_("{0} {1} is associated with {2}, but Party Account is {3}").format(
									_(d.reference_doctype), d.reference_name, ref_party_account, self.party_account
								)
							)

						if ref_doc.doctype == "Purchase Invoice" and ref_doc.get("on_hold"):
							frappe.throw(
								_("{0} {1} is on hold").format(_(d.reference_doctype), d.reference_name),
								title=_("Invalid Purchase Invoice"),
							)

					if ref_doc.docstatus != 1:
						frappe.throw(_("{0} {1} must be submitted").format(_(d.reference_doctype), d.reference_name))

	"""
	Because Check Run processes multiple payment entries in a background queue, errors generally do not include
	enough data to identify the problem since there were written and remain appropriate for the context of an individual
	Payment Entry. This code is copied from:

	https://github.com/frappe/erpnext/blob/version-14/erpnext/accounts/doctype/payment_entry/payment_entry.py#L164

	https://github.com/frappe/erpnext/blob/version-14/erpnext/accounts/doctype/payment_entry/payment_entry.py#L194
	"""

	def validate_allocated_amount(self):
		"""
		HASH: 0ff50b0e620615441e7af81eafc6be14661f6bbf
		REPO: https://github.com/frappe/erpnext/
		PATH: erpnext/accounts/doctype/payment_entry/payment_entry.py
		METHOD: validate_allocated_amount
		"""
		if self.payment_type == "Internal Transfer":
			return

		if self.party_type in ("Customer", "Supplier"):
			self.validate_allocated_amount_with_latest_data()
		else:
			fail_message = _(
				"{0} Row {1} / {2}: Allocated Amount of {3} cannot be greater than outstanding amount of {4}."
			)
			for d in self.get("references"):
				precision = d.precision("allocated_amount")
				allocated_amount = flt(d.allocated_amount, precision)
				outstanding_amount = flt(d.outstanding_amount, precision)

				if allocated_amount > 0 and allocated_amount > outstanding_amount:
					frappe.throw(
						fail_message.format(
							self.party_name,
							d.idx,
							get_link_to_form(d.reference_doctype, d.reference_name),
							d.allocated_amount,
							d.outstanding_amount,
						)
					)

				# Check for negative outstanding invoices as well
				if allocated_amount < 0 and allocated_amount < outstanding_amount:
					frappe.throw(
						fail_message.format(
							self.party_name,
							d.idx,
							get_link_to_form(d.reference_doctype, d.reference_name),
							d.allocated_amount,
							d.outstanding_amount,
						)
					)

	def validate_allocated_amount_with_latest_data(self):
		"""
		HASH: 87232e7185fba4389faf6bc1b2408adefcd1cae9
		REPO: https://github.com/frappe/erpnext/
		PATH: erpnext/accounts/doctype/payment_entry/payment_entry.py
		METHOD: validate_allocated_amount_with_latest_data
		"""
		if not self.references:
			return

		unique_vouchers = {
			(x.reference_doctype, x.reference_name)
			for x in self.references
			if x.reference_doctype != "Sales Taxes and Charges"
		}
		vouchers = [frappe._dict({"voucher_type": x[0], "voucher_no": x[1]}) for x in unique_vouchers]
		latest_references = (
			_get_outstanding_reference_documents(
				{
					"posting_date": self.posting_date,
					"company": self.company,
					"party_type": self.party_type,
					"payment_type": self.payment_type,
					"party": self.party,
					"party_account": self.paid_from if self.payment_type == "Receive" else self.paid_to,
					"get_outstanding_invoices": True,
					"get_orders_to_be_billed": True,
					"vouchers": vouchers,
					"book_advance_payments_in_separate_party_account": self.book_advance_payments_in_separate_party_account,
				},
				validate=True,
			)
			if vouchers
			else []
		)

		latest_lookup = {}
		for d in latest_references:
			d = frappe._dict(d)
			latest_lookup.setdefault((d.voucher_type, d.voucher_no), frappe._dict())[d.payment_term] = d

		allocated_amounts = {}
		allocated_term_amounts = {}
		for idx, d in enumerate(self.get("references"), start=1):
			if d.reference_doctype == "Sales Taxes and Charges":
				continue
			latest = latest_lookup.get((d.reference_doctype, d.reference_name)) or frappe._dict()

			if (
				d.payment_term is None or d.payment_term == ""
			) and self.term_based_allocation_enabled_for_reference(
				d.reference_doctype, d.reference_name
			):
				frappe.throw(
					_(
						"{0} has Payment Term based allocation enabled. Select a Payment Term for Row #{1} in Payment References section"
					).format(frappe.bold(d.reference_name), frappe.bold(idx))
				)

			latest = latest.get(d.payment_term) or latest.get(None)
			if not latest:
				frappe.throw(
					_("{0} {1} has already been fully paid.").format(_(d.reference_doctype), d.reference_name)
				)
			elif (
				latest.outstanding_amount < latest.invoice_amount
				and flt(d.outstanding_amount, d.precision("outstanding_amount"))
				!= flt(latest.outstanding_amount, d.precision("outstanding_amount"))
				and d.payment_term == ""
			):
				frappe.throw(
					_(
						"{0} {1} has already been partly paid. Please use the 'Get Outstanding Invoice' or the 'Get Outstanding Orders' button to get the latest outstanding amounts."
					).format(_(d.reference_doctype), d.reference_name)
				)

			fail_message = _(
				"<b>Row #{1}</b> {0} / {2}: Allocated Amount of {3} cannot be greater than outstanding amount of {4}."
			)

			precision = d.precision("allocated_amount")
			allocated_amount = flt(d.allocated_amount, precision)
			key = (d.reference_doctype, d.reference_name)
			allocated_amounts[key] = allocated_amounts.get(key, 0) + allocated_amount
			total_allocated_amount = flt(allocated_amounts[key], precision)
			outstanding_amount = flt(
				latest.get("invoice_outstanding_amount", latest.outstanding_amount), precision
			)
			term_key = (*key, latest.payment_term)
			allocated_term_amounts[term_key] = allocated_term_amounts.get(term_key, 0) + allocated_amount
			allocated_term_amount = flt(allocated_term_amounts[term_key], precision)

			if (
				d.payment_term
				and (
					allocated_term_amount > 0
					and latest.payment_term_outstanding
					and (allocated_term_amount > flt(latest.payment_term_outstanding, precision))
				)
				and self.term_based_allocation_enabled_for_reference(d.reference_doctype, d.reference_name)
			):
				frappe.throw(
					_(
						"Row #{0}: Allocated amount:{1} is greater than outstanding amount:{2} for Payment Term {3}"
					).format(
						d.idx, allocated_term_amount, latest.payment_term_outstanding, d.payment_term
					)
				)

			if (allocated_amount > 0 and total_allocated_amount > outstanding_amount) or (
				allocated_amount < 0 and total_allocated_amount < outstanding_amount
			):
				frappe.throw(
					fail_message.format(
						self.party_name,
						d.idx,
						get_link_to_form(d.reference_doctype, d.reference_name),
						total_allocated_amount,
						outstanding_amount,
					)
				)


def make_gl_entries(
	gl_map,
	cancel=False,
	adv_adj=False,
	merge_entries=True,
	update_outstanding="Yes",
	from_repost=False,
	voided_date=None,  # CUSTOM CODE
):
	"""
	HASH: 0ff50b0e620615441e7af81eafc6be14661f6bbf
	REPO: https://github.com/frappe/erpnext/
	PATH: erpnext/accounts/general_ledger.py
	METHOD: make_gl_entries
	"""
	if gl_map:
		if (
			not cancel
			and not cint(frappe.get_single_value("Accounts Settings", "use_legacy_budget_controller"))
			and gl_map[0].voucher_type != "Period Closing Voucher"
		):
			BudgetValidation(gl_map=gl_map).validate()

		if not cancel:
			make_acc_dimensions_offsetting_entry(gl_map)
			validate_accounting_period(gl_map)
			validate_disabled_accounts(gl_map)
			gl_map = process_gl_map(gl_map, merge_entries, from_repost=from_repost)
			if gl_map and len(gl_map) > 1:
				if gl_map[0].voucher_type != "Period Closing Voucher":
					create_payment_ledger_entry(
						gl_map,
						cancel=0,
						adv_adj=adv_adj,
						update_outstanding=update_outstanding,
						from_repost=from_repost,
						voided_date=voided_date,  # CUSTOM CODE
					)
				save_entries(gl_map, adv_adj, update_outstanding, from_repost)
			# Post GL Map process there may no be any GL Entries
			elif gl_map:
				frappe.throw(
					_(
						"Incorrect number of General Ledger Entries found. You might have selected a wrong Account in the transaction."
					)
				)
		else:
			make_reverse_gl_entries(
				gl_map, adv_adj=adv_adj, update_outstanding=update_outstanding, voided_date=voided_date
			)  # CUSTOM CODE


def make_reverse_gl_entries(
	gl_entries=None,
	voucher_type=None,
	voucher_no=None,
	adv_adj=False,
	update_outstanding="Yes",
	partial_cancel=False,
	posting_date=None,
	voided_date=None,  # CUSTOM CODE
):
	"""
	HASH: 0ff50b0e620615441e7af81eafc6be14661f6bbf
	REPO: https://github.com/frappe/erpnext/
	PATH: erpnext/accounts/general_ledger.py
	METHOD: make_reverse_gl_entries

	Get original gl entries of the voucher
	and make reverse gl entries by swapping debit and credit
	"""

	immutable_ledger_enabled = is_immutable_ledger_enabled()

	if not gl_entries:
		gl_entry = frappe.qb.DocType("GL Entry")
		gl_entries = (
			frappe.qb.from_(gl_entry)
			.select("*")
			.where(gl_entry.voucher_type == voucher_type)
			.where(gl_entry.voucher_no == voucher_no)
			.where(gl_entry.is_cancelled == 0)
			.for_update()
		).run(as_dict=1)

	if voided_date:
		posting_date = voided_date

	if gl_entries:
		if immutable_ledger_enabled:
			# reversals are booked on the day of cancellation
			posting_date = posting_date or getdate()

		create_payment_ledger_entry(
			gl_entries,
			cancel=1,
			adv_adj=adv_adj,
			update_outstanding=update_outstanding,
			partial_cancel=partial_cancel,
			posting_date=posting_date,
			voided_date=voided_date,  # CUSTOM CODE
		)
		validate_accounting_period(gl_entries)

		is_opening = any(d.get("is_opening") == "Yes" for d in gl_entries)

		validation_date = posting_date or gl_entries[0]["posting_date"]

		check_freezing_date(validation_date, gl_entries[0]["company"], adv_adj)
		validate_against_pcv(is_opening, validation_date, gl_entries[0]["company"])

		if partial_cancel:
			# Partial cancel is only used by `Advance` in separate account feature.
			# Only cancel GL entries for unlinked reference using `voucher_detail_no`
			gle = frappe.qb.DocType("GL Entry")
			for x in gl_entries:
				query = (
					frappe.qb.update(gle)
					.set(gle.modified, now())
					.set(gle.modified_by, frappe.session.user)
					.where(
						(gle.company == x.company)
						& (gle.account == x.account)
						& (gle.party_type == x.party_type)
						& (gle.party == x.party)
						& (gle.voucher_type == x.voucher_type)
						& (gle.voucher_no == x.voucher_no)
						& (gle.against_voucher_type == x.against_voucher_type)
						& (gle.against_voucher == x.against_voucher)
						& (gle.voucher_detail_no == x.voucher_detail_no)
					)
				)

				if not immutable_ledger_enabled:
					query = query.set(gle.is_cancelled, True)

				query.run()
		else:
			if not immutable_ledger_enabled:
				gle_names = [x.get("name") for x in gl_entries]

				# if names are available, cancel only that set of entries
				if not all(gle_names):
					set_as_cancel(gl_entries[0]["voucher_type"], gl_entries[0]["voucher_no"])
				else:
					frappe.db.sql(
						"""UPDATE `tabGL Entry` SET is_cancelled = 1,
						modified=%s, modified_by=%s
						where name in %s and is_cancelled = 0""",
						(now(), frappe.session.user, tuple(gle_names)),
					)

		for entry in gl_entries:
			new_gle = copy.deepcopy(entry)
			new_gle["name"] = None
			debit = new_gle.get("debit", 0)
			credit = new_gle.get("credit", 0)

			debit_in_account_currency = new_gle.get("debit_in_account_currency", 0)
			credit_in_account_currency = new_gle.get("credit_in_account_currency", 0)
			debit_in_transaction_currency = new_gle.get("debit_in_transaction_currency", 0)
			credit_in_transaction_currency = new_gle.get("credit_in_transaction_currency", 0)

			new_gle["debit"] = credit
			new_gle["credit"] = debit
			new_gle["debit_in_account_currency"] = credit_in_account_currency
			new_gle["credit_in_account_currency"] = debit_in_account_currency
			new_gle["debit_in_transaction_currency"] = credit_in_transaction_currency
			new_gle["credit_in_transaction_currency"] = debit_in_transaction_currency

			new_gle["remarks"] = "On cancellation of " + new_gle["voucher_no"]
			new_gle["is_cancelled"] = 1

			if immutable_ledger_enabled:
				new_gle["is_cancelled"] = 0

			if posting_date:
				new_gle["posting_date"] = posting_date

			if any([debit, credit, debit_in_account_currency, credit_in_account_currency]):
				make_entry(new_gle, adv_adj, "Yes", from_reversal=True)


def tax_payable_gl_entries(gl_entries, company=None):
	if not gl_entries:
		return []
	return [
		gle
		for gle in gl_entries
		if gle.party_type
		and gle.party
		and frappe.db.exists(
			"Check Run Settings",
			{
				"company": company or gle.get("company"),
				"pay_to_account": gle.account,
				"include_tax_payable": 1,
			},
		)
	]


def get_tax_payable_gl_entries_for_voucher(voucher_type, voucher_no):
	crs = frappe.qb.DocType("Check Run Settings")
	gle = frappe.qb.DocType("GL Entry")
	return (
		frappe.qb.from_(gle)
		.inner_join(crs)
		.on(
			(gle.account == crs.pay_to_account)
			& (gle.company == crs.company)
			& (crs.include_tax_payable == 1)
		)
		.select(gle.star)
		.where(gle.voucher_type == voucher_type)
		.where(gle.voucher_no == voucher_no)
		.where(gle.is_cancelled == 0)
		.where(gle.party.isnotnull())
		.where(gle.party_type.isnotnull())
	).run(as_dict=True)


def build_tax_payment_ledger_entries(gl_entries, cancel=0):
	ple_map = []
	for gle in gl_entries:
		dr_or_cr = gle.credit - gle.debit
		dr_or_cr_account_currency = gle.credit_in_account_currency - gle.debit_in_account_currency
		if cancel:
			dr_or_cr *= -1
			dr_or_cr_account_currency *= -1

		against_voucher_type = gle.against_voucher_type if gle.against_voucher_type else gle.voucher_type
		against_voucher_no = gle.against_voucher if gle.against_voucher else gle.voucher_no

		ple = frappe._dict(
			doctype="Payment Ledger Entry",
			posting_date=gle.posting_date,
			company=gle.company,
			account_type="Payable",
			account=gle.account,
			party_type=gle.party_type,
			party=gle.party,
			project=gle.project,
			cost_center=gle.cost_center,
			finance_book=gle.finance_book,
			due_date=gle.due_date,
			voucher_type=gle.voucher_type,
			voucher_no=gle.voucher_no,
			voucher_detail_no=gle.voucher_detail_no,
			against_voucher_type=against_voucher_type,
			against_voucher_no=against_voucher_no,
			account_currency=gle.account_currency,
			amount=dr_or_cr,
			amount_in_account_currency=dr_or_cr_account_currency,
			delinked=cancel,
			remarks=gle.remarks,
		)

		dimensions_and_defaults = get_dimensions()
		if dimensions_and_defaults:
			for dimension in dimensions_and_defaults[0]:
				ple[dimension.fieldname] = gle.get(dimension.fieldname)

		ple_map.append(ple)

	return ple_map


def create_payment_ledger_entry(
	gl_entries,
	cancel=0,
	adv_adj=0,
	update_outstanding="Yes",
	from_repost=0,
	partial_cancel=False,
	posting_date=None,
	voided_date=None,  # CUSTOM CODE
):
	"""
	HASH: 87232e7185fba4389faf6bc1b2408adefcd1cae9
	REPO: https://github.com/frappe/erpnext/
	PATH: erpnext/accounts/utils.py
	METHOD: create_payment_ledger_entry
	"""
	if gl_entries:
		ple_map = accounts_utils.get_payment_ledger_entries(gl_entries, cancel=cancel)
		ple_map.extend(
			build_tax_payment_ledger_entries(tax_payable_gl_entries(gl_entries), cancel=cancel)
		)

		for entry in ple_map:
			ple = frappe.get_doc(entry)

			if cancel:
				if not is_immutable_ledger_enabled():
					delink_original_entry(ple, partial_cancel=partial_cancel, voided_date=voided_date)
					if voided_date:
						ple.delinked = 0
						ple.posting_date = voided_date
				else:
					ple.delinked = 0
					ple.posting_date = voided_date or posting_date or getdate()

			ple.flags.ignore_permissions = 1
			ple.flags.adv_adj = adv_adj
			ple.flags.from_repost = from_repost
			ple.flags.update_outstanding = update_outstanding
			ple.submit()


def delink_original_entry(pl_entry, partial_cancel=False, voided_date=None):  # CUSTOM CODE
	"""
	HASH: 8c7a313a38dfe38c9e35ca41e91389bcfaed2404
	REPO: https://github.com/frappe/erpnext/
	PATH: erpnext/accounts/utils.py
	METHOD: delink_original_entry
	"""
	if not pl_entry:
		return

	if pl_entry.doctype == "Advance Payment Ledger Entry":
		adv = frappe.qb.DocType("Advance Payment Ledger Entry")

		(
			frappe.qb.update(adv)
			.set(adv.delinked, 1)
			.set(adv.event, "Cancel")
			.set(adv.modified, now())
			.set(adv.modified_by, frappe.session.user)
			.where(adv.voucher_type == pl_entry.voucher_type)
			.where(adv.voucher_no == pl_entry.voucher_no)
			.where(adv.against_voucher_type == pl_entry.against_voucher_type)
			.where(adv.against_voucher_no == pl_entry.against_voucher_no)
			.where(adv.event == pl_entry.event)
			.run()
		)

	else:
		ple = frappe.qb.DocType("Payment Ledger Entry")
		query = (
			frappe.qb.update(ple)
			.set(ple.modified, now())
			.set(ple.modified_by, frappe.session.user)
			.where(
				(ple.company == pl_entry.company)
				& (ple.account_type == pl_entry.account_type)
				& (ple.account == pl_entry.account)
				& (ple.party_type == pl_entry.party_type)
				& (ple.party == pl_entry.party)
				& (ple.voucher_type == pl_entry.voucher_type)
				& (ple.voucher_no == pl_entry.voucher_no)
				& (ple.against_voucher_type == pl_entry.against_voucher_type)
				& (ple.against_voucher_no == pl_entry.against_voucher_no)
			)
		)

		if partial_cancel:
			query = query.where(ple.voucher_detail_no == pl_entry.voucher_detail_no)

		if not voided_date:  # CUSTOM CODE
			query = query.set(ple.delinked, True)

		query.run()


@frappe.whitelist()
def update_check_number(doc: PaymentEntry, method: str | None = None) -> None:
	mode_of_payment_type = frappe.db.get_value("Mode of Payment", doc.mode_of_payment, "type")
	if doc.bank_account and mode_of_payment_type == "Bank" and str(doc.reference_no).isdigit():
		frappe.db.set_value("Bank Account", doc.bank_account, "check_number", doc.reference_no)


@frappe.whitelist()
def validate_duplicate_check_number(doc: PaymentEntry, method: str | None = None) -> None:
	check_run_settings = frappe.db.exists(
		"Check Run Settings", {"bank_account": doc.bank_account, "pay_to_account": doc.paid_to}
	)
	if not check_run_settings or not frappe.db.get_value(
		"Check Run Settings", check_run_settings, "validate_unique_check_number"
	):
		return

	mode_of_payment_type = frappe.db.get_value("Mode of Payment", doc.mode_of_payment, "type")
	if mode_of_payment_type != "Bank" or not str(doc.reference_no).isdigit():
		return

	pe_names = frappe.get_all(
		"Payment Entry",
		{
			"payment_type": "Pay",
			"name": ["!=", doc.name],
			"docstatus": ["!=", 2],
			"reference_no": doc.reference_no,
		},
	)
	if not pe_names:
		return

	error_message = "</li><li>".join([get_link_to_form("Payment Entry", p.name) for p in pe_names])
	frappe.throw(
		msg=frappe._(
			f"Check Number {doc.reference_no} is already set in:<br><br><ul><li>{error_message}</li></ul>"
		),
		title="Check Number already exists",
	)


@frappe.whitelist()
def update_outstanding_amount(doc: PaymentEntry, method: str | None = None):
	paid_amount = doc.paid_amount if method == "on_submit" else 0.0
	for r in doc.get("references"):
		if r.reference_doctype != "Purchase Invoice":
			continue
		payment_schedules = frappe.get_all(
			"Payment Schedule",
			{"parent": r.reference_name},
			["name", "outstanding", "payment_term", "payment_amount"],
			order_by="due_date ASC",
		)
		if not payment_schedules:
			continue

		payment_schedule = frappe.get_doc("Payment Schedule", payment_schedules[0]["name"])
		precision = payment_schedule.precision("outstanding")
		payment_schedules = payment_schedules if method == "on_submit" else reversed(payment_schedules)

		for term in payment_schedules:
			if r.payment_term and term.payment_term != r.payment_term:
				continue

			if method == "on_submit":
				if term.outstanding > 0.0 and paid_amount > 0.0:
					if term.outstanding > paid_amount:
						frappe.db.set_value(
							"Payment Schedule",
							term.name,
							"outstanding",
							flt(term.outstanding - paid_amount, precision),
						)
						break
					else:
						paid_amount = flt(paid_amount - term.outstanding, precision)
						frappe.db.set_value("Payment Schedule", term.name, "outstanding", 0)
						if paid_amount <= 0.0:
							break

			if method == "on_cancel":
				if term.outstanding != term.payment_amount:
					# if this payment term had previously been allocated against
					paid_amount += flt(paid_amount + (term.payment_amount - term.outstanding), precision)
					reverse = (
						flt(paid_amount + term.outstanding, precision)
						if paid_amount < term.payment_amount
						else term.payment_amount
					)
					frappe.db.set_value("Payment Schedule", term.name, "outstanding", reverse)
					if paid_amount >= doc.paid_amount:
						break


@frappe.whitelist()
def get_image_base64_data(file_url):
	file_doc = frappe.get_doc("File", {"file_url": file_url})
	if not file_doc.has_permission(permtype="read"):
		return ""
	image, unused_filename, extn = get_local_image(file_url)
	file_content = file_doc.get_content()
	return f"data:image/{extn};base64,{safe_decode(base64.b64encode(file_content).decode('utf-8'))}"


@frappe.whitelist()
def set_voided_date(doctype, docname, voided_date):
	doc = frappe.get_doc(doctype, docname)
	voided_date = getdate(voided_date)
	if voided_date < doc.posting_date:
		frappe.throw(
			msg=_("Void As Of Date cannot be before the Payment Entry's posting date."),
			title=_("Invalid Void As Of Date"),
		)
	frappe.db.set_value(doctype, docname, "voided_date", voided_date, update_modified=False)


def validate_add_payment_term(doc: PaymentEntry, method: str | None = None):
	doc = frappe._dict(json.loads(doc)) if isinstance(doc, str) else doc
	if doc.check_run:
		return
	adjusted_refs = []
	for r in doc.get("references"):
		if r.reference_doctype == "Purchase Invoice" and not r.payment_term:
			pmt_term = frappe.get_all(
				"Payment Schedule",
				{"parent": r.reference_name, "outstanding": [">", 0.0]},
				["payment_term"],
				order_by="due_date ASC",
				limit=1,
			)
			if pmt_term:
				r.payment_term = pmt_term[0].get("payment_term")
				adjusted_refs.append(r.reference_name)
	if adjusted_refs:
		frappe.msgprint(
			msg=frappe._(
				f"An outstanding Payment Schedule term was detected and added for {comma_and(adjusted_refs)} in the references table.<br>Please review - "
				"this field must be filled in for the Payment Schedule to synchronize and to prevent a paid invoice portion from showing up in a Check Run."
			),
			title=frappe._("Payment Schedule Term Added"),
		)


@frappe.whitelist()
def update_sales_tax_payable_outstanding(doc, method=None):
	for r in doc.get("references"):
		if r.reference_doctype != "Sales Taxes and Charges":
			continue
		currently_outstanding = flt(
			frappe.db.get_value("Sales Taxes and Charges", r.reference_name, "outstanding_amount")
		)
		if method == "on_submit":
			new_outstanding = currently_outstanding - r.allocated_amount
		elif method == "on_cancel":
			new_outstanding = currently_outstanding + r.allocated_amount
		else:
			continue
		frappe.db.set_value(
			"Sales Taxes and Charges",
			r.reference_name,
			"outstanding_amount",
			new_outstanding,
		)
