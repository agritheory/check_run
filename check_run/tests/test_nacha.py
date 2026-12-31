# Copyright (c) 2026, AgriTheory and contributors
# For license information, please see license.txt

import datetime
from decimal import Decimal

import pytest

from check_run.nacha import (
	ACHBatch,
	ACHEntry,
	NACHAFile,
	ascii_text,
	cents,
	is_valid_routing_number,
	number,
)


def make_entry(
	transaction_code: int = 32,
	receiving_dfi_identification: str = "07200080",
	dfi_account_number: str = "",
	amount: int = 0,
	individual_id_number: str = "",
	individual_name: str = "",
	discretionary_data: str = "",
	addenda_record_indicator: int | str = 0,
) -> ACHEntry:
	return ACHEntry(
		transaction_code=transaction_code,
		receiving_dfi_identification=receiving_dfi_identification,
		dfi_account_number=dfi_account_number,
		amount=amount,
		individual_id_number=individual_id_number,
		individual_name=individual_name,
		discretionary_data=discretionary_data,
		addenda_record_indicator=addenda_record_indicator,
	)


@pytest.fixture
def example_entry_0():
	return make_entry(dfi_account_number="7548332", amount=5000, individual_name="Cox, Melissa")


@pytest.fixture
def example_entry_1():
	return make_entry(
		transaction_code=22,
		dfi_account_number="1254356",
		amount=26294,
		individual_name="Cox, Melissa",
	)


@pytest.fixture
def example_entry_2():
	return make_entry(
		receiving_dfi_identification="07200091",
		dfi_account_number="45876523",
		amount=10000,
		individual_name="Holden, Max",
	)


@pytest.fixture
def example_entry_3():
	return make_entry(dfi_account_number="954632", amount=2500, individual_name="Porter, Jack S")


@pytest.fixture
def example_entry_4():
	return make_entry(dfi_account_number="9875342", amount=2799, individual_name="Porter, Jack S")


@pytest.fixture
def example_entry_5():
	return make_entry(
		receiving_dfi_identification="27248012",
		dfi_account_number="857654324",
		amount=14919,
		individual_name="Good, Rhonda",
	)


@pytest.fixture
def example_entry_6():
	return make_entry(
		transaction_code=22,
		receiving_dfi_identification="27248012",
		dfi_account_number="87543",
		amount=44759,
		individual_name="Good, Rhonda",
	)


@pytest.fixture
def example_entry_7():
	# Weighted sum ends in 0, so the check digit is 0 rather than 10.
	return make_entry(
		transaction_code=22,
		receiving_dfi_identification="00306102",
		dfi_account_number="5239465",
		amount=39059,
		individual_name="Dunn, John",
	)


@pytest.fixture
def example_entry_8():
	# Nine-digit routing number: the last digit must match the computed check digit.
	return make_entry(
		transaction_code=27,
		receiving_dfi_identification="072000915",
		dfi_account_number="723458745",
		amount=145330,
		individual_name="Anderson Enterprises Incorporated",
	)


@pytest.fixture
def example_batch_0(
	example_entry_0,
	example_entry_1,
	example_entry_2,
	example_entry_3,
	example_entry_4,
	example_entry_5,
	example_entry_6,
	example_entry_7,
	example_entry_8,
):
	return ACHBatch(
		service_class_code=200,
		company_name="Anderson Enterprises Incorporated",
		company_discretionary_data="",
		company_id="1381655417",
		standard_class_code="PPD",
		company_entry_description="PAYROLL",
		company_descriptive_date=None,
		effective_entry_date=datetime.date(2002, 11, 13),
		settlement_date=None,
		originator_status_code=1,
		originating_dfi_id="072000916",
		entries=[
			example_entry_0,
			example_entry_1,
			example_entry_2,
			example_entry_3,
			example_entry_4,
			example_entry_5,
			example_entry_6,
			example_entry_7,
			example_entry_8,
		],
	)


@pytest.fixture
def example_nacha_0(example_batch_0):
	return NACHAFile(
		priority_code=1,
		immediate_destination="072000915",
		immediate_origin="072000915",
		file_creation_date=datetime.date(2002, 4, 4),
		file_creation_time=datetime.datetime(2002, 4, 4, 12, 9, 0),
		file_id_modifier="0",
		blocking_factor=10,
		format_code=1,
		immediate_destination_name="First National Bank",
		immediate_origin_name="First National Bank",
		reference_code="",
		batches=[example_batch_0],
	)


def test_entry_str(
	example_entry_0,
	example_entry_1,
	example_entry_2,
	example_entry_3,
	example_entry_4,
	example_entry_5,
	example_entry_6,
	example_entry_7,
	example_entry_8,
):
	assert (
		str(example_entry_0)
		== "6320720008057548332          0000005000               Cox, Melissa            0"
	)
	assert (
		str(example_entry_1)
		== "6220720008051254356          0000026294               Cox, Melissa            0"
	)
	assert (
		str(example_entry_2)
		== "63207200091545876523         0000010000               Holden, Max             0"
	)
	assert (
		str(example_entry_3)
		== "632072000805954632           0000002500               Porter, Jack S          0"
	)
	assert (
		str(example_entry_4)
		== "6320720008059875342          0000002799               Porter, Jack S          0"
	)
	assert (
		str(example_entry_5)
		== "632272480128857654324        0000014919               Good, Rhonda            0"
	)
	assert (
		str(example_entry_6)
		== "62227248012887543            0000044759               Good, Rhonda            0"
	)
	assert (
		str(example_entry_7)
		== "6220030610205239465          0000039059               Dunn, John              0"
	)
	assert (
		str(example_entry_8)
		== "627072000915723458745        0000145330               Anderson Enterprises I  0"
	)


def test_batch_header(example_batch_0):
	assert (
		example_batch_0.header
		== "5200Anderson Enterpr                    1381655417PPDPAYROLL   000000021113   107200091"
	)


def test_batch_control(example_batch_0):
	assert example_batch_0.entry_hash == "0098002628"
	assert example_batch_0.total_credit == 145330
	assert example_batch_0.total_debit == 145330
	assert (
		example_batch_0.control
		== "820000000900980026280000001453300000001453301381655417                         07200091"
	)


def test_ach_header(example_nacha_0):
	assert (
		example_nacha_0.header
		== "101 072000915 07200091502040412090094101First National Bank    First National Bank            "
	)


def test_ach_control(example_nacha_0):
	assert example_nacha_0.entry_hash == "0098002628"
	assert example_nacha_0.total_credit == 145330
	assert example_nacha_0.total_debit == 145330
	assert (
		example_nacha_0.control
		== "9000001000002000000090098002628000000145330000000145330                                       "
	)


def make_batch(entries: list[ACHEntry]) -> ACHBatch:
	return ACHBatch(
		company_name="Co",
		company_id="1381655417",
		standard_class_code="PPD",
		company_entry_description="PAY",
		effective_entry_date=datetime.date(2002, 11, 13),
		originating_dfi_id="072000916",
		entries=entries,
	)


def make_file(batches: list[ACHBatch], blocking_factor: int = 10) -> NACHAFile:
	return NACHAFile(
		immediate_destination="072000915",
		immediate_origin="072000915",
		file_creation_date=datetime.date(2002, 4, 4),
		file_creation_time=datetime.datetime(2002, 4, 4, 12, 9),
		blocking_factor=blocking_factor,
		immediate_destination_name="Bank",
		immediate_origin_name="Co",
		batches=batches,
	)


def test_file_is_blocked_to_twenty_records(example_nacha_0, example_batch_0):
	lines = str(example_nacha_0).split("\n")
	assert lines[0] == example_nacha_0.header
	assert lines[1] == f"{example_batch_0.header}0000001"
	for index, entry in enumerate(example_batch_0.entries, start=1):
		assert lines[index + 1] == f"{entry}{example_batch_0.trace_number(index)}"
	assert lines[11] == f"{example_batch_0.control}0000001"
	assert lines[12] == example_nacha_0.control
	assert lines[13:] == ["9" * 94] * 7
	assert len(lines) == 20
	assert all(len(line) == 94 for line in lines)
	assert not str(example_nacha_0).endswith("\n")


def test_batches_are_not_separated_by_a_blank_line():
	nacha = make_file(
		[
			make_batch([make_entry(transaction_code=22, receiving_dfi_identification="11111111")]),
			make_batch([make_entry(transaction_code=22, receiving_dfi_identification="22222222")]),
		]
	)
	lines = str(nacha).split("\n")
	assert "" not in lines
	assert len(lines) == 10
	assert all(len(line) == 94 for line in lines)
	assert lines[1].endswith("0000001")
	assert lines[4].endswith("0000002")


def test_identical_entries_and_batches_are_numbered_separately():
	entry = make_entry(transaction_code=22, amount=100, individual_name="Same Payee")
	batch = make_batch(
		[entry, make_entry(transaction_code=22, amount=100, individual_name="Same Payee")]
	)
	nacha = make_file([batch, make_batch([entry, entry])])
	lines = str(nacha).split("\n")
	entry_lines = [line for line in lines if line.startswith("6")]
	assert [line[-15:] for line in entry_lines] == [
		"072000910000001",
		"072000910000002",
		"072000910000001",
		"072000910000002",
	]
	assert [line[-7:] for line in lines if line[0] in "58"] == [
		"0000001",
		"0000001",
		"0000002",
		"0000002",
	]


def test_filler_follows_the_blocking_factor():
	nacha = make_file([make_batch([make_entry()])], blocking_factor=4)
	lines = str(nacha).split("\n")
	assert nacha.block_count == 2
	assert len(lines) == 8
	assert lines[5:] == ["9" * 94] * 3


def test_blocking_factor_must_be_positive():
	with pytest.raises(ValueError, match="Blocking factor must be at least 1"):
		str(make_file([make_batch([make_entry()])], blocking_factor=0))


def test_empty_batches_and_files_are_rejected():
	with pytest.raises(ValueError, match="at least one entry"):
		str(make_file([make_batch([])]))
	with pytest.raises(ValueError, match="at least one batch"):
		str(make_file([]))


def test_entry_hash_keeps_the_last_ten_digits():
	batch = ACHBatch(entries=[make_entry(receiving_dfi_identification="99999999", amount=1)] * 101)
	assert batch.entry_hash == f"{(99999999 * 101) % 10_000_000_000:010d}"


@pytest.mark.parametrize(
	("amount", "expected"),
	[
		(1.15, 115),
		(0.29, 29),
		(4.35, 435),
		(1234567.89, 123456789),
		("10.005", 1001),
		(Decimal("0.125"), 13),
		(0.004, 0),
		(25, 2500),
	],
)
def test_cents_rounds_half_up_instead_of_truncating(amount, expected):
	assert cents(amount) == expected


def test_float_truncation_is_the_bug_cents_avoids():
	assert int(1.15 * 100) == 114
	assert cents(1.15) == 115


@pytest.mark.parametrize(
	("routing", "valid"),
	[
		("07200091", True),
		("072000915", True),
		("003061020", True),
		("072000910", False),
		("0720009", False),
		("0720009150", False),
		("07200A91", False),
		("", False),
		(None, False),
	],
)
def test_is_valid_routing_number(routing, valid):
	assert is_valid_routing_number(routing) is valid


def test_entry_rejects_a_routing_number_with_the_wrong_check_digit():
	with pytest.raises(ValueError, match="'072000910' is not a valid routing number"):
		str(make_entry(receiving_dfi_identification="072000910"))


def test_entry_rejects_a_missing_routing_number():
	with pytest.raises(ValueError, match="is not a valid routing number"):
		str(make_entry(receiving_dfi_identification=""))


def test_entry_rejects_an_unsupported_transaction_code():
	with pytest.raises(ValueError, match="99 is not a supported transaction code"):
		str(make_entry(transaction_code=99))


def test_loan_codes_count_toward_the_right_total():
	batch = make_batch(
		[
			make_entry(transaction_code=52, amount=100),
			make_entry(transaction_code=53, amount=0),
			make_entry(transaction_code=55, amount=40),
		]
	)
	assert batch.total_credit == 100
	assert batch.total_debit == 40


def test_amount_must_fit_the_field():
	with pytest.raises(ValueError, match="does not fit in 10 digits"):
		str(make_entry(amount=10**10))


@pytest.mark.parametrize("value", [-5, None, "", "20A", True, 1.5])
def test_number_rejects_values_that_are_not_whole_numbers(value):
	with pytest.raises(ValueError, match="is not a non-negative whole number"):
		number(value, 3)


def test_number_accepts_digit_strings_from_select_fields():
	assert number("220", 3) == "220"
	assert number(7, 3) == "007"


def test_negative_amounts_are_rejected():
	with pytest.raises(ValueError, match="-500 is not a non-negative whole number"):
		str(make_entry(amount=-500))


def test_ascii_text_strips_accents_and_control_characters():
	assert ascii_text("Café Ñandú") == "Cafe Nandu"
	assert ascii_text("Line\nBreak\tTab") == "Line Break Tab"
	assert ascii_text("Fruit 🍎 Co") == "Fruit  Co"
	assert ascii_text(None) == ""


def test_non_ascii_names_still_render_94_byte_records():
	nacha = make_file([make_batch([make_entry(individual_name="Zoë Brontë-Müller\n")])])
	nacha.immediate_origin_name = "Crème Brûlée Ltd"
	rendered = str(nacha)
	assert rendered.isascii()
	lines = rendered.split("\n")
	assert all(len(line.encode()) == 94 for line in lines)
	assert lines[2][54:76] == "Zoe Bronte-Muller     "
	assert "Creme Brulee Ltd" in lines[0]


def test_descriptive_date_accepts_a_date():
	batch = make_batch([make_entry()])
	batch.company_descriptive_date = datetime.date(2002, 11, 12)
	assert batch.header[63:69] == "021112"
