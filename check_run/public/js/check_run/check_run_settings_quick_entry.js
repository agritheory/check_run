// Copyright (c) 2026, AgriTheory and contributors
// For license information, please see license.txt

frappe.provide('check_run')
frappe.provide('frappe.ui.form')

frappe.ui.form.CheckRunSettingsQuickEntryForm = class CheckRunSettingsQuickEntryForm extends (
	frappe.ui.form.QuickEntryForm
) {
	/* jscpd:ignore-start */
	constructor(doctype, after_insert, init_callback, doc, force) {
		super(doctype, after_insert, init_callback, doc, force)
	}
	render_dialog() {
		this.mandatory = this.get_fields()
		super.render_dialog()
		this.dialog.$wrapper.find('.btn-secondary').hide()
		this.dialog.fields_dict['bank_account'].get_query = () => {
			return {
				filters: {
					is_company_account: 1,
					company: this.dialog.get_field('company').value,
				},
			}
		}
		this.dialog.fields_dict['pay_to_account'].get_query = () => {
			return {
				filters: {
					company: this.dialog.get_field('company').value,
					account_type: ['in', ['Payable', 'Tax']],
				},
			}
		}
		this.dialog.fields_dict['company'].df.onchange = () => {
			this.default_accounts()
		}
		this.default_accounts()
	}
	get_fields() {
		return [
			{
				label: __('Company'),
				fieldname: 'company',
				fieldtype: 'Link',
				options: 'Company',
				reqd: 1,
			},
			{
				label: __('Paid From (Bank Account'),
				fieldname: 'bank_account',
				fieldtype: 'Link',
				options: 'Bank Account',
				reqd: 1,
			},
			{
				label: __('Payable Account'),
				fieldname: 'pay_to_account',
				fieldtype: 'Link',
				options: 'Account',
				reqd: 1,
			},
		]
	}
	default_accounts() {
		const route = frappe.get_route()
		if (route && route[0] == 'Form') {
			const doc = frappe.get_doc(route[1], route[2])
			this.dialog.fields_dict['company'] = doc.company
			this.dialog.fields_dict['pay_to_account'].set_value(doc.pay_to_account)
			this.dialog.fields_dict['bank_account'].set_value(doc.bank_account)
		} else {
			let company = this.dialog.fields_dict.company.get_value()
			frappe.db.get_value('Company', company, 'default_payable_account').then(r => {
				this.dialog.fields_dict['pay_to_account'].set_value(r.message.default_payable_account)
			})
			frappe.db
				.get_value('Bank Account', { company: company, is_default: 1, is_company_account: 1 }, 'name')
				.then(r => {
					this.dialog.fields_dict['bank_account'].set_value(r.message.name)
				})
		}
	}
	/* jscpd:ignore-end */
	register_primary_action() {
		const me = this
		this.dialog.set_primary_action(__('Save'), () => {
			let values = me.dialog.get_values()
			if (!values) return
			frappe
				.xcall('check_run.check_run.doctype.check_run_settings.check_run_settings.create', {
					company: values.company,
					bank_account: values.bank_account,
					pay_to_account: values.pay_to_account,
				})
				.then(r => {
					me.dialog.hide()
					frappe.set_route('Form', 'Check Run Settings', r.name)
				})
		})
	}
}
