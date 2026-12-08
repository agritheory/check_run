# Copyright (c) 2026, AgriTheory and contributors
# For license information, please see license.txt

import datetime

import pytest

from check_run.nacha import ACHBatch, ACHEntry, NACHAFile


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
	# Nine-digit routing number: the last digit is the check digit and is not recomputed.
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


def test_file_is_blocked_to_twenty_records(example_nacha_0, example_batch_0):
	rendered = example_nacha_0()
	assert str(example_nacha_0) == rendered
	lines = rendered.split("\n")
	assert lines[0] == example_nacha_0.header
	assert lines[1] == f"{example_batch_0.header}0000001"
	for index, entry in enumerate(example_batch_0.entries, start=1):
		assert lines[index + 1] == f"{entry}{example_batch_0.trace_number(entry)}"
	assert lines[11] == f"{example_batch_0.control}0000001"
	assert lines[12] == example_nacha_0.control
	assert lines[13:] == ["9" * 94] * 7
	assert len(lines) == 20
	assert all(len(line) == 94 for line in lines)
	assert not rendered.endswith("\n")


def test_batches_are_not_separated_by_a_blank_line():
	def batch(routing: str) -> ACHBatch:
		return ACHBatch(
			company_name="Co",
			company_id="1381655417",
			standard_class_code="PPD",
			company_entry_description="PAY",
			effective_entry_date=datetime.date(2002, 11, 13),
			originating_dfi_id="072000916",
			entries=[make_entry(transaction_code=22, receiving_dfi_identification=routing, amount=100)],
		)

	nacha = NACHAFile(
		immediate_destination="072000915",
		immediate_origin="072000915",
		file_creation_date=datetime.date(2002, 4, 4),
		file_creation_time=datetime.datetime(2002, 4, 4, 12, 9),
		immediate_destination_name="Bank",
		immediate_origin_name="Co",
		batches=[batch("11111111"), batch("22222222")],
	)
	lines = nacha().split("\n")
	assert "" not in lines
	assert len(lines) == 10
	assert all(len(line) == 94 for line in lines)
	assert lines[1].endswith("0000001")
	assert lines[4].endswith("0000002")


def test_entry_hash_keeps_the_last_ten_digits():
	batch = ACHBatch(entries=[make_entry(receiving_dfi_identification="99999999", amount=1)] * 101)
	assert batch.entry_hash == f"{(99999999 * 101) % 10_000_000_000:010d}"


def test_amount_must_fit_the_field():
	entry = make_entry(amount=10**10)
	with pytest.raises(ValueError, match="does not fit in 10 digits"):
		str(entry)


def test_dates_and_entries_are_not_shared_across_instances():
	first_file = NACHAFile()
	second_file = NACHAFile()
	assert first_file.file_creation_date is not second_file.file_creation_date
	assert first_file.file_creation_time is not second_file.file_creation_time
	assert first_file.blocking_factor == 10

	first_batch = ACHBatch()
	second_batch = ACHBatch()
	assert first_batch.effective_entry_date is not second_batch.effective_entry_date
	first_batch.entries.append(make_entry())
	assert second_batch.entries == []
