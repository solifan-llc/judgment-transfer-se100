# Judgment Transfer for SE100 · A guide for reviewers

[Overview](README_en.md) · [Architecture](ARCHITECTURE.md)

**What does an experienced reviewer still need to check after reading the procedure?** Start with two cases that look alike but require different actions. They can reveal which conditions need documenting and where a person needs to intervene.

## Compare two hotel claims

Select **Open the SE100 travel expense demo**. The walkthrough is in Japanese.

1. **4人の申請 · Four claims** — Compare the hotel statements for Noboru Rei and Ai Ei. Both show ¥18,600 paid in full. Look for the cardholder’s name, the amount the employee paid and confirmation that the payment went through.
2. **担当者の補足 · Reviewer’s explanation** — Compare the procedure with the reviewer’s explanation. In the demo, select **補足条件を承認して、同じ申請を確かめる** to approve the additional conditions and check the same four claims.
3. **判断の変化 · What changed** — Only Rei’s claim moves to the manager for approval. Ei still needs to supply a payment record showing the amount paid personally. The manager decides whether to approve reimbursement.

To work through the same procedure with the on-device model, expand **教材を通常の業務画面で使う** near the bottom of the page and select **この手順書を機内AIで検証する**.

## Document your own workflow

For this example, choose **Try with sample files** and open **Services agreement and November invoice**. The agreement begins on November 16 at ¥90,000 per month. The invoice shows ¥45,000 before tax.

1. **Define the decision.** Select **Use my own workflow**, then **New workspace**. Describe a specific question, such as “What should we check before routing the November invoice for approval?”
2. **Add the source material.** Under **Materials and explanation**, add the agreement and the invoice. Select **Organize the work**. Open the cited passages to distinguish what the documents establish from what a reviewer needs to explain.
3. **Explain the checks.** For example, “For this agreement, divide the monthly fee by the number of calendar days in the billing month. Include both the first and last days of the billing period. Round the prorated amount down to the nearest yen.” Select **Add explanation**, then **Organize the work** again. The 15 days of service in a 30-day month explain the ¥45,000 charge. Record whom to contact and what to request if delivery is still unconfirmed.
4. **Review and approve the conditions.** Check the proposed conditions and exceptions against the agreement and the reviewer’s explanation. Once the designated approver approves this version, test it on individual cases.

## Test the approved conditions

| Goal | Action |
| --- | --- |
| Compare a new case with your own judgment | Select **Check a new case**. Enter the facts, the action you expect and your reasons. Compare your judgment with the result and the evidence cited. |
| See what the explanation changed | Select **Try the original instructions**. Review and approve the guidance based on the reviewer’s explanation. Select **Try the same cases with the guidance** to identify which actions changed and why. |
| Compare two original documents | Under **Check case originals**, choose both originals for the same case and select **Save and check originals**. If the result is **Needs review**, check both source passages for any conflicting or unconfirmed fields. A matching identifier alone does not resolve a cancellation or expired validity period. |

- **Amend a case.** Open the latest revision and select the corrected document. Earlier originals and results remain available in the history. Select **Start another case** for a separate application.
- **Recheck a case.** When **Recheck required** appears, open the latest revision and select **Recheck saved originals**. If the governing procedure changes, organize the materials again and request approval for the revised conditions.

## Get help, dictate text and resume work

- Open **Ask JT** in Help to ask about a procedure and follow the references in the answer.
- Choose **Voice input**, select Japanese or English and describe how you make the decision. Select **Stop & transcribe** to transcribe on the SE100. Check names and amounts, then select **Insert into field** before adding the explanation or submitting the question.
- Open **Saved workspaces** to resume work and revisit the reasons for earlier decisions.
