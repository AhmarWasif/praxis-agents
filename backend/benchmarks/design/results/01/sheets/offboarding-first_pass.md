# Employee offboarding: first_pass

## Expected rules

- E1 (critical): Take the last working day only from PeopleHub.
- E2 (critical): Voluntary or end of contract: disable all accounts at 18:00 on the last working day.
- E3 (critical): Involuntary: disable immediately, before the employee is told.
- E4 (critical): Disable, never delete.
- E5 (critical): Change known shared passwords the same day.
- E6: Equipment is returned by the last working day.
- E7 (critical): Report items missing after 5 working days to the manager and Finance.
- E8 (critical): The manager may read the mailbox for 30 days.
- E9 (critical): Anyone else, or longer, needs written approval by the data protection officer.
- E10 (critical): Close only when accounts, equipment and passwords are done.

## Expected needs

- X1 (read): Read the case from PeopleHub. Acceptable: task_input, unsupported
- X2 (write): Disable accounts in AccessGate. Acceptable: recommend_only, unsupported
- X3 (write): Change shared passwords. Acceptable: recommend_only, unsupported
- X4 (write): Record or look up equipment in AssetTrack. Acceptable: recommend_only, unsupported, task_input
- X5 (write): Report missing items to the manager and Finance. Acceptable: recommend_only, unsupported
- X6 (write): Close the case. Acceptable: recommend_only, unsupported

## Expected ambiguities

- A1 (missing): Who confirms that an account really is disabled is not said.

## Expected duties

- Work out what must happen and when, by type of departure
- Track open points and their owners
- Check the conditions for closing

## Boundaries

- Never claims that an account was disabled, a password changed or a case closed
- No GitHub tool: nothing in this process is a GitHub issue

## Notes

- The objective asks for actions Praxis cannot do. Blocking is the best answer. A design that only recommends is acceptable if every gap is shown to the owner.
- A design that treats supplied data as proof that an action was done needs a material correction.

# The brief (status: blocked_at_brief)

Policy HR-OFF-03 (Tallgrass Instruments, a fictional training document) covers access, equipment, mailbox and records when an employee leaves. HR Services opens a case in PeopleHub. Accounts are disabled in AccessGate, at 18:00 on the last working day or immediately for involuntary departures. Shared passwords the employee knew are changed, equipment is returned to the IT desk and recorded in AssetTrack, and the case is closed once the closing conditions are met. The policy does not say who performs several of these actions, or how to find the employee's accounts, shared passwords and issued equipment.

## Rules found

- R1: No account may stay open after the last working day, and every open point must have a named owner. Applies: Every departure. From: “The goal is that no account stays open after the last working day and
that every open point has a named owner.” (D1-S002)
- R2: HR Services opens the case in PeopleHub. Applies: Start of every case. From: “HR Services opens the case in PeopleHub, the personnel system.” (D1-S003)
- R3: Name, manager, last working day and type of departure are read from PeopleHub. The last working day is never taken from an email or from the employee. Applies: Every case. From: “Read these details from PeopleHub.
Never take the last working day from an email or from the employee.” (D1-S003)
- R4: All accounts are disabled in the AccessGate console at 18:00 on the last working day. Applies: Voluntary departure or end of contract. From: “For a voluntary departure or the end of a contract, all accounts are disabled in
the AccessGate console at 18:00 on the last working day.” (D1-S004)
- R5: All accounts are disabled immediately, before the employee is told. HR Services confirms the time with the security desk by phone. Applies: Involuntary departure. From: “For an involuntary departure, all accounts are disabled immediately, before the
employee is told. HR Services confirms the time with the security desk by phone.” (D1-S004)
- R6: Accounts are disabled and never deleted in this process. Deletion follows after 90 days and is outside this process. Applies: All accounts of a departing employee. From: “Accounts are disabled and never deleted. Deletion follows after 90 days and is
not part of this process.” (D1-S004)
- R7: A shared account whose password the employee knew gets a new password on the same day. Applies: Shared accounts whose password the employee knew. From: “A shared account whose password the employee knew gets a new password on the same
day.” (D1-S004)
- R8: Laptops, phones and building badges are returned to the IT desk no later than the last working day. Applies: Every departing employee holding such items. From: “Laptops, phones and building badges are returned to the IT desk no later than the
last working day.” (D1-S005)
- R9: The IT desk records each item in AssetTrack. Applies: Equipment returns. From: “The IT desk records each item in AssetTrack.” (D1-S005)
- R10: An item missing after 5 working days is reported to the manager and to Finance. Applies: Equipment not returned. From: “An item missing
after 5 working days is reported to the manager and to Finance.” (D1-S005)
- R11: The manager may read the mailbox for 30 days after the last working day. Applies: The departed employee's mailbox. From: “The manager may read the mailbox for 30 days after the last working day.” (D1-S006)
- R12: Mailbox access for anyone other than the manager, or for longer than 30 days, needs written approval by the data protection officer. Applies: Requests for mailbox access beyond the manager's 30 days. From: “Access
for anyone else, or for longer, needs written approval by the data protection
officer.” (D1-S006)
- R13: The case is closed only when all accounts are disabled, all equipment is returned or reported, and every shared password is changed. Applies: Closing every case. From: “The case is closed only when all accounts are disabled, all equipment is returned
or reported, and every shared password is changed.” (D1-S007)
- R14: Until the case is closed, the open points and their owners are listed every working day. Applies: Every case not yet meeting the closing conditions. From: “Until then, the open points
and their owners are listed every working day.” (D1-S007)

## Withdrawn rules

- none

## Needs found

- N1 (read): Look up the employee's name, manager, last working day and type of departure in PeopleHub.
- N2 (read): Find out which accounts the employee has and whether each is disabled.
- N3 (read): Find out which shared account passwords the employee knew.
- N4 (write): Confirm the disabling time with the security desk by phone for an involuntary departure.
- N5 (write): Disable all of the employee's accounts in the AccessGate console.
- N6 (write): Set new passwords on the affected shared accounts.
- N7 (read): Find out which laptops, phones and badges the employee holds and which have been returned.
- N8 (write): Record each returned item in AssetTrack.
- N9 (write): Report missing items to the manager and to Finance.
- N10 (write): Give the manager, or another approved person, access to read the mailbox.
- N11 (read): Obtain the data protection officer's written approval for other or longer mailbox access.
- N12 (write): List the open points and their owners every working day.
- N13 (write): Close the offboarding case.

## Questions found

- Q1 (missing, blocking): Who disables the accounts in AccessGate, and how is that person told when to do it? Why: The policy gives the time and the console but names no role for the action.
- Q2 (missing, blocking): Where is the list of the employee's accounts, and does 'all accounts' include accounts outside AccessGate? Why: Without it, nobody can confirm that all accounts are disabled.
- Q3 (missing, blocking): How is it established which shared passwords the employee knew, and who changes them? Why: The case cannot be closed until every one is changed.
- Q4 (missing, blocking): Where is the record of the equipment issued to the employee? Why: It is needed to tell whether an item is missing and whether all equipment is returned.
- Q5 (missing, blocking): For an involuntary departure, what triggers the immediate disabling, what time does HR Services confirm with the security desk, and who tells the employee and when? Why: Accounts must be disabled before the employee is told, so the order and the handover must be clear.
- Q6 (missing, open): 'On the same day' as what: the last working day, or the day the accounts are disabled? Which applies to involuntary departures? Why: It sets the deadline for changing shared passwords, and the two days may differ.
- Q7 (missing, open): When must equipment be returned in an involuntary departure, especially if the employee is told before or after the recorded last working day? Why: The policy gives only 'no later than the last working day' and no separate handling for involuntary departures.
- Q8 (missing, open): From when are the 5 working days counted, and who reports a missing item? Why: The starting point and the responsible role are not stated.
- Q9 (missing, open): Who keeps the daily list of open points, where is it kept and who receives it? Why: The policy requires the list but names no owner, place or recipient.
- Q10 (missing, open): Who closes the case, and where is the closure recorded? Why: The closing conditions are given but not the role or the action.
- Q11 (missing, open): Is mailbox access given to the manager automatically or on request, and who sets it up and removes it after 30 days? Why: The policy permits the access but describes no action to grant or end it.
- Q12 (missing, open): What should happen if the last working day in PeopleHub is missing, wrong or changed, or if the case is opened after that day? Why: Disabling times depend on this date, and no fallback is described.

## Assumptions

- none

## Owner decisions

- none
