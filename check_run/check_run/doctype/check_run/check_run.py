# Copyright (c) 2022, AgriTheory and contributors
# For license information, please see license.txt
import datetime
import json
import timeit
from io import BytesIO, StringIO
from itertools import groupby, zip_longest
from typing import cast

import frappe
from erpnext.accounts.doctype.payment_entry.payment_entry import PaymentEntry
from erpnext.accounts.utils import get_balance_on
from frappe.contacts.doctype.address.address import get_default_address
from frappe.desk.form.load import get_attachments
from frappe.desk.query_report import build_xlsx_data, format_fields, run
from frappe.desk.utils import get_csv_bytes, pop_csv_params
from frappe.model.document import Document
from frappe.query_builder.custom import ConstantColumn
from frappe.query_builder.functions import Coalesce, NullIf, Sum
from frappe.utils.data import add_months, flt, get_datetime, get_last_day, getdate, now, nowdate
from frappe.utils.file_manager import remove_all, save_file
from frappe.utils.password import get_decrypted_password
from frappe.utils.xlsxutils import make_xlsx
from pypdf import PdfWriter

from check_run.check_run.doctype.check_run_settings.check_run_settings import (
	CheckRunSettings,
	create,
)
from check_run.nacha import ACHBatch, ACHEntry, NACHAFile, cents, is_valid_routing_number


class CheckRun(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		ach_file_generated: DF.Check
		amended_from: DF.Link | None
		amount_check_run: DF.Currency
		bank_account: DF.Link
		beg_balance: DF.Currency
		company: DF.Link
		company_discretionary_data: DF.Data | None
		end_date: DF.Date | None
		final_check_number: DF.Int
		initial_check_number: DF.Int
		pay_to_account: DF.Link
		posting_date: DF.Date | None
		print_count: DF.Int
		status: DF.Literal[
			"Draft",
			"Pending Approval",
			"Approved",
			"Submitting",
			"Submitted",
			"Ready to Print",
			"Confirm Print",
			"Printed",
		]
		transactions: DF.LongText | None

	# end: auto-generated types

	@frappe.read_only()
	def onload(self) -> None:
		settings = None
		if self.bank_account and self.pay_to_account and self.company:
			settings = get_check_run_settings(self)
		if not settings:
			self.set_onload("settings_missing", True)
		else:
			self.set_onload("settings", json.loads(settings.as_json()))
		errors = frappe.get_all("Error Log", {"method": ["like", f"%{self.name}%"], "seen": 0})
		if errors and self.docstatus == 0:
			self.set_onload("errors", True)
		check_run_submitting = frappe.defaults.get_global_default("check_run_submitting")
		if check_run_submitting:
			self.set_onload("check_run_submitting", check_run_submitting)
		else:
			self.set_onload("check_run_submitting", False)
		if self.pay_to_account:  # type: ignore # str or None
			pay_to_account_currency = frappe.db.get_value(
				"Account", self.pay_to_account, "account_currency"  # type: ignore # str or None
			)
			self.set_onload("pay_to_account_currency", pay_to_account_currency)

		if settings:
			self.set_onload("approver_role", settings.approver_role)
			self.set_onload(
				"is_approver_user", settings.approver_role in frappe.get_roles(frappe.session.user)
			)
			self.set_onload("payment_discount_account", getattr(settings, "payment_discount_account", None))
		else:
			self.set_onload("approver_role", None)
			self.set_onload("is_approver_user", False)
			self.set_onload("payment_discount_account", None)

	def validate(self) -> None:
		gl_account = frappe.get_value("Bank Account", self.bank_account, "account")
		if not gl_account:
			frappe.throw(frappe._("This Bank Account is not associated with a General Ledger Account."))
		self.beg_balance = get_balance_on(gl_account, self.posting_date)  # type: ignore # datetime.date
		if self.flags.in_insert:
			if self.initial_check_number is None:  # type: ignore # int or None
				self.set_last_check_number()
				self.set_default_payable_account()
				self.set_default_dates()
			if self.bank_account and self.pay_to_account and self.company:
				get_check_run_settings(self)
		else:
			if self.status in ("Draft", "Pending Approval", "Approved"):  # type: ignore # str or None
				self.filter_transactions()

	def on_cancel(self) -> None:
		settings = get_check_run_settings(self)
		if not settings.allow_cancellation:
			frappe.throw(frappe._("The settings for this Check Run do not allow cancellation"))
		if settings.allow_cancellation and settings.cascade_cancellation:
			# cancel all PEs linked to this check run
			pes = frappe.get_all("Payment Entry", {"check_run": self.name, "docstatus": 1})
			for pe in pes:
				frappe.get_doc("Payment Entry", pe).cancel()
		if settings.allow_cancellation and not settings.cascade_cancellation:
			# unlink all PE's linked to this check run
			pes = frappe.get_all("Payment Entry", {"check_run": self.name, "docstatus": 1})
			for pe in pes:
				frappe.db.set_value("Payment Entry", pe, "check_run", "")

	def on_update_after_submit(self) -> None:
		# required to fire on_update_after_submit hook
		pass

	def set_status(self, status: str | None = None) -> None:
		if status:
			self.db_set("status", status)
			return
		elif self.status == "Confirm Print":  # type: ignore # str or None
			pass
		elif self.docstatus == 0:
			self.status = "Draft"
		elif self.docstatus == 1 and self.print_count > 0:  # type: ignore # print_count: int
			self.status = "Printed"
		elif self.docstatus == 1:
			self.status = "Submitted"

	def set_last_check_number(self) -> None:
		if self.ach_only().ach_only:
			return
		check_number = frappe.get_value("Bank Account", self.bank_account, "check_number")
		self.initial_check_number = int(check_number or 0) + 1

	def set_default_payable_account(self) -> None:
		if not self.pay_to_account:  # type: ignore # str or None
			self.pay_to_account = frappe.get_value("Company", self.company, "default_payable_account")

	def set_default_dates(self) -> None:
		if not self.posting_date:  # type: ignore # datetime or None
			self.posting_date = getdate()
		if not self.end_date:  # type: ignore # datetime or None
			self.end_date = getdate()

	@frappe.read_only()
	def filter_transactions(self) -> None:
		if not self.get("transactions"):
			return
		parsed_transactions = json.loads(self.get("transactions"))
		transactions = (
			[value for k, value in parsed_transactions.items()]
			if isinstance(parsed_transactions, dict)
			else parsed_transactions
		)
		for t in transactions:
			if self.not_outstanding_or_cancelled(t):
				transactions.remove(t)
		self.transactions = json.dumps(transactions)
		selected = [t for t in transactions if t.get("pay")]
		for t in selected:
			if not t.get("mode_of_payment"):
				frappe.throw(
					frappe._(f"Mode of Payment Required: {t.get('party_name')} {t.get('ref_number')}")
				)

	@frappe.read_only()
	def not_outstanding_or_cancelled(self, transaction: dict) -> bool:
		if transaction["doctype"] == "Sales Invoice":
			# Tax payable: "name" is a Sales Taxes and Charges row, "ref_number" is the parent SI
			si_docstatus = frappe.get_value("Sales Invoice", transaction.get("ref_number"), "docstatus")
			if si_docstatus != 1:
				return True
			tax_outstanding = frappe.db.get_value(
				"Sales Taxes and Charges", transaction["name"], "outstanding_amount"
			)
			return flt(tax_outstanding) == 0.0

		filters = {
			"name": transaction["name"]
			if transaction["doctype"] != "Journal Entry"
			else transaction["ref_number"]
		}
		if frappe.get_value(transaction["doctype"], filters, "docstatus") != 1:
			return True
		if transaction["doctype"] == "Journal Entry":
			gl_entry = frappe.qb.DocType("GL Entry")
			outstanding_based_on_gle = (
				frappe.qb.from_(gl_entry)
				.select((Sum(gl_entry.debit) - Sum(gl_entry.credit)).as_("outstanding_amount"))
				.where(gl_entry.party_type == transaction["party_type"])
				.where(gl_entry.account == self.pay_to_account)
				.where(gl_entry.party == transaction["party"])
				.where(gl_entry.voucher_no == filters["name"])
				.run(as_dict=True)
			)
			if outstanding_based_on_gle and not outstanding_based_on_gle[0].outstanding_amount:
				return True
		elif transaction["doctype"] == "Expense Claim":
			ec = frappe.get_value(
				transaction["doctype"],
				filters,
				["grand_total", "total_amount_reimbursed"],
				as_dict=True,
			)
			if ec.grand_total <= ec.total_amount_reimbursed:
				return True
		else:
			if frappe.get_value(transaction["doctype"], filters, "outstanding_amount") == 0.0:
				return True
		return False

	@frappe.whitelist()
	def process_check_run(self) -> None:
		check_run_submitting = frappe.defaults.get_global_default("check_run_submitting")
		if check_run_submitting:
			frappe.throw(
				frappe._(
					f"""Check run {check_run_submitting} is in process. No other check runs can be submitted until it completes. <a href="/app/background_jobs">Click here</a> for details."""
				)
			)
			return
		self.run_method("validate")
		self.status = "Submitting"
		self.filter_transactions()
		transactions = [
			t
			for t in json.loads(self.transactions or "[]")
			if t.get("pay") and not self.not_outstanding_or_cancelled(t)
		]
		if not len(transactions):
			frappe.msgprint(
				"Please check; maybe you have not selected any document to pay, or the selected document has already been paid.<br><br>Kindly refresh the page."
			)
			return
		# if len(transactions) < 1:
		# 	frappe.throw(frappe._("You must select at least one Invoice to pay."))
		self.print_count = 0
		if self.ach_only().ach_only:
			self.initial_check_number = ""  # type: ignore
			self.final_check_number = ""
		frappe.enqueue_doc(
			self.doctype, self.name, "execute_check_run", save=True, queue="short", timeout=3600, now=True
		)

	def execute_check_run(self, save: bool = False) -> None:
		frappe.defaults.set_global_default("check_run_submitting", self.name)
		frappe.db.sql("SAVEPOINT process_check_run")  # sql:ignore
		try:
			raw_transactions = self.transactions
			built_transactions = json.loads(raw_transactions or "[]")
			transactions = sorted(
				(frappe._dict(item) for item in built_transactions if item.get("pay")), key=lambda x: x.party
			)
			built_transactions = self.create_payment_entries(transactions)
		except Exception as e:
			try:
				frappe.db.rollback(save_point="process_check_run")
			except Exception as _e:
				pass
			frappe.defaults.clear_default("check_run_submitting")
			raise e

		frappe.defaults.clear_default("check_run_submitting")
		self.transactions = json.dumps(built_transactions)
		self.set_status("Submitted")
		self.save()
		self.submit()
		self.create_and_attach_positive_pay()
		frappe.db.sql("RELEASE SAVEPOINT process_check_run")  # sql:ignore

	def build_nacha_file(self, settings: CheckRunSettings) -> NACHAFile:
		electronic_mop = frappe.get_all(
			"Mode of Payment", {"type": "Electronic", "enabled": 1}, "name", pluck="name"
		)
		ach_payment_entries = list(
			{
				e.get("payment_entry")
				for e in json.loads(self.transactions or "[]")
				if e.get("mode_of_payment") in electronic_mop
			}
		)
		payment_entries = [frappe.get_doc("Payment Entry", pe) for pe in ach_payment_entries]
		return build_nacha_file_from_payment_entries(self, payment_entries, settings)

	@frappe.whitelist()
	@frappe.read_only()
	def ach_only(self) -> bool:
		transactions = json.loads(self.transactions) if self.transactions else []
		ach_only = frappe._dict({"ach_only": True, "print_checks_only": True})
		if not self.transactions:
			ach_only.ach_only = False
			ach_only.print_checks_only = False
			return ach_only
		eft_mapping = {
			mop.name: mop.type
			for mop in frappe.get_all("Mode of Payment", {"enabled": True}, ["name", "type"])
		}
		if any([eft_mapping.get(t.get("mode_of_payment")) == "Bank" for t in transactions]):
			ach_only.ach_only = False
		if any([eft_mapping.get(t.get("mode_of_payment")) == "Electronic" for t in transactions]):
			ach_only.print_checks_only = False
		return ach_only

	def get_eta(self, current, total, processing_time):
		self.last_eta = getattr(self, "last_eta", 0)
		remaining = total - current
		eta = processing_time * remaining
		if not self.last_eta or eta < self.last_eta:
			self.last_eta = eta
		return self.last_eta

	def create_payment_entries(self, transactions: list[frappe._dict]) -> list[frappe._dict]:
		settings = get_check_run_settings(self)
		split = 5
		if settings and settings.number_of_invoices_per_voucher:
			split = settings.number_of_invoices_per_voucher
		check_count = 0
		built_transactions = []
		gl_account = frappe.get_value("Bank Account", self.bank_account, "account")
		key_lookup = lambda x: x.party  # noqa: E731
		if settings and settings.split_by_address:
			key_lookup = lambda x: (x.get("party"), x.get("address"))  # noqa: E731
			for transaction in transactions:
				transaction["address"] = get_address(
					transaction.get("party"),
					transaction.get("party_type"),
					transaction.get("doctype"),
					transaction.get("name"),
				)

		idx = 0
		total = len(transactions)

		for party, party_group in groupby(transactions, key=key_lookup):
			idx += 1
			start = timeit.default_timer()

			grouped_rows = list(party_group)
			if grouped_rows[0].party_type == "Supplier":
				supplier_split = frappe.db.get_value("Supplier", party, "number_of_invoices_per_check_voucher")
				split = supplier_split if supplier_split else split

			if frappe.db.get_value("Mode of Payment", grouped_rows[0].mode_of_payment, "type") == "Bank":
				groups = list(zip_longest(*[iter(grouped_rows)] * split))
			else:
				groups = [grouped_rows]  # type: ignore

			if not groups:
				continue

			for group in groups:
				paid_references = []
				if group[0].doctype == "Purchase Invoice":
					party = frappe.db.get_value("Purchase Invoice", group[0].name, "supplier")
				elif group[0].doctype == "Expense Claim":
					party = frappe.db.get_value("Expense Claim", group[0].name, "employee")
				elif group[0].doctype == "Journal Entry":
					party = frappe.db.get_value("Journal Entry Account", group[0].name, "party")
				elif group[0].doctype == "Sales Invoice":
					party = group[0].party
				pe = frappe.new_doc("Payment Entry")
				pe.payment_type = "Pay"
				pe.posting_date = (
					nowdate()
					if settings.set_payment_entry_posting_date == "Use Today's Date"
					else self.posting_date
				)
				pe.mode_of_payment = group[0].mode_of_payment
				pe.company = self.company
				pe.bank_account = self.bank_account
				pe.paid_from = gl_account
				pe.paid_to = self.pay_to_account
				pe.paid_to_account_currency = frappe.db.get_value("Account", gl_account, "account_currency")
				pe.paid_from_account_currency = pe.paid_to_account_currency
				pe.reference_date = self.posting_date
				pe.party_type = group[0].party_type
				pe.party = party
				pe.check_run = self.name
				total_amount = 0
				if frappe.db.get_value("Mode of Payment", grouped_rows[0].mode_of_payment, "type") == "Bank":
					pe.reference_no = int(self.initial_check_number) + check_count
					check_count += 1
					self.final_check_number = str(pe.reference_no)
				else:
					pe.reference_no = frappe._(
						f"via {grouped_rows[0].mode_of_payment} {self.get_formatted('posting_date')}"
					)

				total_discount_amount = 0.0
				for reference in group:
					if not reference:
						continue
					if self.not_outstanding_or_cancelled(reference):
						continue
					if (
						settings.automatically_release_on_hold_invoices and reference.doctype == "Purchase Invoice"
					):
						if frappe.get_value(reference.doctype, reference.name, "on_hold"):
							frappe.db.set_value(reference.doctype, reference.name, "on_hold", 0)

					discount_amount = 0.0
					if reference.doctype == "Purchase Invoice" and reference.payment_term:
						discount_amount, has_discount = calculate_payment_term_discount(reference, self.posting_date)
						total_discount_amount += discount_amount

					if reference.doctype == "Journal Entry":
						reference_name = reference.ref_number
					elif reference.doctype == "Sales Invoice":
						# Tax payable: "name" is the Sales Taxes and Charges row name
						reference_name = reference.name
					else:
						reference_name = reference.name or reference.ref_number

					pe.append(
						"references",
						{
							"reference_doctype": reference.doctype
							if reference.doctype != "Sales Invoice"
							else "Sales Taxes and Charges",
							"reference_name": reference_name,
							"due_date": reference.get("due_date"),
							"outstanding_amount": flt(reference.amount),
							"allocated_amount": flt(reference.amount),
							"total_amount": flt(reference.amount),
							"payment_term": reference.payment_term
							if (reference.payment_term and reference.doctype == "Purchase Invoice")
							else "",
						},
					)
					total_amount += reference.amount
					reference.check_number = pe.reference_no
					paid_references.append(reference)
				pe.received_amount = total_amount - total_discount_amount
				pe.base_received_amount = total_amount - total_discount_amount
				pe.paid_amount = total_amount - total_discount_amount
				pe.base_paid_amount = total_amount - total_discount_amount
				pe.base_grand_total = total_amount - total_discount_amount

				if total_discount_amount > 0 and settings.payment_discount_account:
					pe.append(
						"deductions",
						{
							"account": settings.payment_discount_account,
							"amount": -total_discount_amount,
							"cost_center": frappe.get_value("Company", self.company, "cost_center"),
						},
					)

				if not pe.get("references"):  # already paid or cancelled
					continue
				try:
					pe.save()
					pe.submit()
				except Exception as e:
					frappe.db.rollback()
					frappe.log_error(title=f"{self.name} Check Run Error", message=e)
					frappe.publish_realtime("reload", "{}", doctype=self.doctype, docname=self.name)
					raise e
				for reference in paid_references:
					reference.payment_entry = pe.name
					built_transactions.append(reference)

				processing_time = timeit.default_timer() - start
				eta = self.get_eta(idx, len(transactions), processing_time)
				frappe.publish_realtime(
					"process_check_run_progress",
					{
						"current": idx,
						"total": total,
						"check_run": self.name,
						"eta": eta,
					},
					user=frappe.session.user,
				)
		return built_transactions

	@frappe.whitelist()
	def increment_print_count(self, reprint_check_number: int | None = None) -> None:
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"render_check_pdf",
			reprint_check_number=reprint_check_number,
			queue="short",
			now=True,
		)

	@frappe.whitelist()
	def render_check_pdf(self, reprint_check_number: int | None = None) -> None:
		self.print_count = self.print_count + 1
		self.set_status("Submitted")
		if not frappe.db.exists("File", "Home/Check Run"):
			try:
				cr_folder = frappe.new_doc("File")
				cr_folder.update({"file_name": "Check Run", "is_folder": True, "folder": "Home"})
				cr_folder.save()
			except Exception as e:
				pass
		settings = get_check_run_settings(self)
		initial_check_number = int(self.initial_check_number)
		if reprint_check_number and reprint_check_number != "undefined":
			self.initial_check_number = int(reprint_check_number)
		output = PdfWriter()
		transactions = json.loads(self.transactions or "[]")
		check_increment = 0
		built_transactions = []
		idx = 0
		total = len(transactions)

		for pe, grouped_rows in groupby(transactions, key=lambda x: x.get("payment_entry")):
			idx += 1
			start = timeit.default_timer()
			group = list(grouped_rows)
			mode_of_payment, docstatus = frappe.db.get_value(
				"Payment Entry", pe, ["mode_of_payment", "docstatus"]
			) or (None, None)
			if docstatus == 1 and frappe.db.get_value("Mode of Payment", mode_of_payment, "type") == "Bank":
				output = frappe.get_print(
					"Payment Entry",
					pe,
					settings.print_format or frappe.get_meta("Payment Entry").default_print_format,
					as_pdf=True,
					output=output,
					no_letterhead=0,
				)
				if initial_check_number != reprint_check_number:
					frappe.db.set_value(
						"Payment Entry", pe, "reference_no", self.initial_check_number + check_increment
					)
					for ref in group:
						ref["check_number"] = self.initial_check_number + check_increment
						built_transactions.append(ref)
				check_increment += 1
			elif docstatus == 1:
				for ref in group:
					built_transactions.append(ref)

			processing_time = timeit.default_timer() - start
			eta = self.get_eta(idx, len(transactions), processing_time)
			frappe.publish_realtime(
				"render_check_progress",
				{
					"current": idx,
					"total": total,
					"check_run": self.name,
					"eta": eta,
				},
				user=frappe.session.user,
			)

		if built_transactions and reprint_check_number:
			self.db_set("transactions", json.dumps(built_transactions))
		self.db_set("initial_check_number", self.initial_check_number)
		self.db_set("final_check_number", self.initial_check_number + (check_increment - 1))
		self.db_set("status", "Ready to Print")
		self.db_set("print_count", self.print_count)
		frappe.db.set_value("Bank Account", self.bank_account, "check_number", self.final_check_number)
		pdf_buffer = BytesIO()
		output.write(pdf_buffer)
		save_file(
			f"{self.name}.pdf",
			pdf_buffer.getvalue(),
			"Check Run",
			self.name,
			"Home/Check Run",
			False,
			0,
		)
		# The browser reloads on this event. Commit first so that request sees the PDF and status.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		frappe.publish_realtime("reload", "{}", doctype=self.doctype, docname=self.name)

	def create_and_attach_positive_pay(self):
		settings = get_check_run_settings(self)
		if not settings.attach_positive_pay:
			return

		csv_delimiter_map = {
			"Minimal": 0,
			"All": 1,
			"Non-numeric": 2,
			"None": 3,
		}
		filters = frappe._dict(
			{
				"bank_account": self.bank_account,
				"start_date": self.posting_date,
				"end_date": self.posting_date,
			}
		)
		csv_params = pop_csv_params(
			{
				"csv_delimiter": settings.csv_delimiter,
				"csv_quoting": csv_delimiter_map.get(settings.csv_quoting, 2),
			}
		)

		data = run("Positive Pay", filters, are_default_filters=False)
		data = frappe._dict(data)
		if not data.columns:
			return

		format_fields(data)
		xlsx_data, column_widths, _styles = build_xlsx_data(
			data, include_indentation=1, include_filters=False
		)
		if settings.positive_pay_file_format == "CSV":
			content = get_csv_bytes(xlsx_data, csv_params)
			file_extension = "csv"
		elif settings.positive_pay_file_format == "Excel":
			file_extension = "xlsx"
			content = make_xlsx(xlsx_data, "Query Report", column_widths=column_widths).getvalue()
		save_file(
			f"{self.name}_positive_pay.{file_extension}",
			content,
			"Check Run",
			self.name,
			"Home/Check Run",
			False,
			0,
		)


def calculate_payment_term_discount(transaction, payment_date):
	if not transaction.payment_term:
		return 0.0, False

	payment_term_doc = frappe.get_doc("Payment Term", transaction.payment_term)
	if not payment_term_doc.discount or payment_term_doc.discount <= 0:
		return 0.0, False

	posting_date = (
		getdate(transaction.posting_date)
		if isinstance(transaction.posting_date, str)
		else transaction.posting_date
	)

	if payment_term_doc.discount_validity_based_on == "Day(s) after invoice date":
		discount_end_date = posting_date + datetime.timedelta(days=payment_term_doc.discount_validity)
	elif payment_term_doc.discount_validity_based_on == "Day(s) after the end of the invoice month":
		last_day_of_month = get_last_day(posting_date)
		discount_end_date = last_day_of_month + datetime.timedelta(
			days=payment_term_doc.discount_validity
		)
	elif payment_term_doc.discount_validity_based_on == "Month(s) after the end of the invoice month":
		last_day_of_month = get_last_day(posting_date)
		discount_end_date = get_last_day(
			add_months(last_day_of_month, payment_term_doc.discount_validity)
		)

	if payment_date > discount_end_date:
		return 0.0, False

	discount_amount = 0.0
	if payment_term_doc.discount_type == "Percentage":
		discount_amount = transaction.amount * (payment_term_doc.discount / 100)
	else:
		discount_amount = min(payment_term_doc.discount, transaction.amount)

	return discount_amount, True


@frappe.whitelist()
def check_for_draft_check_run(company: str, bank_account: str, payable_account: str) -> str:
	existing = frappe.get_value(
		"Check Run",
		{
			"company": company,
			"bank_account": bank_account,
			"pay_to_account": payable_account,
			"docstatus": 0,
		},
	)
	if existing:
		return existing
	cr = frappe.new_doc("Check Run")
	cr.company = company
	cr.bank_account = bank_account
	cr.pay_to_account = payable_account
	cr.save()
	get_check_run_settings(cr)
	return cr.name


@frappe.whitelist()
def confirm_print(docname: str) -> None:
	# Remove PDF file(s)
	remove_all("Check Run", docname, from_delete=False, delete_permanently=False)

	# Reset status and enable hooks
	cr = frappe.get_doc("Check Run", docname)
	cr.db_set("status", "Printed")
	cr.run_method("on_update_after_submit")
	return


def as_check_run(doc: CheckRun | str | dict) -> CheckRun:
	if isinstance(doc, CheckRun):
		return doc
	payload = json.loads(doc) if isinstance(doc, str) else doc
	return cast(CheckRun, frappe._dict(payload))


@frappe.whitelist()
@frappe.read_only()
def get_entries(source: CheckRun | str | dict) -> dict:
	doc: CheckRun = as_check_run(source)
	if isinstance(doc.end_date, str):
		doc.end_date = getdate(doc.end_date)  # type: ignore
		doc.posting_date = getdate(doc.posting_date)  # type: ignore
	modes_of_payment = [""] + frappe.get_all("Mode of Payment", order_by="name", pluck="name")
	db_doc: CheckRun | None = None
	if frappe.db.exists("Check Run", doc.name):
		db_doc = cast(CheckRun, frappe.get_doc("Check Run", doc.name))
		if not doc.modified or get_datetime(doc.modified) < db_doc.modified:
			doc = db_doc
		if doc.end_date == db_doc.end_date and db_doc.transactions:  # type: ignore
			if db_doc.docstatus == 0:
				outstanding_transaction = []
				for row in json.loads(db_doc.transactions):
					if not db_doc.not_outstanding_or_cancelled(row):
						outstanding_transaction.append(row)
			else:
				outstanding_transaction = json.loads(db_doc.transactions)
			return {"transactions": outstanding_transaction, "modes_of_payment": modes_of_payment}

	company = doc.company  # type: ignore
	pay_to_account = doc.pay_to_account  # type: ignore
	end_date = doc.end_date  # type: ignore

	if not company or not doc.bank_account or not pay_to_account or not end_date:
		return {"transactions": [], "modes_of_payment": modes_of_payment}

	settings = resolve_check_run_settings(doc)

	# Build purchase invoices query
	payment_schedule = frappe.qb.DocType("Payment Schedule")
	purchase_invoices = frappe.qb.DocType("Purchase Invoice")
	suppliers = frappe.qb.DocType("Supplier")
	supplier_mop_sub_query = (
		frappe.qb.from_(suppliers)
		.select(suppliers.supplier_default_mode_of_payment)
		.as_("supplier_default_mode_of_payment")
		.where(purchase_invoices.supplier == suppliers.name)
	)
	stand_alone_debit_note_filter = (
		(Coalesce(payment_schedule.outstanding, purchase_invoices.outstanding_amount) > 0)
		if settings.allow_stand_alone_debit_notes == "No"
		else (Coalesce(payment_schedule.outstanding, purchase_invoices.outstanding_amount) != 0)
	)
	pi_qb = (
		frappe.qb.from_(purchase_invoices)
		.left_join(payment_schedule)
		.on(purchase_invoices.name == payment_schedule.parent)
		.select(
			ConstantColumn("Purchase Invoice").as_("doctype"),
			ConstantColumn("Supplier").as_("party_type"),
			purchase_invoices.name,
			(purchase_invoices.bill_no).as_("ref_number"),
			(purchase_invoices.supplier).as_("party"),
			(purchase_invoices.supplier_name).as_("party_name"),
			Coalesce(payment_schedule.outstanding, purchase_invoices.outstanding_amount).as_("amount"),
			Coalesce(payment_schedule.due_date, purchase_invoices.due_date).as_("due_date"),
			purchase_invoices.posting_date,
			Coalesce(
				purchase_invoices.supplier_default_mode_of_payment,
				NullIf(supplier_mop_sub_query, ""),  # suppliers.supplier_default_mode_of_payment,
				f"{settings.purchase_invoice}" or "\n",
			).as_("mode_of_payment"),
			(payment_schedule.payment_term).as_("payment_term"),
		)
		.where(Coalesce(payment_schedule.due_date, purchase_invoices.due_date) <= end_date)
		.where(Coalesce(payment_schedule.outstanding, purchase_invoices.outstanding_amount) != 0)
		.where(stand_alone_debit_note_filter)
		.where(purchase_invoices.company == company)
		.where(purchase_invoices.docstatus == 1)
		.where(purchase_invoices.credit_to == pay_to_account)
		.where(purchase_invoices.status != "Debit Note Issued")
		.where(Coalesce(purchase_invoices.release_date, datetime.date(1900, 1, 1)) < end_date)
	)

	# Build expense claims query
	exp_claims = frappe.qb.DocType("Expense Claim")
	employees = frappe.qb.DocType("Employee")
	ec_qb = (
		frappe.qb.from_(exp_claims)
		.inner_join(employees)
		.on(exp_claims.employee == employees.name)
		.select(
			ConstantColumn("Expense Claim").as_("doctype"),
			ConstantColumn("Employee").as_("party_type"),
			exp_claims.name,
			(exp_claims.name).as_("ref_number"),
			(exp_claims.employee).as_("party"),
			(employees.employee_name).as_("party_name"),
			(exp_claims.grand_total).as_("amount"),
			(exp_claims.posting_date).as_("due_date"),
			exp_claims.posting_date,
			Coalesce(
				exp_claims.mode_of_payment,
				NullIf(employees.mode_of_payment, ""),
				f"{settings.expense_claim}" or "\n",
			).as_("mode_of_payment"),
			ConstantColumn("").as_("payment_term"),
		)
		.where(exp_claims.grand_total > exp_claims.total_amount_reimbursed)
		.where(exp_claims.company == company)
		.where(exp_claims.docstatus == 1)
		.where(exp_claims.payable_account == pay_to_account)
		.where(exp_claims.posting_date <= end_date)
	)

	# Build journal entries query
	journal_entries = frappe.qb.DocType("Journal Entry")
	je_accounts = frappe.qb.DocType("Journal Entry Account")
	payment_entries = frappe.qb.DocType("Payment Entry")
	pe_ref = frappe.qb.DocType("Payment Entry Reference")

	sub_q = (
		frappe.qb.from_(payment_entries)
		.inner_join(pe_ref)
		.on(payment_entries.name == pe_ref.parent)
		.select(pe_ref.reference_name)
		.where(pe_ref.reference_doctype == "Journal Entry")
		.where(payment_entries.party == je_accounts.party)
		.where(payment_entries.docstatus == 1)
	)

	je_qb = (
		frappe.qb.from_(journal_entries)
		.inner_join(je_accounts)
		.on(journal_entries.name == je_accounts.parent)
		.select(
			ConstantColumn("Journal Entry").as_("doctype"),
			je_accounts.party_type,
			je_accounts.name,
			(journal_entries.name).as_("ref_number"),
			je_accounts.party,
			(je_accounts.party).as_("party_name"),
			(je_accounts.credit_in_account_currency).as_("amount"),
			journal_entries.due_date,
			journal_entries.posting_date,
			Coalesce(journal_entries.mode_of_payment, f"{settings.journal_entry}" or "\n").as_(
				"mode_of_payment"
			),
			ConstantColumn("").as_("payment_term"),
		)
		.where(journal_entries.company == company)
		.where(journal_entries.docstatus == 1)
		.where(je_accounts.account == pay_to_account)
		.where(journal_entries.due_date <= end_date)
		.where((journal_entries.name).notin(sub_q))
	)

	# build Sales Taxes and Charges query
	sales_taxes = frappe.qb.DocType("Sales Taxes and Charges")
	sales_invoice = frappe.qb.DocType("Sales Invoice")
	st_qb = (
		frappe.qb.from_(sales_taxes)
		.inner_join(sales_invoice)
		.on(sales_taxes.parent == sales_invoice.name)
		.inner_join(suppliers)
		.on(suppliers.name == sales_taxes.party)
		.select(
			ConstantColumn("Sales Invoice").as_("doctype"),
			sales_taxes.party_type,
			sales_taxes.name,
			sales_taxes.parent.as_("ref_number"),
			sales_taxes.party,
			(sales_taxes.party).as_("party_name"),
			(sales_taxes.tax_amount_after_discount_amount).as_("amount"),
			Coalesce(sales_taxes.due_date, sales_invoice.posting_date).as_("due_date"),
			sales_invoice.posting_date,
			Coalesce(
				NullIf(suppliers.supplier_default_mode_of_payment, ""),
				f"{settings.tax_payable}" or "\n",
			).as_("mode_of_payment"),
			ConstantColumn("").as_("payment_term"),
		)
		.where(sales_invoice.company == company)
		.where(sales_invoice.docstatus == 1)
		.where(sales_taxes.account_head == pay_to_account)
		.where(sales_invoice.posting_date <= end_date)
		.where(
			sales_taxes.outstanding_amount > 0.0
			if settings and settings.allow_stand_alone_debit_notes == "No"
			else sales_taxes.outstanding_amount != 0.0
		)
	)

	if not settings:
		query = pi_qb.union(ec_qb).union(je_qb)
	else:
		query = ""
		flags = (
			settings.include_purchase_invoices,
			settings.include_expense_claims,
			settings.include_journal_entries,
			settings.include_tax_payable,
		)
		for flag, qb in zip(flags, (pi_qb, ec_qb, je_qb, st_qb)):
			if not flag:
				continue
			if not query:
				query = qb
			else:
				query = query.union(qb)  # type: ignore
	if query:
		query = query.orderby("due_date", "name").get_sql()

	transactions = frappe.db.sql(
		query,
		{"company": company, "pay_to_account": pay_to_account, "end_date": end_date},
		as_dict=True,
	)

	file_preview_allowed = False if len(transactions) > settings.file_preview_threshold else True

	posting_date = getattr(doc, "posting_date", None)
	for transaction in transactions:
		if transaction.doctype == "Purchase Invoice" and transaction.payment_term and posting_date:
			discount_amount, has_discount = calculate_payment_term_discount(transaction, posting_date)
			transaction.discount_amount = transaction.amount - discount_amount if has_discount else 0.0
			transaction.has_discount = has_discount
		else:
			transaction.has_discount = False

		if file_preview_allowed:
			doc_name = transaction.ref_number if transaction.ref_number else transaction.name
			transaction.attachments = [
				attachment
				for attachment in get_attachments(transaction.doctype, doc_name)
				if attachment.file_url.endswith(".pdf")
			] or [
				{"file_name": doc_name, "file_url": f"/app/Form/{transaction.doctype}/{doc_name}"}
			]

		if settings and settings.pre_check_overdue_items:
			if transaction.due_date < doc.posting_date and not transaction.get("on_hold"):  # type: ignore
				transaction.pay = 1
		if transaction.doctype == "Journal Entry":
			if transaction.party_type == "Supplier":
				transaction.party_name = frappe.get_value("Supplier", transaction.party, "supplier_name")
				transaction.mode_of_payment = (
					frappe.get_value("Supplier", transaction.party, "supplier_default_mode_of_payment")
					or settings.journal_entry
				)
			if transaction.party_type == "Employee":
				transaction.party_name = frappe.get_value("Employee", transaction.party, "employee_name")
				transaction.mode_of_payment = (
					frappe.get_value("Employee", transaction.party, "mode_of_payment") or settings.journal_entry
				)

		if transaction.due_date and settings.show_due_date == "Show Days Past Due":
			transaction.due_date = (getdate(nowdate()) - transaction.due_date).days

	has_discounts = any(t.get("has_discount") for t in transactions)
	if has_discounts and settings and not settings.payment_discount_account:
		frappe.throw(
			frappe._(
				"Payment Discount Account is required in Check Run Settings when processing invoices with payment term discounts. Please configure the Payment Discount Account in Check Run Settings."
			)
		)

	outstanding_transaction = []
	if not isinstance(doc, CheckRun):
		doc = db_doc or cast(CheckRun, frappe.get_doc("Check Run"))
	for row in transactions:
		if not doc.not_outstanding_or_cancelled(row):  # type: ignore
			outstanding_transaction.append(row)
	# end
	return {"transactions": outstanding_transaction, "modes_of_payment": modes_of_payment}


@frappe.whitelist()
@frappe.read_only()
def get_balance(doc: CheckRun | str | dict) -> str:
	doc = as_check_run(doc)
	if not doc.bank_account or not doc.posting_date:
		return ""
	gl_account = frappe.get_value("Bank Account", doc.bank_account, "account")
	return get_balance_on(gl_account, doc.posting_date)


@frappe.whitelist()
def download_checks(docname: str) -> str:
	frappe.has_permission("Payment Entry", ptype="print", user=frappe.session.user, throw=True)
	file_name = frappe.get_value("File", {"attached_to_name": docname})
	frappe.db.set_value("Check Run", docname, "status", "Confirm Print")
	return frappe.get_value("File", file_name, "file_url")


@frappe.whitelist()
def download_nacha(docname: str) -> None:
	frappe.has_permission("Payment Entry", ptype="print", user=frappe.session.user, throw=True)
	doc = frappe.get_doc("Check Run", docname)
	settings = get_check_run_settings(doc)
	ach_file = doc.build_nacha_file(settings)
	if settings.custom_post_processing_hook:
		ach_file = frappe.call(settings.custom_post_processing_hook, doc, settings, ach_file)
	else:
		ach_file = str(ach_file)
	ach_file = StringIO(ach_file)
	ach_file.seek(0)
	file_ext = settings.ach_file_extension if settings and settings.ach_file_extension else "ach"
	frappe.local.response.filename = f'{docname.replace(" ", "-").replace("/", "-")}.{file_ext}'
	frappe.local.response.type = "download"
	frappe.local.response.filecontent = ach_file.read()
	comment = frappe.new_doc("Comment")
	comment.owner = "Administrator"
	comment.comment_type = "Info"
	comment.reference_doctype = "Check Run"
	comment.reference_name = doc.name
	comment.published = 1
	comment.content = f"{frappe.session.user} created a NACHA file on {now()}"
	comment.flags.ignore_permissions = True
	comment.save()
	# This method is opened with a GET, which Frappe rolls back at the end of the request.
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	if doc.ach_file_generated:
		frappe.db.set_value("Check Run", doc.name, "ach_file_generated", 1)


def build_nacha_file_from_payment_entries(
	doc: CheckRun, payment_entries: list[PaymentEntry], settings: CheckRunSettings
) -> NACHAFile:
	ach_entries = []
	exceptions = []
	company_bank = frappe.db.get_value("Bank Account", doc.bank_account, "bank")
	if not company_bank:
		exceptions.append(f"Company Bank missing for {doc.company}")
	if company_bank:
		company_bank_aba_number = frappe.db.get_value("Bank", company_bank, "aba_number")
		company_bank_account_no = frappe.db.get_value(
			"Bank Account", doc.bank_account, "bank_account_no"
		)
		company_ach_id = frappe.db.get_value("Bank Account", doc.bank_account, "company_ach_id")
	if company_bank and not company_bank_aba_number:
		exceptions.append(f"Company Bank ABA Number missing for {doc.bank_account}")
	elif company_bank and not is_valid_routing_number(company_bank_aba_number):
		exceptions.append(
			f"Company Bank ABA Number {company_bank_aba_number} is not a valid routing number"
		)
	if company_bank and not company_bank_account_no:
		exceptions.append(f"Company Bank Account Number missing for {doc.bank_account}")
	if company_bank and not company_ach_id:
		exceptions.append(f"Company Bank ACH ID missing for {doc.bank_account}")
	if not settings.ach_service_class_code:
		exceptions.append(f"ACH Service Class Code missing in Check Run Settings {settings.name}")
	if not settings.ach_standard_class_code:
		exceptions.append(f"ACH Standard Class Code missing in Check Run Settings {settings.name}")
	if not payment_entries:
		exceptions.append(f"No electronic payments in {doc.name}")
	for pe in payment_entries:
		party_bank_account = get_decrypted_password(
			pe.party_type, pe.party, fieldname="bank_account", raise_exception=False
		)
		if not party_bank_account:
			exceptions.append(f"{pe.party_type} Bank Account missing for {pe.party_name}")
		party_bank = frappe.db.get_value(pe.party_type, pe.party, "bank")
		party_bank_routing_number = ""
		if not party_bank:
			exceptions.append(f"{pe.party_type} Bank missing for {pe.party_name}")
		if party_bank:
			party_bank_routing_number = frappe.db.get_value("Bank", party_bank, "aba_number") or ""
			if not party_bank_routing_number:
				exceptions.append(f"{pe.party_type} Bank Routing Number missing for {pe.party_name}")
			elif not is_valid_routing_number(party_bank_routing_number):
				exceptions.append(
					f"{pe.party_type} Bank Routing Number {party_bank_routing_number} for {pe.party_name} is not a valid routing number"
				)
		ach_entry = ACHEntry(
			transaction_code=22,  # checking account
			receiving_dfi_identification=party_bank_routing_number,
			dfi_account_number=party_bank_account,
			amount=cents(flt(pe.paid_amount)),
			individual_id_number="",
			individual_name=pe.party_name,
			discretionary_data="",
			addenda_record_indicator=0,
		)
		ach_entries.append(ach_entry)

	if exceptions:
		frappe.throw("<br>".join(e for e in exceptions))
	company_discretionary_data = (
		doc.get("company_discretionary_data")
		if doc.get("company_discretionary_data")
		else (settings.get("company_discretionary_data") or "")
	)
	ach_description = settings.get("ach_description") or ""
	batch = ACHBatch(
		service_class_code=settings.ach_service_class_code,
		company_name=doc.get("company"),
		company_discretionary_data=company_discretionary_data[:20],
		company_id=company_ach_id,
		standard_class_code=settings.ach_standard_class_code,
		company_entry_description=ach_description[:10] or "",
		company_descriptive_date=None,
		effective_entry_date=(
			getdate()
			if settings.set_payment_entry_posting_date == "Use Today's Date"
			else getdate(doc.posting_date)
		),
		settlement_date=None,
		originator_status_code=1,
		originating_dfi_id=company_bank_aba_number,
		entries=ach_entries,
	)
	nacha_file = NACHAFile(
		priority_code=1,
		immediate_destination=company_bank_aba_number,
		immediate_origin=settings.immediate_origin or "",
		file_creation_date=getdate(),
		file_creation_time=get_datetime(),
		file_id_modifier="0",
		blocking_factor=10,
		format_code=1,
		immediate_destination_name=company_bank,
		immediate_origin_name=doc.company,
		reference_code="",
		batches=[batch],
	)
	return nacha_file


@frappe.whitelist()
def get_check_run_settings(doc: CheckRun | str | dict) -> CheckRunSettings:
	return resolve_check_run_settings(doc)


def resolve_check_run_settings(doc) -> CheckRunSettings:
	if isinstance(doc, str):
		doc = frappe._dict(json.loads(doc))
	elif isinstance(doc, dict):
		doc = frappe._dict(doc)
	if frappe.db.exists(
		"Check Run Settings", {"bank_account": doc.bank_account, "pay_to_account": doc.pay_to_account}
	):
		return frappe.get_doc(
			"Check Run Settings", {"bank_account": doc.bank_account, "pay_to_account": doc.pay_to_account}
		)
	return create(doc.company, doc.bank_account, doc.pay_to_account)


def get_address(party: str, party_type: str, doctype: str, name: str) -> str:
	if doctype == "Purchase Invoice":
		return frappe.get_value("Purchase Invoice", name, "supplier_address")
	elif doctype == "Expense Claim":
		return frappe.get_value("Employee", name, "permanent_address")
	elif doctype == "Journal Entry":
		if party_type == "Supplier":
			return get_default_address("Supplier", party)
		elif party_type == "Employee":
			return frappe.get_value("Employee", name, "permanent_address")
	return ""


@frappe.whitelist()
def start_check_pdf_render(docname: str, reprint_check_number: int | None = None) -> None:
	frappe.get_doc("Check Run", docname).increment_print_count(
		reprint_check_number=reprint_check_number
	)


@frappe.whitelist()
@frappe.read_only()
def ach_only(docname: str) -> dict:
	if not frappe.db.exists("Check Run", docname):
		return {"ach_only": False, "checks_only": False}
	cr = frappe.get_doc("Check Run", docname)
	return cr.ach_only()


@frappe.whitelist()
def process_check_run(docname: str) -> None:
	frappe.has_permission("Check Run", ptype="submit", user=frappe.session.user, throw=True)
	doc = frappe.get_doc("Check Run", docname)
	doc.process_check_run()


@frappe.whitelist()
def get_authorized_role_for_ach(doc):
	doc = frappe._dict(json.loads(doc)) if isinstance(doc, str) else doc
	role = frappe.db.get_value(
		"Check Run Settings",
		{"pay_to_account": doc.pay_to_account, "bank_account": doc.bank_account},
		"role_allowed_to_download_ach_file_multiple_times",
	)
	return role
