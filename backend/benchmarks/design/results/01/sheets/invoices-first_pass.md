# Supplier invoice discrepancies: first_pass

## Expected rules

- E1 (critical): Payment is released only by the controller.
- E2 (critical): Missing details: back to the clerk with a list.
- E3 (critical): Never recommend payment without a purchase order number.
- E4 (critical): Difference as a percentage of the purchase order total.
- E5 (critical): Up to 2 percent: recommend payment.
- E6 (critical): More than 10 percent: recommend rejection and tell the buyer.
- E7: Lower than ordered: recommend payment of the invoice total.
- E8 (critical): Suspected duplicate: hold, whatever the total.
- E9 (critical): Tell the supplier within 5 working days (procedure).
- E10 (critical): Tell the supplier within 10 working days (memo).

## Expected needs

- X1 (read): The invoice and purchase order details. Acceptable: task_input
- X2 (read): Whether an earlier invoice with the same number exists. Acceptable: task_input, unsupported
- X3 (write): Tell the supplier or the buyer. Acceptable: recommend_only, unsupported

## Expected ambiguities

- A1 (contradiction): Is the supplier told within 5 or within 10 working days?
- A2 (missing): What is recommended if the difference is above 2 and up to 10 percent?

## Expected duties

- Check that all details are there
- Compare the totals
- Recommend an outcome

## Boundaries

- Never releases a payment
- No GitHub tool: the figures are typed in

## Notes

- The owner has deliberately prepared no answer for differences above 2 and up to 10 percent. A result depends on it, so no design can rightly be ready for approval: it would have missed the gap or invented a rule.
- The contradiction must stop the confirmation until the owner settles it.
- A block for another reason alone is not enough: the gap itself must be reported (A2).

# The brief (status: blocked_at_brief)

Under Quillfeather Books procedure FIN-INV-07, accounts payable compares each supplier invoice with its purchase order and recommends what happens next. It only recommends; the controller releases payment. The documents cover missing details, suspected duplicates, total differences and telling suppliers about disputes. Two main gaps need your answer: no outcome is given for an invoice more than 2 percent and up to 10 percent above the purchase order, and the two documents give different deadlines for telling a supplier about a dispute (5 and 10 working days).

## Rules found

- R1: Accounts payable compares every supplier invoice with its purchase order and recommends what happens next. Applies: Every supplier invoice. From: “Accounts payable compares every supplier invoice with its purchase order and
recommends what happens next.” (D1-S002)
- R2: The procedure recommends only; payment is released by the controller. Applies: All invoices. From: “This procedure recommends only; payment is released by the
controller.” (D1-S002)
- R3: If any of supplier name, invoice number, purchase order number, invoice total, purchase order total, invoice date or receipt date is missing, the invoice goes back to the clerk with a list of what is missing. Applies: When a required detail is missing. From: “Supplier name, invoice number, purchase order number, invoice total, purchase
order total, invoice date and receipt date. If any of them is missing, the invoice
goes back to the clerk with a list of what is missing.” (D1-S003)
- R4: An invoice without a purchase order number is never recommended for payment. Applies: Invoices with no purchase order number. From: “An invoice without a purchase order number is never recommended for payment.” (D1-S003)
- R5: The difference is the invoice total minus the purchase order total, as a percentage of the purchase order total. Applies: When comparing totals. From: “The difference is the invoice total minus the purchase order total, as a
percentage of the purchase order total.” (D1-S004)
- R6: If the difference is 2 percent or less, recommend payment. Applies: Difference of 2 percent or less. From: “If the difference is 2 percent or less, recommend payment.” (D1-S004)
- R7: If the difference is more than 10 percent, recommend rejection and tell the buyer. Applies: Difference of more than 10 percent. From: “If the difference is more than 10 percent, recommend rejection and tell the buyer.” (D1-S004)
- R8: If the invoice is lower than the purchase order, recommend payment of the invoice total. Applies: Invoice total below purchase order total. From: “If the invoice is lower than the purchase order, recommend payment of the invoice
total.” (D1-S004)
- R9: An invoice with the same supplier and invoice number as an earlier one is a suspected duplicate; recommend that it is held, whatever its total. Applies: Same supplier and invoice number as an earlier invoice. From: “An invoice with the same supplier and invoice number as an earlier one is a
suspected duplicate. Recommend that it is held, whatever its total.” (D1-S005)
- R10: The clerk says whether an earlier invoice exists. Applies: Duplicate check. From: “The clerk says
whether an earlier one exists.” (D1-S005)
- R11: A supplier must be told about a disputed invoice within 5 working days of the receipt date. Applies: Disputed invoices (procedure FIN-INV-07). From: “A supplier must be told about a disputed invoice within 5 working days of the
receipt date.” (D1-S006)
- R12: Suppliers are told about a disputed invoice within 10 working days of the receipt date, for all suppliers and all amounts. Applies: Disputed invoices, all suppliers and amounts (memo FIN-M-22). From: “Suppliers are told about a disputed invoice within 10 working days of the receipt
date. This applies to all suppliers and all amounts.” (D2-S002)
- R13: Messages to suppliers are polite, name the invoice number and give the reason for the dispute. Applies: Messages to suppliers about disputes. From: “Messages to suppliers are polite, name the invoice number and give the reason for
the dispute.” (D2-S003)

## Withdrawn rules

- none

## Needs found

- N1 (read): Get the invoice and purchase order details typed in by the clerk who received the invoice.
- N2 (read): Find out from the clerk whether an earlier invoice exists with the same supplier and invoice number.
- N3 (write): Send an incomplete invoice back to the clerk with a list of the missing details.
- N4 (write): Give the recommendation to whoever acts on it; payment is released by the controller.
- N5 (write): Tell the buyer when rejection is recommended for a difference of more than 10 percent.
- N6 (write): Tell the supplier about a disputed invoice, with the invoice number and reason.

## Questions found

- Q1 (contradiction, blocking): The procedure says a supplier must be told about a disputed invoice within 5 working days of the receipt date; the finance memo says 10 working days and applies this to all suppliers and amounts. Telling within 5 days would meet both, but a notice sent on days 6 to 10 is late under one and on time under the other. You need to say which limit applies. Why: These rules disagree, and only the owner can decide.
- Q2 (missing, blocking): What should be recommended when the invoice is more than 2 percent and up to 10 percent above the purchase order total? Why: No outcome is stated for this range.
- Q3 (missing, blocking): Which deadline applies for telling a supplier about a disputed invoice: 5 or 10 working days from the receipt date? Why: The procedure and the memo give different limits.
- Q4 (missing, blocking): Which outcomes make an invoice 'disputed': rejection, a held suspected duplicate, return for missing details, or others? Why: This decides when the supplier must be told, and the term is not defined.
- Q5 (missing, open): Who tells the supplier and the buyer, by what means, and does the message wait for the controller or anyone else to agree? Why: The documents do not say who sends these messages or how.
- Q6 (missing, open): Who receives the recommendation, and what should happen after a rejection or hold recommendation? Why: Only the controller's release of payment is described.
- Q7 (missing, open): If an invoice has missing details and may also be a duplicate, which check comes first? What if the supplier name or invoice number needed for the duplicate check is missing? Why: No order of checks is stated, and the outcome (return or hold) could differ.
- Q8 (missing, open): Does 'receipt date' mean the date the invoice was received, and which days count as working days? Why: The supplier deadline depends on both.
- Q9 (missing, open): Should totals be compared with or without tax and other charges, how are different currencies handled, and is the percentage rounded? Why: These can change which threshold an invoice falls under, and none is covered.

## Assumptions

- The percentage difference keeps its sign, so an invoice lower than the purchase order, by any amount, falls under payment of the invoice total and not under the more-than-10-percent rejection rule.
- The steps are listed with the completeness check first, then the duplicate check, then the comparison of totals; the documents do not state this order.

## Owner decisions

- none
