# Copyright (c) 2026, AgriTheory and contributors
# For license information, please see license.txt

"""Build NACHA ACH files.

Records are 94 ASCII characters. Files are padded with nines to the blocking factor.
Amounts are integer cents.
"""

from __future__ import annotations

import datetime
import math
import unicodedata
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

RECORD_SIZE = 94
CREDIT_TRANSACTION_CODES = frozenset({22, 23, 24, 32, 33, 34, 42, 43, 52, 53})
DEBIT_TRANSACTION_CODES = frozenset({27, 28, 29, 37, 38, 39, 47, 48, 55, 56})
ROUTING_WEIGHTS = (3, 7, 1, 3, 7, 1, 3, 7)


def cents(amount: float | int | str | Decimal) -> int:
	"""Convert a currency amount to integer cents, rounding half up."""
	return int((Decimal(str(amount)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def ascii_text(value: object) -> str:
	# Accented letters lose their accent; other non-ASCII and control characters are dropped or blanked.
	decomposed = unicodedata.normalize("NFKD", "" if value is None else str(value))
	rendered = decomposed.encode("ascii", "ignore").decode("ascii")
	return "".join(character if character.isprintable() else " " for character in rendered)


def text(value: object, width: int, align: str = "<") -> str:
	return f"{ascii_text(value)[:width]:{align}{width}}"


def number(value: int | str, width: int) -> str:
	rendered = str(value)
	if isinstance(value, bool) or not rendered.isdigit():
		raise ValueError(f"{value!r} is not a non-negative whole number")
	if len(rendered) > width:
		raise ValueError(f"{rendered} does not fit in {width} digits")
	return rendered.zfill(width)


def last_ten_digits(total: int) -> str:
	return f"{total % 10_000_000_000:010d}"


def routing_check_digit(routing: str) -> int:
	weighted = sum(int(digit) * weight for digit, weight in zip(routing[:8], ROUTING_WEIGHTS))
	return (10 - (weighted % 10)) % 10


def is_valid_routing_number(routing: str | None) -> bool:
	"""Accept an 8-digit routing number, or a 9-digit one whose last digit is its check digit."""
	if not routing or not routing.isdigit():
		return False
	if len(routing) == 8:
		return True
	return len(routing) == 9 and int(routing[8]) == routing_check_digit(routing)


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
		if not is_valid_routing_number(self.receiving_dfi_identification):
			raise ValueError(f"{self.receiving_dfi_identification!r} is not a valid routing number")
		return routing_check_digit(self.receiving_dfi_identification)

	@property
	def is_credit(self) -> bool:
		return self.transaction_code in CREDIT_TRANSACTION_CODES

	@property
	def is_debit(self) -> bool:
		return self.transaction_code in DEBIT_TRANSACTION_CODES

	def __str__(self) -> str:
		# Record 6, without the 15-digit trace number the batch appends.
		if not (self.is_credit or self.is_debit):
			raise ValueError(f"{self.transaction_code!r} is not a supported transaction code")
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


@dataclass
class ACHBatch:
	service_class_code: int | str = 200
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
		return sum(entry.amount for entry in self.entries if entry.is_credit)

	@property
	def total_debit(self) -> int:
		return sum(entry.amount for entry in self.entries if entry.is_debit)

	@property
	def entry_hash(self) -> str:
		return last_ten_digits(
			sum(int(entry.receiving_dfi_identification[:8]) for entry in self.entries)
		)

	def trace_number(self, sequence: int) -> str:
		# Positions 1-8 are the originator's routing number. 9-15 increment within the batch.
		return text(self.originating_dfi_id, 8) + number(sequence, 7)

	@property
	def header(self) -> str:
		# Record 5, positions 1-87. The 7-digit batch number is appended when the batch is rendered.
		descriptive_date = self.company_descriptive_date
		if not descriptive_date:
			descriptive_date = "000000"
		elif isinstance(descriptive_date, datetime.date):
			descriptive_date = descriptive_date.strftime("%y%m%d")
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
			+ text(self.settlement_date, 3)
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

	def records(self, batch_number: int = 1) -> list[str]:
		if not self.entries:
			raise ValueError("A batch must have at least one entry")
		sequence = number(batch_number, 7)
		lines = [f"{self.header}{sequence}"]
		for index, entry in enumerate(self.entries, start=1):
			lines.append(f"{entry}{self.trace_number(index)}")
		lines.append(f"{self.control}{sequence}")
		return lines

	def __str__(self) -> str:
		return "\n".join(self.records())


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
	def record_count(self) -> int:
		# File header, file control, and each batch's header and control, plus the entries.
		return self.entry_addenda_count + (len(self.batches) * 2) + 2

	@property
	def block_count(self) -> int:
		if self.blocking_factor < 1:
			raise ValueError(f"Blocking factor must be at least 1, not {self.blocking_factor}")
		return math.ceil(self.record_count / self.blocking_factor)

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

	def __str__(self) -> str:
		if not self.batches:
			raise ValueError("A NACHA file must have at least one batch")
		lines = [self.header]
		for batch_number, batch in enumerate(self.batches, start=1):
			lines.extend(batch.records(batch_number))
		lines.append(self.control)
		filler = (self.block_count * self.blocking_factor) - len(lines)
		lines.extend(["9" * self.record_size] * filler)
		for line in lines:
			if len(line) != self.record_size or not line.isascii():
				raise ValueError(f"NACHA record is not {self.record_size} ASCII characters: {line!r}")
		return "\n".join(lines)
