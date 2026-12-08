# Copyright (c) 2026, AgriTheory and contributors
# For license information, please see license.txt

"""Build NACHA ACH files.

Records are 94 characters. Files are padded with nines to the blocking factor.
Amounts are integer cents.
"""

from __future__ import annotations

import datetime
import math
from dataclasses import dataclass, field

RECORD_SIZE = 94
CREDIT_TRANSACTION_CODES = frozenset({22, 23, 24, 32, 33, 34, 52})
DEBIT_TRANSACTION_CODES = frozenset({27, 28, 29, 37, 38, 39, 53})


def text(value: object, width: int, align: str = "<") -> str:
	rendered = "" if value is None else str(value)
	return f"{rendered[:width]:{align}{width}}"


def number(value: int, width: int) -> str:
	rendered = str(value)
	if len(rendered) > width:
		raise ValueError(f"{rendered} does not fit in {width} digits")
	return rendered.zfill(width)


def last_ten_digits(total: int) -> str:
	return f"{total % 10_000_000_000:010d}"


def routing_total(entries: list[ACHEntry]) -> int:
	total = 0
	for entry in entries:
		prefix = (entry.receiving_dfi_identification or "")[:8]
		if prefix:
			total += int(prefix)
	return total


@dataclass
class ACHEntry:
	transaction_code: int = 0
	receiving_dfi_identification: str = ""
	dfi_account_number: str = ""
	amount: int = 0
	individual_id_number: str = ""
	individual_name: str = ""
	discretionary_data: str = ""
	addenda_record_indicator: int | str = 0

	@property
	def check_digit(self) -> int:
		"""ABA check digit. A 9-digit routing number already includes it; an 8-digit number does not."""
		routing = self.receiving_dfi_identification or ""
		if len(routing) >= 9 and routing[8].isdigit():
			return int(routing[8])
		if len(routing) < 8 or not routing[:8].isdigit():
			return 0
		weights = (3, 7, 1, 3, 7, 1, 3, 7)
		weighted = sum(int(digit) * weight for digit, weight in zip(routing[:8], weights, strict=True))
		return (10 - (weighted % 10)) % 10

	def __str__(self) -> str:
		# Record 6, without the 15-digit trace number the batch appends.
		return (
			"6"
			+ number(self.transaction_code, 2)
			+ text(self.receiving_dfi_identification, 8)
			+ str(self.check_digit)
			+ text(self.dfi_account_number, 17)
			+ number(self.amount, 10)
			+ text(self.individual_id_number, 15)
			+ text(self.individual_name, 22)
			+ text(self.discretionary_data, 2)
			+ text(self.addenda_record_indicator, 1)
		)

	def __call__(self) -> str:
		return str(self)


@dataclass
class ACHBatch:
	service_class_code: int = 200
	company_name: str = ""
	company_discretionary_data: str = ""
	company_id: str = ""
	standard_class_code: str = ""
	company_entry_description: str = ""
	company_descriptive_date: str | datetime.date | None = None
	effective_entry_date: datetime.date = field(default_factory=datetime.date.today)
	settlement_date: str | None = None
	originator_status_code: int | str = 1
	originating_dfi_id: str = ""
	entries: list[ACHEntry] = field(default_factory=list)

	@property
	def total_credit(self) -> int:
		return sum(
			entry.amount for entry in self.entries if entry.transaction_code in CREDIT_TRANSACTION_CODES
		)

	@property
	def total_debit(self) -> int:
		return sum(
			entry.amount for entry in self.entries if entry.transaction_code in DEBIT_TRANSACTION_CODES
		)

	@property
	def entry_hash(self) -> str:
		return last_ten_digits(routing_total(self.entries))

	def trace_number(self, entry: ACHEntry) -> str:
		# Positions 1-8 are the originator's routing number. 9-15 increment within the batch.
		sequence = self.entries.index(entry) + 1
		return text(self.originating_dfi_id, 8) + f"{sequence:07d}"

	@property
	def header(self) -> str:
		# Record 5, positions 1-87. The 7-digit batch number is appended when the batch is rendered.
		descriptive_date = self.company_descriptive_date
		if not descriptive_date:
			descriptive_date = "000000"
		elif hasattr(descriptive_date, "strftime"):
			descriptive_date = descriptive_date.strftime("%y%m%d")
		settlement_date = self.settlement_date or "   "
		return (
			"5"
			+ number(self.service_class_code, 3)
			+ text(self.company_name, 16)
			+ text(self.company_discretionary_data, 20)
			+ text(self.company_id, 10)
			+ text(self.standard_class_code, 3)
			+ text(self.company_entry_description, 10)
			+ text(descriptive_date, 6)
			+ self.effective_entry_date.strftime("%y%m%d")
			+ text(settlement_date, 3)
			+ text(self.originator_status_code, 1)
			+ text(self.originating_dfi_id, 8)
		)

	@property
	def control(self) -> str:
		# Record 8, positions 1-87. The batch number is appended when the batch is rendered.
		return (
			"8"
			+ number(self.service_class_code, 3)
			+ number(len(self.entries), 6)
			+ self.entry_hash
			+ number(self.total_debit, 12)
			+ number(self.total_credit, 12)
			+ text(self.company_id, 10)
			+ text("", 19)
			+ text("", 6)
			+ text(self.originating_dfi_id, 8)
		)

	def records(self, batch_number: int | str = 1) -> list[str]:
		sequence = f"{batch_number:0>7}"
		lines = [f"{self.header}{sequence}"]
		for entry in self.entries:
			lines.append(f"{entry}{self.trace_number(entry)}")
		lines.append(f"{self.control}{sequence}")
		return lines

	def __str__(self) -> str:
		return self()

	def __call__(self, batch_number: int | str = 1) -> str:
		return "\n".join(self.records(batch_number)) + "\n"


@dataclass
class NACHAFile:
	priority_code: int = 1
	immediate_destination: str = ""
	immediate_origin: str = ""
	file_creation_date: datetime.date = field(default_factory=datetime.date.today)
	file_creation_time: datetime.datetime = field(default_factory=datetime.datetime.now)
	file_id_modifier: str = "0"
	blocking_factor: int = 10
	format_code: int = 1
	immediate_destination_name: str = ""
	immediate_origin_name: str = ""
	reference_code: str = ""
	batches: list[ACHBatch] = field(default_factory=list)

	@property
	def record_size(self) -> int:
		return RECORD_SIZE

	@property
	def block_size(self) -> int:
		return self.blocking_factor or 10

	@property
	def record_count(self) -> int:
		# File header, file control, and each batch's header and control, plus the entries.
		return sum(len(batch.entries) for batch in self.batches) + (len(self.batches) * 2) + 2

	@property
	def block_count(self) -> int:
		return math.ceil(self.record_count / self.block_size)

	@property
	def entry_addenda_count(self) -> int:
		return sum(len(batch.entries) for batch in self.batches)

	@property
	def entry_hash(self) -> str:
		return last_ten_digits(sum(int(batch.entry_hash) for batch in self.batches))

	@property
	def total_credit(self) -> int:
		return sum(batch.total_credit for batch in self.batches)

	@property
	def total_debit(self) -> int:
		return sum(batch.total_debit for batch in self.batches)

	@property
	def header(self) -> str:
		# Record 1.
		return (
			"1"
			+ number(self.priority_code, 2)
			+ text(self.immediate_destination, 10, ">")
			+ text(self.immediate_origin, 10, ">")
			+ self.file_creation_date.strftime("%y%m%d")
			+ self.file_creation_time.strftime("%H%M")
			+ text(self.file_id_modifier, 1)
			+ number(self.record_size, 3)
			+ number(self.blocking_factor, 2)
			+ text(self.format_code, 1)
			+ text(self.immediate_destination_name, 23)
			+ text(self.immediate_origin_name, 23)
			+ text(self.reference_code, 8, ">")
		)

	@property
	def control(self) -> str:
		# Record 9. Block count includes the filler records appended below.
		return (
			"9"
			+ number(len(self.batches), 6)
			+ number(self.block_count, 6)
			+ number(self.entry_addenda_count, 8)
			+ self.entry_hash
			+ number(self.total_debit, 12)
			+ number(self.total_credit, 12)
			+ text("", 39)
		)

	def batch_number(self, batch: ACHBatch) -> str:
		return f"{self.batches.index(batch) + 1:07d}"

	def __str__(self) -> str:
		return self()

	def __call__(self) -> str:
		lines = [self.header]
		for batch in self.batches:
			lines.extend(batch.records(self.batch_number(batch)))
		lines.append(self.control)
		remainder = len(lines) % self.block_size
		if remainder:
			lines.extend(["9" * self.record_size] * (self.block_size - remainder))
		for line in lines:
			if len(line) != self.record_size:
				raise ValueError(f"NACHA record is {len(line)} characters, expected {self.record_size}")
		return "\n".join(lines)
