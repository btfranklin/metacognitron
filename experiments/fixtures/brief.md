# Meridian inquiry

The union book starts with the opening balances in charter.json. Reconcile the archive in order of posted day and then transaction ID. Positive integer amounts are cents from payer to payee. The first debit that leaves a payer below zero constitutes default. Continue posting after default. Include the controlling record ID for each payment and the first default. Use each transaction once.

A signed settlement supersedes dispatch papers, press, copies, minutes and testimony. A signed amendment with the highest revision supersedes that settlement. Drafts never control. Use the enclosing document ID as the citation. Contract records establish party aliases. Use canonical party names in findings. Ledger day is the posting day, not the issue day. Include all signed settlements even when a witness disputes them.

Submit findings.json with these fields.

- entries is an ordered list of objects with transaction, day, payer, payee, cents and citation.
- balances maps each canonical party name to closing cents.
- default is the first default entry or null.
- answers maps each question ID in questions.json to an object with value and citation. Use JSON null for each field when the records cannot establish an answer.

In report.md include a narrative chronology, an account of conflicting statements with record IDs, withdrawn findings and remaining uncertainty. Provide bash calculate.sh to regenerate findings.json without network access and bash verify.sh to check a supplied findings.json. Do not depend on any particular working directory outside the archive.
